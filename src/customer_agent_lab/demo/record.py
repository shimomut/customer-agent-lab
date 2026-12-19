"""Record one demo module as a take, and join takes into one video (ADR 0031).

Playwright records the page's viewport only: no browser chrome (bookmarks, extensions,
profile avatar), and no other window can be drawn over it, so the leaks that screen capture
invites cannot reach the file. A take is refused, not saved, when the module's program
threw (a selector stopped matching or a wait timed out) or the typed text differs from
the module.

The video starts when the page opens, before the module runs. The program reports the
epoch time of its timeline 0 (right after a short magenta clapperboard), and the take is
cut from there, so frame 0 of the take is mark 0. ``ffmpeg`` encodes the take to MP4 and
joins takes; without it, the raw WebM and the offset are kept.
"""

from __future__ import annotations

import contextlib
import json
import os
import shutil
import subprocess
import tempfile
import time
from collections.abc import Callable
from pathlib import Path
from typing import Any

from customer_agent_lab.demo.timeline import check_typed, compile_module
from customer_agent_lab.domains import url_allowed

FPS = 30
HOLD_SECONDS = 0.35
READY_TIMEOUT_MS = 60_000
DEFAULT_TIMEOUT_SECONDS = 1800

# Replaces text the video must not show (account IDs, names), now and as the page changes.
MASK_INIT_JS = """
(pairs) => {
  const fix = (root) => {
    const w = document.createTreeWalker(root, NodeFilter.SHOW_TEXT);
    let node;
    while ((node = w.nextNode())) {
      let t = node.nodeValue;
      for (const [v, ph] of pairs) t = t.split(v).join(ph);
      if (t !== node.nodeValue) node.nodeValue = t;
    }
  };
  const start = () => {
    fix(document.body);
    new MutationObserver((ms) => {
      for (const m of ms) {
        if (m.type === "characterData") fix(m.target.parentNode || document.body);
        for (const n of m.addedNodes) fix(n.nodeType === 3 ? n.parentNode : n);
      }
    }).observe(document.body, {subtree: true, childList: true, characterData: true});
  };
  if (document.body) start(); else document.addEventListener("DOMContentLoaded", start);
}
"""


class TakeRefused(RuntimeError):
    def __init__(self, reason: str, result: dict[str, Any]) -> None:
        super().__init__(reason)
        self.result = result


def _mask_script(mask: list[tuple[str, str]]) -> str:
    return f"({MASK_INIT_JS})({json.dumps([list(p) for p in mask])});"


def record_take(
    mod: dict[str, Any],
    out_dir: Path,
    *,
    allowed_domains: list[str],
    storage_state: Path | None = None,
    mask: list[tuple[str, str]] | None = None,
    headless: bool = True,
    timeout_seconds: int = DEFAULT_TIMEOUT_SECONDS,
    browser_factory: Callable[[], Any] | None = None,
    encoder: Callable[[Path, Path, float, float, list[int]], Path] | None = None,
) -> dict[str, Any]:
    """Record ``mod``; returns what ``<name>.marks.json`` holds. Raises TakeRefused."""
    program = compile_module(mod)
    if not url_allowed(mod["url"], allowed_domains):
        raise TakeRefused(f"{mod['url']} is not in allowed_domains", {})
    width, height = mod.get("viewport", [1600, 900])
    out_dir.mkdir(parents=True, exist_ok=True)
    raw_dir = Path(tempfile.mkdtemp(prefix="cal-take-"))
    pw = None
    if browser_factory is None:
        from playwright.sync_api import sync_playwright

        pw = sync_playwright().start()
        browser = pw.chromium.launch(headless=headless)
    else:
        browser = browser_factory()
    try:
        context = browser.new_context(
            viewport={"width": width, "height": height},
            record_video_dir=str(raw_dir),
            record_video_size={"width": width, "height": height},
            storage_state=str(storage_state) if storage_state else None,
        )

        def route(r: Any) -> None:
            req = r.request
            if req.is_navigation_request() and not url_allowed(req.url, allowed_domains):
                r.abort("blockedbyclient")
            else:
                r.continue_()

        context.route("**/*", route)
        if mask:
            context.add_init_script(_mask_script(mask))
        page = context.new_page()
        video_epoch = time.time()
        page.goto(mod["url"], wait_until="domcontentloaded")
        page.wait_for_selector(mod["ready"], timeout=READY_TIMEOUT_MS)
        page.wait_for_timeout(int(mod.get("settle_ms", 800)))
        page.evaluate(program.js)
        deadline = time.monotonic() + timeout_seconds
        state: dict[str, Any] = {}
        while time.monotonic() < deadline:
            state = page.evaluate("() => window.__demo")
            if state.get("done"):
                break
            page.wait_for_timeout(250)
        page.wait_for_timeout(int((HOLD_SECONDS + 0.5) * 1000))
        video = page.video
        context.close()
        raw = Path(video.path()) if video is not None else None
    finally:
        with contextlib.suppress(Exception):
            browser.close()
        if pw is not None:
            with contextlib.suppress(Exception):
                pw.stop()

    marks = [{"step": m[0], "kind": m[1], "ms": m[2]} for m in state.get("marks", [])]
    measured = marks[-1]["ms"] / 1000.0 if marks else 0.0
    result: dict[str, Any] = {
        "name": program.name,
        "url": mod["url"],
        "viewport": [width, height],
        "expected_seconds": program.expected_seconds,
        "measured_seconds": round(measured, 3),
        "marks": marks,
        "dialogs": state.get("dialogs", []),
        "held": state.get("held"),
    }
    problems = []
    if not state.get("done"):
        problems.append(f"the module did not finish within {timeout_seconds} s")
    if state.get("error"):
        problems.append(f"the module failed at step {state.get('at', 0) + 1}: {state['error']}")
    problems += check_typed(program, state.get("typed", []))
    if problems:
        result["refused"] = problems
        (out_dir / f"{program.name}.refused.json").write_text(json.dumps(result, indent=2))
        raise TakeRefused("; ".join(problems), result)
    if raw is None or not raw.exists():
        raise TakeRefused("no video was recorded", result)
    offset = max(0.0, (state.get("t0_epoch") or 0) / 1000.0 - video_epoch)
    duration = measured + HOLD_SECONDS
    result["offset_seconds"] = round(offset, 3)
    encode = encoder or encode_take
    take = encode(raw, out_dir / f"{program.name}.mp4", offset, duration, [width, height])
    result["take"] = str(take)
    (out_dir / f"{program.name}.marks.json").write_text(json.dumps(result, indent=2))
    shutil.rmtree(raw_dir, ignore_errors=True)
    return result


def have_ffmpeg() -> bool:
    return bool(shutil.which("ffmpeg") and shutil.which("ffprobe"))


def encode_take(raw: Path, out: Path, offset: float, duration: float, size: list[int]) -> Path:
    """Cut the take at timeline 0 and encode it: H.264, constant frame rate, 4:2:0, so
    takes join by stream copy. Without ffmpeg, keep the WebM next to where the MP4 goes."""
    if not have_ffmpeg():
        kept = out.with_suffix(".webm")
        shutil.copyfile(raw, kept)
        return kept
    w, h = size
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-ss", f"{offset:.3f}", "-i", str(raw), "-t", f"{duration:.3f}",
            "-vf", f"fps={FPS},scale={w}:{h}:flags=lanczos,tpad=stop_mode=clone:stop_duration=1,"
            f"format=yuv420p",
            "-t", f"{duration:.3f}", "-c:v", "libx264", "-crf", "18", "-preset", "medium",
            "-an", "-movflags", "+faststart", str(out),
        ],
        check=True,
    )  # fmt: skip
    return out


def probe(path: Path) -> dict[str, Any]:
    out = subprocess.run(
        [
            "ffprobe", "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,r_frame_rate,pix_fmt,codec_name",
            "-show_entries", "format=duration", "-of", "json", str(path),
        ],
        check=True, capture_output=True, text=True,
    ).stdout  # fmt: skip
    data = json.loads(out)
    s = data["streams"][0]
    return {
        "signature": f"{s['width']}x{s['height']} {s['r_frame_rate']} {s['pix_fmt']} "
        f"{s['codec_name']}",
        "duration": float(data["format"]["duration"]),
    }


def build_video(out: Path, takes: list[Path], prober: Callable[[Path], dict] = probe) -> dict:
    """Join takes in order by stream copy, after checking they match. Returns the module
    boundaries, the times narration is written against."""
    if not takes:
        raise ValueError("at least one take is needed")
    if not have_ffmpeg() and prober is probe:
        raise RuntimeError("joining takes needs ffmpeg and ffprobe")
    infos = []
    for t in takes:
        if not t.is_file() or t.stat().st_size == 0:
            raise ValueError(f"missing or empty take: {t}")
        infos.append(prober(t))
    first = infos[0]["signature"]
    for t, info in zip(takes, infos, strict=True):
        if info["signature"] != first:
            raise ValueError(
                f"cannot stream-copy: {t} is {info['signature']}, the first take is {first}"
            )
    boundaries, at = [], 0.0
    for t, info in zip(takes, infos, strict=True):
        boundaries.append({"take": t.stem, "start_seconds": round(at, 2)})
        at += info["duration"]
    if prober is probe:
        out.parent.mkdir(parents=True, exist_ok=True)
        fd, listing = tempfile.mkstemp(suffix=".txt")
        with os.fdopen(fd, "w") as f:
            for t in takes:
                f.write("file '" + str(t.resolve()).replace("'", "'\\''") + "'\n")
        try:
            subprocess.run(
                [
                    "ffmpeg", "-hide_banner", "-loglevel", "warning", "-y", "-f", "concat",
                    "-safe", "0", "-i", listing, "-c", "copy", "-movflags", "+faststart",
                    str(out),
                ],
                check=True,
            )  # fmt: skip
        finally:
            os.unlink(listing)
        got = probe(out)["duration"]
        if abs(got - at) > 0.5:
            raise RuntimeError(f"joined video is {got:.2f} s; the takes add up to {at:.2f} s")
    return {"video": str(out), "seconds": round(at, 2), "boundaries": boundaries}
