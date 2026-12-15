"""Guide reader: load the product's user guide and let the agent search and read it.

The guide is the Customer Agent's only sanctioned source of knowledge about the
product (docs/design.md, Core principles). Every page loaded is snapshotted into the evidence so the
Judge sees exactly what the agent saw.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any
from urllib.parse import urljoin

import httpx
from bs4 import BeautifulSoup, Tag
from strands import tool

from customer_agent_lab.domains import url_allowed
from customer_agent_lab.evidence import EvidenceStore, utcnow

USER_AGENT = "customer-agent-lab/0.1 (guide reader)"
SECTION_CHARS = 4000
_WORD = re.compile(r"[a-z0-9][a-z0-9_.-]*")
_DROP_TAGS = ("script", "style", "noscript", "nav", "header", "footer", "svg", "form")
_MAIN_SELECTORS = ("#main-col-body", "main", "article", "[role=main]", "#main-content")


class GuideError(RuntimeError):
    pass


@dataclass
class Section:
    index: int
    page: str  # URL or file path
    heading: str
    text: str


@dataclass
class GuidePage:
    source_type: str
    value: str
    title: str
    text: str
    links: list[str] = field(default_factory=list)

    @property
    def sha256(self) -> str:
        return hashlib.sha256(self.text.encode()).hexdigest()


def html_to_text(html: str, base_url: str = "") -> tuple[str, str, list[str]]:
    """Extract (title, markdown-ish text, absolute links) from an HTML page."""
    soup = BeautifulSoup(html, "html.parser")
    title = soup.title.get_text(strip=True) if soup.title else ""
    root: Tag | None = None
    for sel in _MAIN_SELECTORS:
        root = soup.select_one(sel)
        if root:
            break
    root = root or soup.body or soup
    for t in root.find_all(_DROP_TAGS):
        t.decompose()
    links = []
    for a in root.find_all("a", href=True):
        href = urljoin(base_url, a["href"]).split("#", 1)[0]
        if href.startswith("https://") and href not in links:
            links.append(href)
    lines: list[str] = []
    for el in root.find_all(["h1", "h2", "h3", "h4", "p", "li", "pre", "td", "dt", "dd"]):
        if el.find_parent(["li", "pre", "td", "dd"]) and el.name != "pre":
            continue  # avoid duplicating nested text
        if el.name == "pre":
            text = el.get_text("\n", strip=True)
        else:
            text = " ".join(el.get_text(" ", strip=True).split())
        if not text:
            continue
        if el.name in ("h1", "h2", "h3", "h4"):
            lines.append(f"\n{'#' * int(el.name[1])} {text}")
        elif el.name == "li":
            lines.append(f"- {text}")
        elif el.name == "pre":
            lines.append(f"```\n{text}\n```")
        else:
            lines.append(text)
    return title, "\n".join(lines).strip(), links


def split_sections(page: str, text: str, start_index: int = 0) -> list[Section]:
    """Split text on level-1/2 headings; deeper headings stay inside their section so a
    step and its sub-parts read as one unit. Long sections are split into chunks."""
    sections: list[Section] = []
    heading, buf = "(top)", []

    def flush() -> None:
        body = "\n".join(buf).strip()
        for i in range(0, max(len(body), 1), SECTION_CHARS):
            chunk = body[i : i + SECTION_CHARS]
            if chunk:
                suffix = f" (part {i // SECTION_CHARS + 1})" if len(body) > SECTION_CHARS else ""
                idx = start_index + len(sections)
                sections.append(Section(idx, page, heading + suffix, chunk))

    for line in text.splitlines():
        m = re.match(r"^(#{1,2}) (.+)$", line)
        if m:
            flush()
            heading, buf = m.group(2).strip(), []
        else:
            buf.append(line)
    flush()
    return sections


class Guide:
    """Loaded guide pages split into sections. Each load is snapshotted into the evidence."""

    def __init__(
        self,
        allowed_domains: list[str],
        product_dir: Path,
        http: httpx.Client,
        store: EvidenceStore | None = None,
    ) -> None:
        self.allowed_domains = allowed_domains
        self.product_dir = product_dir
        self.http = http
        self.store = store
        self.pages: list[GuidePage] = []
        self.sections: list[Section] = []
        self.loaded_sources: list[dict[str, Any]] = []  # manifest "guide" entries

    def load(self, source_type: str, value: str) -> GuidePage:
        if source_type == "url":
            page = self._fetch_url(value)
        elif source_type == "file":
            path = (self.product_dir / value).resolve()
            if self.product_dir.resolve() not in path.parents:
                raise GuideError(f"guide file must be inside the product directory: {value}")
            raw = path.read_text(encoding="utf-8")
            if path.suffix.lower() in (".html", ".htm"):
                title, text, links = html_to_text(raw)
            else:
                title, text, links = path.stem, raw, []
            page = GuidePage("file", value, title, text, links)
        else:
            raise GuideError(f"guide source type '{source_type}' is not supported yet")
        self.pages.append(page)
        self.sections += split_sections(value, page.text, start_index=len(self.sections))
        self._snapshot(page)
        return page

    def _snapshot(self, page: GuidePage) -> None:
        source: dict[str, Any] = {
            "type": page.source_type,
            "value": page.value,
            "sha256": page.sha256,
            "fetched_at": utcnow(),
        }
        if self.store is not None:
            item = self.store.record(
                "guide",
                f"guide page: {page.title or page.value}",
                text=page.text,
                suffix=".md",
                data={"type": page.source_type, "value": page.value, "sha256": page.sha256},
            )
            source["path"] = item.path
        self.loaded_sources.append(source)

    def _fetch_url(self, url: str) -> GuidePage:
        if not url_allowed(url, self.allowed_domains):
            raise GuideError(f"not an allowed domain: {url}")
        resp = self.http.get(url, follow_redirects=True)
        if not url_allowed(str(resp.url), self.allowed_domains):
            raise GuideError(f"redirected to a domain that is not allowed: {resp.url}")
        resp.raise_for_status()
        title, text, links = html_to_text(resp.text, str(resp.url))
        if not text:
            raise GuideError(f"no readable text at {url}")
        return GuidePage("url", url, title, text, links)

    def search(self, query: str, limit: int = 5) -> list[dict[str, Any]]:
        return search_sections(self.sections, query, limit)


def search_sections(sections: list[Section], query: str, limit: int = 5) -> list[dict[str, Any]]:
    """Rank sections by query-term coverage, heading matches, then hit count."""
    terms = set(_WORD.findall(query.lower()))
    if not terms:
        return []
    scored = []
    for s in sections:
        words = _WORD.findall((s.heading + " " + s.text).lower())
        hits = sum(1 for w in words if w in terms)
        coverage = len(terms & set(words))
        heading_bonus = len(terms & set(_WORD.findall(s.heading.lower())))
        if coverage:
            scored.append((coverage * 10 + heading_bonus * 5 + min(hits, 20), s))
    scored.sort(key=lambda x: (-x[0], x[1].index))
    return [
        {
            "index": s.index,
            "page": s.page,
            "heading": s.heading,
            "snippet": _snippet(s.text, terms),
        }
        for _, s in scored[:limit]
    ]


def _snippet(text: str, terms: set[str], width: int = 300) -> str:
    lower = text.lower()
    pos = min((p for t in terms if (p := lower.find(t)) >= 0), default=0)
    start = max(0, pos - width // 3)
    return ("..." if start else "") + text[start : start + width].replace("\n", " ") + "..."


def make_guide_tools(guide: Guide) -> list[Any]:
    @tool
    def list_guide_sections() -> list[dict[str, Any]]:
        """List the sections of the user guide pages loaded so far (index, page, heading)."""
        return [{"index": s.index, "page": s.page, "heading": s.heading} for s in guide.sections]

    @tool
    def read_guide_section(index: int) -> dict[str, Any]:
        """Read the full text of one guide section by its index.

        Args:
            index: Section index from list_guide_sections or search_guide.
        """
        if not 0 <= index < len(guide.sections):
            return {"error": f"no section {index}; there are {len(guide.sections)} sections"}
        s = guide.sections[index]
        return {"index": s.index, "page": s.page, "heading": s.heading, "text": s.text}

    @tool
    def search_guide(query: str) -> list[dict[str, Any]]:
        """Keyword search over the loaded user guide. Returns matching sections with snippets.

        Args:
            query: Words to look for, e.g. "create bucket permissions".
        """
        return guide.search(query)

    @tool
    def open_guide_link(url: str) -> dict[str, Any]:
        """Load another documentation page (for example, a link from the guide) into the guide.

        Only allowed documentation domains can be opened.

        Args:
            url: Absolute https URL of the page.
        """
        if any(p.value == url for p in guide.pages):
            return {"status": "already_loaded"}
        first = len(guide.sections)
        try:
            page = guide.load("url", url)
        except (GuideError, httpx.HTTPError) as e:
            return {"status": "error", "reason": str(e)}
        return {
            "status": "loaded",
            "title": page.title,
            "sections": [{"index": s.index, "heading": s.heading} for s in guide.sections[first:]],
            "links": page.links[:40],
        }

    return [list_guide_sections, read_guide_section, search_guide, open_guide_link]
