"""Read-only tools that let the Judge inspect one run's evidence and guide snapshots."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from strands import tool

from customer_agent_lab.tools.guide import Section, search_sections, split_sections

READ_CHARS = 8000


class RunEvidence:
    def __init__(self, run_dir: Path, manifest: dict[str, Any]) -> None:
        self.run_dir = run_dir.resolve()
        self.manifest = manifest
        self.items = {i["seq"]: i for i in manifest["items"]}
        self.guide_sections: list[Section] = []
        for src in manifest["guide"]:
            if src.get("path"):
                text = self.file(src["path"]).read_text(encoding="utf-8")
                self.guide_sections += split_sections(
                    src["value"], text, start_index=len(self.guide_sections)
                )

    def file(self, rel: str) -> Path:
        path = (self.run_dir / rel).resolve()
        if self.run_dir not in path.parents:
            raise ValueError(f"path outside the run directory: {rel}")
        return path


def make_judge_tools(ev: RunEvidence) -> list[Any]:
    @tool
    def list_evidence(kind: str = "") -> list[dict[str, Any]]:
        """List evidence items (seq, kind, summary, has_file). Optionally filter by kind:
        command, screenshot, browser, guide, note, approval."""
        return [
            {
                "seq": i["seq"],
                "kind": i["kind"],
                "summary": i["summary"],
                "has_file": bool(i["path"]),
            }
            for i in ev.items.values()
            if not kind or i["kind"] == kind
        ]

    @tool
    def read_evidence(seq: int, offset: int = 0) -> dict[str, Any]:
        """Read one evidence item: its metadata and file content (text or JSON).
        Use view_screenshot for screenshots.

        Args:
            seq: Evidence item number.
            offset: Character offset into the file, for long content.
        """
        item = ev.items.get(seq)
        if item is None:
            return {"error": f"no evidence item {seq}"}
        out: dict[str, Any] = {k: item[k] for k in ("seq", "kind", "summary", "data")}
        if item["path"] and not item["path"].endswith(".png"):
            text = ev.file(item["path"]).read_text(encoding="utf-8")
            out["content"] = text[offset : offset + READ_CHARS]
            out["content_range"] = [offset, min(len(text), offset + READ_CHARS), len(text)]
        return out

    @tool
    def view_screenshot(seq: int) -> dict[str, Any]:
        """Look at a screenshot evidence item.

        Args:
            seq: Evidence item number of a screenshot.
        """
        item = ev.items.get(seq)
        if item is None or not (item["path"] or "").endswith(".png"):
            return {"status": "error", "content": [{"text": f"item {seq} is not a screenshot"}]}
        png = ev.file(item["path"]).read_bytes()
        return {
            "status": "success",
            "content": [
                {"text": f"Screenshot #{seq}: {item['summary']}"},
                {"image": {"format": "png", "source": {"bytes": png}}},
            ],
        }

    @tool
    def search_guide(query: str) -> list[dict[str, Any]]:
        """Keyword search over the guide pages exactly as the customer saw them.

        Args:
            query: Words to look for.
        """
        return search_sections(ev.guide_sections, query)

    @tool
    def read_guide_section(index: int) -> dict[str, Any]:
        """Read a guide section by index (from search_guide)."""
        if not 0 <= index < len(ev.guide_sections):
            return {"error": f"no section {index}"}
        s = ev.guide_sections[index]
        return {"index": s.index, "page": s.page, "heading": s.heading, "text": s.text}

    return [list_evidence, read_evidence, view_screenshot, search_guide, read_guide_section]
