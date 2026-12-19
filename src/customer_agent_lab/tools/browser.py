"""Browser tool (D2): the Customer Agent gives a natural-language instruction; fine-grained
actions, retries, and page reading happen inside the tool. The agent receives only a
summary of what was done and seen, plus links to screenshot evidence.

Inside the tool, a small operator agent drives a :class:`BrowserBackend` through
primitive actions. The local backend is Playwright; AgentCore Browser comes in M3.

Navigation is restricted to the product's allowed domains (top-level documents only;
sub-resources such as scripts and images are not filtered locally).
"""

from __future__ import annotations

import concurrent.futures
import contextlib
import json
from collections.abc import Callable
from pathlib import Path
from typing import Any, Protocol

from strands import Agent, tool
from strands.models import Model
from strands.tools.executors import SequentialToolExecutor

from customer_agent_lab.domains import url_allowed
from customer_agent_lab.evidence import EvidenceStore

PAGE_TEXT_CHARS = 4000
MAX_ELEMENTS = 80
ACTION_TIMEOUT_MS = 15000

_ELEMENTS_JS = """
([maxItems, filter]) => {
  const sel = 'a[href],button,input,select,textarea,summary,[contenteditable=true],' +
    '[role=button],[role=link],[role=tab],[role=menuitem],[role=checkbox],[role=radio],' +
    '[role=combobox],[role=option],[role=switch]';
  document.querySelectorAll('[data-cal-id]').forEach(e => e.removeAttribute('data-cal-id'));
  const inView = [], below = []; let n = 0; const f = (filter || '').toLowerCase();
  for (const el of document.querySelectorAll(sel)) {
    const r = el.getBoundingClientRect(); const st = getComputedStyle(el);
    if (r.width === 0 || r.height === 0) continue;
    if (st.visibility === 'hidden' || st.display === 'none') continue;
    const id = ++n; el.setAttribute('data-cal-id', String(id));
    const label = (el.innerText || el.value || el.getAttribute('aria-label') ||
      el.getAttribute('placeholder') || el.getAttribute('title') || el.name || '').trim();
    if (f && !label.toLowerCase().includes(f)) continue;
    const item = {id, tag: el.tagName.toLowerCase(), label: label.slice(0, 80)};
    const role = el.getAttribute('role'); if (role) item.role = role;
    if (el.type) item.type = el.type;
    if (el.tagName === 'A' && el.href) item.href = el.href;
    if (el.disabled) item.disabled = true;
    if (r.bottom < 0 || r.top > innerHeight) { item.offscreen = true; below.push(item); }
    else inView.push(item);
  }
  // Elements in the viewport first, then the rest in document order.
  return {elements: inView.concat(below).slice(0, maxItems), total: n};
}
"""

_MASK_JS = """
(pairs) => {
  if (!document.body || !pairs.length) return;
  const w = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
  let node;
  while ((node = w.nextNode())) {
    let t = node.nodeValue;
    for (const [ph, v] of pairs) t = t.split(v).join(ph);
    if (t !== node.nodeValue) node.nodeValue = t;
  }
}
"""


class BrowserBackend(Protocol):
    """Primitive browser operations. Every method returns a JSON-serializable dict."""

    def goto(self, url: str) -> dict[str, Any]: ...
    def click(self, element_id: int) -> dict[str, Any]: ...
    def type_text(self, element_id: int, text: str, submit: bool) -> dict[str, Any]: ...
    def press_key(self, key: str) -> dict[str, Any]: ...
    def scroll(self, direction: str) -> dict[str, Any]: ...
    def go_back(self) -> dict[str, Any]: ...
    def new_tab(self, url: str) -> dict[str, Any]: ...
    def switch_tab(self, index: int) -> dict[str, Any]: ...
    def read_page(self, filter_text: str, text_offset: int) -> dict[str, Any]: ...
    def screenshot(self) -> bytes: ...
    def close(self) -> None: ...


SESSION_LOST = (
    "The browser session was lost and has been reset: the next browser action starts a new "
    "session without your sign-in or open tabs. Sign in to the console again, then reopen "
    "the pages you need."
)


class PlaywrightBrowser:
    """Local Playwright (Chromium) backend.

    Playwright's sync API is bound to the thread that started it, so every call runs on
    one dedicated worker thread.
    """

    def __init__(
        self,
        allowed_domains: list[str],
        mask_pairs: Callable[[], list[tuple[str, str]]] = list,
        headless: bool = True,
        video_dir: Path | None = None,
    ) -> None:
        self.allowed_domains = allowed_domains
        self.mask_pairs = mask_pairs
        self.headless = headless
        self.video_dir = video_dir
        self._executor = concurrent.futures.ThreadPoolExecutor(1, thread_name_prefix="browser")
        self._pw: Any = None
        self._browser: Any = None
        self._context: Any = None
        self._page: Any = None
        self.blocked: list[str] = []

    # -- thread plumbing -------------------------------------------------------------
    def _call(self, fn: Callable[[], Any]) -> Any:
        def run() -> Any:
            if self._page is not None and self._is_lost():
                self._discard()
            try:
                return fn()
            except Exception as e:
                if self._is_lost(e):
                    self._discard()
                    raise RuntimeError(f"{type(e).__name__}: {str(e)[:300]}. {SESSION_LOST}") from e
                raise

        return self._executor.submit(run).result()

    # -- lost sessions (#64) ----------------------------------------------------------
    def _is_lost(self, error: BaseException | None = None) -> bool:
        """Whether the browser connection is gone, so the session must be replaced. A
        remote (CDP) browser can drop its connection mid-run."""
        if error is not None and type(error).__name__ == "TargetClosedError":
            return True
        if self._browser is None:
            return False
        try:
            return not self._browser.is_connected()
        except Exception:
            return True

    def _discard(self) -> None:
        """Forget a dead session; the next call starts a new one. Sign-in cookies are lost."""
        for obj in (self._context, self._browser):
            if obj is not None:
                with contextlib.suppress(Exception):
                    obj.close()
        if self._pw is not None:
            with contextlib.suppress(Exception):
                self._pw.stop()
        self._page = self._context = self._browser = self._pw = None

    def _ensure(self) -> Any:
        if self._page is None:
            from playwright.sync_api import sync_playwright

            self._pw = sync_playwright().start()
            self._browser = self._pw.chromium.launch(headless=self.headless)
            kwargs: dict[str, Any] = {"viewport": {"width": 1280, "height": 800}}
            if self.video_dir:
                kwargs["record_video_dir"] = str(self.video_dir)
            self._context = self._browser.new_context(**kwargs)
            self._context.set_default_timeout(ACTION_TIMEOUT_MS)
            self._context.route("**/*", self._route)
            self._page = self._context.new_page()
        return self._page

    def _route(self, route: Any) -> None:
        req = route.request
        if req.is_navigation_request() and not url_allowed(req.url, self.allowed_domains):
            if req.frame.parent_frame is None:  # report main-frame blocks; iframes are noise
                self.blocked.append(req.url)
            route.abort("blockedbyclient")
        else:
            route.continue_()

    def _state(self, note: str = "") -> dict[str, Any]:
        page = self._ensure()
        # Best effort: many pages render client-side after "load". Report the page as-is.
        with contextlib.suppress(Exception):
            page.wait_for_load_state("load", timeout=10000)
        with contextlib.suppress(Exception):
            page.wait_for_load_state("networkidle", timeout=3000)
        state: dict[str, Any] = {"url": page.url, "title": page.title()}
        if note:
            state["note"] = note
        pages = self._pages()
        if len(pages) > 1:  # only mention tabs once there is more than one
            state["tabs"] = [
                {"index": i, "url": p.url, "active": p is page} for i, p in enumerate(pages)
            ]
        return state

    def _pages(self) -> list[Any]:
        if self._context is None:
            return [self._page] if self._page is not None else []
        pages = [p for p in self._context.pages if not p.is_closed()]
        return pages or ([self._page] if self._page is not None else [])

    def _guarded(self, action: Callable[[Any], str | None]) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            page = self._ensure()
            before = len(self.blocked)
            try:
                note = action(page) or ""
            except Exception as e:  # surface any Playwright error to the operator
                error = f"{type(e).__name__}: {str(e)[:300]}"
                if self._is_lost(e):
                    self._discard()
                    return {"error": f"{error}. {SESSION_LOST}"}
                return {**self._state(), "error": error}
            state = self._state(note)
            if len(self.blocked) > before:
                state["blocked_navigation"] = self.blocked[before:]
            return state

        return self._call(run)

    def _locator(self, page: Any, element_id: int) -> Any:
        return page.locator(f'[data-cal-id="{int(element_id)}"]').first

    # -- primitives -----------------------------------------------------------------
    def goto(self, url: str) -> dict[str, Any]:
        if not url_allowed(url, self.allowed_domains):
            return {"error": f"navigation to {url} is not allowed"}
        return self._guarded(lambda p: p.goto(url, wait_until="domcontentloaded") and None)

    def click(self, element_id: int) -> dict[str, Any]:
        return self._guarded(lambda p: self._locator(p, element_id).click())

    def type_text(self, element_id: int, text: str, submit: bool) -> dict[str, Any]:
        def act(p: Any) -> None:
            loc = self._locator(p, element_id)
            loc.fill(text)
            if submit:
                loc.press("Enter")

        return self._guarded(act)

    def press_key(self, key: str) -> dict[str, Any]:
        return self._guarded(lambda p: p.keyboard.press(key))

    def scroll(self, direction: str) -> dict[str, Any]:
        delta = {"down": 700, "up": -700}.get(direction, 700)
        return self._guarded(lambda p: p.mouse.wheel(0, delta))

    def go_back(self) -> dict[str, Any]:
        return self._guarded(lambda p: p.go_back() and None)

    def new_tab(self, url: str) -> dict[str, Any]:
        """Open a second tab (same cookies and sign-in) and make it the active one."""
        if not url_allowed(url, self.allowed_domains):
            return {"error": f"navigation to {url} is not allowed"}

        def act(p: Any) -> str:
            page = p.context.new_page()
            self._page = page
            page.goto(url, wait_until="domcontentloaded")
            return f"opened tab {self._pages().index(page)}"

        return self._guarded(act)

    def switch_tab(self, index: int) -> dict[str, Any]:
        def act(p: Any) -> str:
            pages = self._pages()
            if not 0 <= index < len(pages):
                raise ValueError(f"no tab {index}; there are {len(pages)} tabs")
            self._page = pages[index]
            self._page.bring_to_front()
            return f"switched to tab {index}"

        return self._guarded(act)

    def read_page(self, filter_text: str = "", text_offset: int = 0) -> dict[str, Any]:
        def run() -> dict[str, Any]:
            page = self._ensure()
            state = self._state()
            text = page.evaluate("() => document.body ? document.body.innerText : ''") or ""
            offset = max(0, text_offset)
            state["text"] = text[offset : offset + PAGE_TEXT_CHARS]
            state["text_range"] = [offset, min(len(text), offset + PAGE_TEXT_CHARS), len(text)]
            state.update(page.evaluate(_ELEMENTS_JS, [MAX_ELEMENTS, filter_text]))
            return state

        return self._call(run)

    # -- harness-only form filling (sign-in, ADR 0030); never exposed to the operator --
    def form_inputs(self) -> dict[str, Any]:
        """The page's visible text-like inputs, numbered, and its leading text."""

        def run() -> dict[str, Any]:
            page = self._ensure()
            state = self._state()
            state.update(page.evaluate(_FORM_INPUTS_JS))
            return state

        return self._call(run)

    def fill_input(self, index: int, text: str, submit: bool) -> dict[str, Any]:
        """Fill the ``index``-th input that :meth:`form_inputs` listed."""

        def act(p: Any) -> None:
            loc = p.locator(f'[data-cal-input="{int(index)}"]').first
            loc.fill(text)
            if submit:
                loc.press("Enter")

        return self._guarded(act)

    def screenshot(self) -> bytes:
        def run() -> bytes:
            page = self._ensure()
            pairs = [list(p) for p in self.mask_pairs()]
            if pairs:
                page.evaluate(_MASK_JS, pairs)
            return page.screenshot(type="png")

        return self._call(run)

    def close(self) -> None:
        def run() -> None:
            for obj in (self._context, self._browser):
                if obj is not None:
                    with contextlib.suppress(Exception):  # remote contexts may refuse close
                        obj.close()
            if self._pw is not None:
                self._pw.stop()
            self._page = self._context = self._browser = self._pw = None

        try:
            self._call(run)
        finally:
            self._executor.shutdown(wait=True)


_FORM_INPUTS_JS = """() => {
  const out = [];
  let n = 0;
  for (const el of document.querySelectorAll('input')) {
    const type = (el.getAttribute('type') || 'text').toLowerCase();
    if (!['text', 'email', 'password', 'tel', 'number'].includes(type)) continue;
    const r = el.getBoundingClientRect();
    const style = getComputedStyle(el);
    if (r.width === 0 || r.height === 0 || style.visibility === 'hidden' || el.disabled) continue;
    el.setAttribute('data-cal-input', String(n));
    let label = el.getAttribute('aria-label') || el.getAttribute('placeholder') || '';
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l) label = l.innerText + ' ' + label;
    }
    out.push({index: n, type, name: el.name || '', id: el.id || '',
              autocomplete: el.getAttribute('autocomplete') || '',
              inputmode: el.getAttribute('inputmode') || '', label: label.trim().slice(0, 120),
              filled: el.value !== ''});
    n += 1;
  }
  const text = document.body ? document.body.innerText.slice(0, 1500) : '';
  return {inputs: out, text};
}"""


OPERATOR_PROMPT = """\
You operate a web browser on behalf of a user. Carry out the instruction you are given
using the browser tools, then reply with a short report in exactly this form:

DONE: <what you did, step by step, in a few short lines>
SAW: <what the pages showed that matters for the instruction: messages, values, errors>
RESULT: <completed | partially completed | could not complete> - <one-line reason>

Rules:
- Call read_page to see element ids before clicking or typing; ids change after each read.
- Report exactly what you saw. Do not guess or fill gaps with outside knowledge.
- If something fails, try a reasonable alternative at most twice, then report.
- Never enter credentials. Navigation is limited to allowed sites; if blocked, report it.
{constraints}"""


def make_browser_tool(
    backend: BrowserBackend,
    store: EvidenceStore,
    operator_model: Model,
    forbidden_actions: list[str] | None = None,
    max_turns: int = 30,
) -> Any:
    masker = store.masker
    constraints = "".join(f"- Never: {a}\n" for a in (forbidden_actions or []))

    def capture(label: str) -> str | None:
        try:
            png = backend.screenshot()
        except Exception:  # a failed screenshot must not abort the action
            return None
        return store.record("screenshot", label, binary=png, suffix=".png").path

    def operator_tools(shots: list[str]) -> list[Any]:
        def after(action: str, state: dict[str, Any]) -> dict[str, Any]:
            path = capture(f"after {action}: {state.get('url', '')}")
            if path:
                shots.append(path)
            return json_safe(state)

        def json_safe(state: dict[str, Any]) -> dict[str, Any]:
            return json.loads(masker.mask(json.dumps(state, default=str)))

        @tool
        def go_to(url: str) -> dict[str, Any]:
            """Open a URL in the browser."""
            return after(f"go_to {url}", backend.goto(url))

        @tool
        def click(element_id: int) -> dict[str, Any]:
            """Click an element by the id shown in read_page."""
            return after(f"click #{element_id}", backend.click(element_id))

        @tool
        def type_text(element_id: int, text: str, submit: bool = False) -> dict[str, Any]:
            """Replace the content of an input by id with text; optionally press Enter."""
            return after(f"type into #{element_id}", backend.type_text(element_id, text, submit))

        @tool
        def press_key(key: str) -> dict[str, Any]:
            """Press a key, e.g. Enter, Escape, Tab, ArrowDown."""
            return after(f"press {key}", backend.press_key(key))

        @tool
        def scroll(direction: str = "down") -> dict[str, Any]:
            """Scroll the page 'down' or 'up'."""
            return after(f"scroll {direction}", backend.scroll(direction))

        @tool
        def go_back() -> dict[str, Any]:
            """Go back to the previous page."""
            return after("go_back", backend.go_back())

        @tool
        def new_tab(url: str) -> dict[str, Any]:
            """Open a URL in a new browser tab (same sign-in) and switch to it."""
            return after(f"new_tab {url}", backend.new_tab(url))

        @tool
        def switch_tab(index: int) -> dict[str, Any]:
            """Switch to another open tab by index (see "tabs" in the page state). Links
            that open a new tab show up there too."""
            return after(f"switch_tab {index}", backend.switch_tab(index))

        @tool
        def read_page(filter_text: str = "", text_offset: int = 0) -> dict[str, Any]:
            """Read the current page: URL, title, visible text, and interactive elements with ids.

            Args:
                filter_text: Only list elements whose label contains this text.
                text_offset: Character offset into the page text, to read further down.
            """
            return json_safe(backend.read_page(filter_text, text_offset))

        return [go_to, click, type_text, press_key, scroll, go_back, new_tab, switch_tab, read_page]

    @tool
    def use_browser(instruction: str, start_url: str = "") -> dict[str, Any]:
        """Use a web browser to do something, as a customer would.

        Describe the goal in plain language (e.g. "open the getting-started page and find
        the prerequisites", "check which buckets are listed in the S3 console"). The
        browser keeps its state (open tabs, cookies) between calls; it can open and
        switch between several tabs, e.g. to submit the same form from two tabs. You get
        back a report of what was done and seen, and paths to screenshots saved as
        evidence.

        Args:
            instruction: What to accomplish in the browser.
            start_url: Optional URL to open first.
        """
        shots: list[str] = []
        operator = Agent(
            model=operator_model,
            tools=operator_tools(shots),
            system_prompt=OPERATOR_PROMPT.format(constraints=constraints),
            callback_handler=None,
            name="browser-operator",
            tool_executor=SequentialToolExecutor(),
        )
        prompt = masker.mask(instruction)
        if start_url:
            prompt += f"\nStart at: {start_url}"
        status = "completed"
        try:
            result = operator(prompt, limits={"turns": max_turns})
            report = str(result).strip()
            if result.stop_reason.startswith("limit_"):
                status = "limit_reached"
        except Exception as e:  # report tool-side failures as harness evidence
            report, status = f"browser tool error: {type(e).__name__}: {e}", "error"
        try:
            final = backend.read_page("", 0)
            final_url, final_title = final.get("url", ""), final.get("title", "")
        except Exception:
            final_url = final_title = ""
        item = store.record(
            "browser",
            f"browser: {instruction[:120]}",
            json_data={
                "instruction": instruction,
                "start_url": start_url,
                "status": status,
                "report": report,
                "final_url": final_url,
                "screenshots": shots,
            },
            data={"status": status, "screenshots": shots, "final_url": final_url},
        )
        return {
            "status": status,
            "report": masker.mask(report),
            "final_url": masker.mask(final_url),
            "final_title": masker.mask(final_title),
            "screenshots": shots[-5:],
            "screenshot_count": len(shots),
            "evidence": item.path,
        }

    return use_browser
