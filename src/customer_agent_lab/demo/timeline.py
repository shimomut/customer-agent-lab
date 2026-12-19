"""Compile a demo module into one JavaScript program that plays it in the page (ADR 0031).

A module is a JSON file: a start URL, a ``ready`` selector, a viewport, and steps. The whole
module runs as one program on the page's own clock, not as one tool call per action: with
one call per action, round trips add seconds no one can see, and the same module recorded
twice does not match. The program marks every step boundary against the page's clock
(``window.__demo.marks``); those marks, not arithmetic over the declared pauses, are the
map from a step to a time in the video.

Steps (a target is a CSS selector, ``@Text`` for a control by its text or aria-label,
``~Text`` for the innermost element containing Text, ``^Text`` the same inside same-origin
iframes, ``=Label`` for a form field by its label, ``selector@@n`` for the n-th match):

- ``{"pause": ms}``: pacing, tuned against the narration.
- ``{"wait": target, "timeout": ms}`` / ``{"gone": ...}``: correctness; fails the take on
  timeout. Never express a wait for the product as a pause.
- ``{"ring": target, "ms": ...}``: a thin red highlight.
- ``{"click": target, "ms": ...}``: ring, hold, then the full pointer event sequence.
- ``{"scroll": target, "ms": ..., "block": "center"}``: bring a target into view first.
- ``{"type": target, "text": ..., "seed": n, "typo_chance": 0, "char_delay": 0.055}``.
- ``{"set": target, "value": ...}``: one write, for fields that reformat on each keystroke.
- ``{"follow": stop_target, "approve": target, "refuse": [regex], "max": n}``: follow an
  agent's turn, approving its dialogs, until ``stop_target`` is gone.
- ``{"caption": text, "ms": ..., "hold": true}``: an on-screen caption for checking pacing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from customer_agent_lab.demo.typeplan import plan as typing_plan

RUNTIME = r"""
const __sleep = (ms) => new Promise(r => setTimeout(r, ms));

const __find = (t) => {
  // ^Text: like ~Text, but searched inside same-origin iframes too - some consoles render
  // their content in srcless iframes.
  if (t.startsWith("^")) {
    const want = t.slice(1).trim();
    const docs = [document, ...[...document.querySelectorAll("iframe")].map(f => {
      try { return f.contentDocument; } catch (e) { return null; } }).filter(Boolean)];
    for (const d of docs) {
      const c = [...d.querySelectorAll("body *")].filter(e =>
        e.offsetParent !== null && (e.innerText || "").includes(want));
      if (c.length) return c.find(x => !c.some(y => y !== x && x.contains(y))) || c[0];
    }
    return null;
  }
  // =Label: the form control whose <label> reads Label - for inputs whose only stable handle
  // is their visible label (MUI generates the ids, and two fields can share every class).
  if (t.startsWith("=")) {
    // =Label#n picks the n-th visible label with that text (1-based), for repeated labels.
    const m = t.slice(1).trim().match(/^(.*?)(?:#(\d+))?$/);
    const want = m[1].trim(), nth = m[2] ? parseInt(m[2], 10) : 1;
    const l = [...document.querySelectorAll("label")].filter(x => x.offsetParent !== null &&
      (x.textContent || "").trim() === want)[nth - 1];
    if (!l) return null;
    return l.control || l.closest("[class*=FormControl],[class*=form-field],div")
      ?.querySelector("input,textarea,select") || null;
  }
  // ~Text: the innermost visible element whose text contains Text - for waiting on a status
  // word or ringing a table cell, where there is no control to match with @Text.
  if (t.startsWith("~")) {
    const want = t.slice(1).trim();
    const c = [...document.querySelectorAll("body *")].filter(e =>
      e.offsetParent !== null && (e.innerText || "").includes(want));
    if (!c.length) return null;
    return c.find(x => !c.some(y => y !== x && x.contains(y))) || c[0];
  }
  if (t.startsWith("@")) {
    const want = t.slice(1).trim();
    const c = [...document.querySelectorAll(
      "button,a,[role=button],[role=menuitem],[role=option],[role=tab]")]
      .filter(e => (e.innerText || "").trim() === want ||
                   (e.getAttribute("aria-label") || "").trim() === want);
    if (!c.length) return null;
    return c.find(x => !c.some(y => y !== x && x.contains(y))) || c[0];
  }
  // SELECTOR@@n: the n-th visible match (1-based), for repeated fields with generated ids.
  const nm = t.match(/^(.*)@@(\d+)$/);
  if (nm) return [...document.querySelectorAll(nm[1])].filter(e => e.offsetParent !== null)
    [parseInt(nm[2], 10) - 1] || null;
  return document.querySelector(t);
};

const __need = (t) => {
  const el = __find(t);
  if (!el) throw new Error("no element for " + t);
  return el;
};

const __layer = () => {
  let s = document.getElementById("__demo_style");
  if (s) return;
  s = document.createElement("style");
  s.id = "__demo_style";
  s.textContent = `
    /* A thin solid red line, nothing else: no entrance animation, because a highlight that
       zooms in reads as a stock screencast effect, and no glow. */
    .__demo_ring { position: fixed; z-index: 2147483646; pointer-events: none;
      border: 2px solid #ff3b30; border-radius: 6px; }
    .__demo_cap { position: fixed; z-index: 2147483646; pointer-events: none;
      left: 0; right: 0; bottom: 0; padding: 18px 40px 22px;
      background: linear-gradient(to top, rgba(6,12,22,.92), rgba(6,12,22,0));
      color: #fff; font: 600 22px/1.45 "Helvetica Neue", Arial, sans-serif;
      text-align: center; text-shadow: 0 2px 8px rgba(0,0,0,.8); }
    .__demo_clap { position: fixed; inset: 0; z-index: 2147483647; background: #f0f;
      pointer-events: none; }`;
  document.documentElement.appendChild(s);
};

const __ring = (el, ms) => {
  __layer();
  document.querySelectorAll(".__demo_ring").forEach(n => n.remove());
  const r0 = el.getBoundingClientRect();
  // An element inside an iframe reports its box in the frame's own viewport; shift it by the
  // frame's position so the ring, which lives in the top document, lands on it.
  const fr = el.ownerDocument !== document && el.ownerDocument.defaultView.frameElement
    ? el.ownerDocument.defaultView.frameElement.getBoundingClientRect() : {left: 0, top: 0};
  const r = {left: r0.left + fr.left, top: r0.top + fr.top, width: r0.width, height: r0.height};
  const pad = 6, d = document.createElement("div");
  d.className = "__demo_ring";
  d.style.left = (r.left - pad) + "px";
  d.style.top = (r.top - pad) + "px";
  d.style.width = (r.width + pad * 2) + "px";
  d.style.height = (r.height + pad * 2) + "px";
  document.documentElement.appendChild(d);
  if (ms > 0) setTimeout(() => d.remove(), ms);
  return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)];
};

// Bring a target into view, in whatever scroller actually holds it.
//
// Needed because __ring and __press both work in viewport coordinates and neither scrolls: a
// target below the fold gets its highlight drawn off-screen and its click dispatched invisibly,
// which records a plausible video of nothing happening. Some products put the whole transcript
// in an inner scroller - the window itself does not scroll at all - so a window-level scroll
// would be a no-op. scrollIntoView walks up to the right scroller, nested ones included.
//
// `behavior: "smooth"` is the browser's own animation, which reads as a human scroll; the
// caller's `ms` is how long to let it settle before the next step measures geometry.
const __scrollTo = (el, block) => {
  el.scrollIntoView({ behavior: "smooth", block: block, inline: "nearest" });
  const r = el.getBoundingClientRect();
  return [Math.round(r.left), Math.round(r.top), Math.round(r.width), Math.round(r.height)];
};

const __press = (el) => {
  for (const e of ["pointerdown", "mousedown", "pointerup", "mouseup", "click"])
    el.dispatchEvent(new MouseEvent(e, { bubbles: true, cancelable: true, view: window }));
};

// Replays a precomputed keystroke plan. Values go through the native setter and each change
// fires `input`, so a controlled component re-renders exactly as it would for a real
// keystroke - that is what keeps a Submit button's disabled state honest on camera.
// What a field holds: `.value` for inputs, the text for a contenteditable editor
// (chat composers are often a <div contenteditable role="textbox">).
const __val = (el) => el.isContentEditable ? el.innerText.replace(/\n$/, "") : el.value;

// contenteditable has no value setter to drive. execCommand("insertText") goes through the
// browser's own editing path, so the editor sees the same beforeinput/input pair a keystroke
// produces and its own state (Send enabled, draft) follows - assigning textContent would not.
const __typeEditable = async (el, ops) => {
  el.focus();
  document.execCommand("selectAll", false);
  document.execCommand("delete", false);
  for (const op of ops) {
    if (op.bs) document.execCommand("delete", false);
    else document.execCommand("insertText", false, op.t);
    el.scrollTop = el.scrollHeight;
    await __sleep(op.g);
  }
};

const __type = async (el, ops) => {
  if (el.isContentEditable) return __typeEditable(el, ops);
  const proto = el instanceof HTMLTextAreaElement ? HTMLTextAreaElement : HTMLInputElement;
  const set = Object.getOwnPropertyDescriptor(proto.prototype, "value").set;
  el.focus();
  set.call(el, "");
  el.dispatchEvent(new Event("input", { bubbles: true }));
  for (const op of ops) {
    const v = op.bs ? el.value.slice(0, -1) : el.value + op.t;
    set.call(el, v);
    el.dispatchEvent(new Event("input", { bubbles: true }));
    // Keeping the caret at the end is cosmetic, and `input[type=number]` (plus email, and
    // the other "does not support selection" types) throws on the attempt - which aborted a
    // whole take at the first keystroke. Only move the caret where the element allows it.
    try { el.selectionStart = el.selectionEnd = el.value.length; } catch (e) { /* none */ }
    el.scrollTop = el.scrollHeight;
    await __sleep(op.g);
  }
  el.dispatchEvent(new Event("change", { bubbles: true }));
};

// The text of the card an approval control sits in: walk up until the container says enough
// to identify what is being approved (an agent's permission dialog shows the command there).
// The first ancestor with enough text to say what is being approved.
const __cardText = (el) => {
  let n = el, big = null;
  for (let i = 0; i < 12 && n.parentElement; i++) {
    n = n.parentElement;
    const t = n.innerText || "";
    if (!big && t.length > 200) big = t;
  }
  return (big || n.innerText || "").trim();
};

// Follow an agent turn to its end: while `stop` is on screen, approve every `approve` control
// that appears (after `hold` ms, ringed for `ms`) - unless its card matches a `refuse` pattern
// or `max` approvals were already given. Then the step ends with that dialog left ON SCREEN and
// window.__demo.held set, so the operator decides outside the take; the take is still good.
const __follow = async (stop, approve, hold, ms, refuse, max, timeout, soft) => {
  const until = Date.now() + timeout;
  let n = 0;
  window.__demo.dialogs = window.__demo.dialogs || [];
  let absent = null;          // Stop blinks out between tool calls; the turn is over only
  while (Date.now() < until) {  // when it has stayed gone for 3 s with no dialog up
    const a = __find(approve);
    if (!__find(stop) && !a) {
      absent = absent || Date.now();
      if (Date.now() - absent > 3000) return;
      await __sleep(120); continue;
    }
    absent = null;
    if (a) {
      const txt = __cardText(a);
      const hit = refuse.find(r => new RegExp(r, "i").test(txt));
      window.__demo.dialogs.push({t: Math.round(performance.now() - window.__demo.t0),
                                  refused: hit || (n >= max ? "max" : null),
                                  text: txt.slice(0, 1500)});
      if (hit || n >= max) { window.__demo.held = hit || "max"; return; }
      await __sleep(hold);
      __ring(a, ms + 250);
      await __sleep(ms);
      __press(a);
      n++;
      const gone = Date.now() + 5000;           // do not approve the same card twice
      while (Date.now() < gone && __find(approve) === a) await __sleep(80);
    }
    await __sleep(120);
  }
  // soft: a long job is still running - end the take cleanly; the wait happens between takes.
  if (soft) { window.__demo.held = "timeout"; return; }
  throw new Error("timed out following the turn (" + stop + " still present)");
};

const __waitFor = async (t, timeout, want) => {
  const until = Date.now() + timeout;
  while (Date.now() < until) {
    if (!!__find(t) === want) return;
    await __sleep(80);
  }
  throw new Error("timed out waiting for " + t + " to be " + (want ? "present" : "gone"));
};

const __caption = (text, ms) => {
  __layer();
  document.querySelectorAll(".__demo_cap").forEach(n => n.remove());
  if (!text) return;
  const d = document.createElement("div");
  d.className = "__demo_cap";
  d.textContent = text;
  document.documentElement.appendChild(d);
  if (ms > 0) setTimeout(() => d.remove(), ms);
};

// The clapperboard: a full-viewport magenta flash for `ms`, which the trim step finds by
// chroma. Magenta rather than white because the trim has to tell the marker from the content:
// a light-theme product page can average a very high luma, but nothing in a UI has both
// chroma channels pinned near their extremes at once. Three frames at 30 fps is enough to
// survive encoding and short enough to cut cleanly.
const __clap = async (ms) => {
  __layer();
  const d = document.createElement("div");
  d.className = "__demo_clap";
  document.documentElement.appendChild(d);
  await __sleep(ms);
  d.remove();
  await __sleep(60);
};
"""


STEP_KINDS = (
    "pause",
    "ring",
    "scroll",
    "click",
    "type",
    "set",
    "wait",
    "gone",
    "follow",
    "caption",
)


class ModuleError(ValueError):
    pass


@dataclass
class Program:
    name: str
    js: str
    expected_seconds: float
    verify: list[dict[str, str]] = field(default_factory=list)


def load_module(path: Path) -> dict[str, Any]:
    try:
        mod = json.loads(Path(path).read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        raise ModuleError(f"{path}: {e}") from e
    check_module(mod, Path(path).parent)
    return mod


def check_module(mod: dict[str, Any], base: Path | None = None) -> None:
    for key in ("name", "url", "ready"):
        if not isinstance(mod.get(key), str) or not mod[key]:
            raise ModuleError(f"module needs {key}")
    vp = mod.get("viewport", [1600, 900])
    if not (isinstance(vp, list) and len(vp) == 2 and all(isinstance(v, int) for v in vp)):
        raise ModuleError("viewport must be [width, height]")
    steps = mod.get("steps")
    if not isinstance(steps, list) or not steps:
        raise ModuleError("module has no steps")
    for n, step in enumerate(steps, 1):
        kind = next(iter(step), None) if isinstance(step, dict) else None
        if kind not in STEP_KINDS:
            raise ModuleError(f"step {n}: unrecognised: {json.dumps(step)}")
        if kind == "type" and not (step.get("text") or step.get("text_file")):
            raise ModuleError(f"step {n}: type needs text or text_file")
        if kind == "type" and "seed" not in step:
            raise ModuleError(f"step {n}: type needs a seed, so a retake types identically")
        if kind == "follow" and "approve" not in step:
            raise ModuleError(f"step {n}: follow needs approve")
    if base is not None:
        mod.setdefault("_base", str(base))


def _text(step: dict[str, Any], base: str | None) -> str:
    if step.get("text") is not None:
        return step["text"]
    p = Path(step["text_file"])
    return (p if p.is_absolute() or base is None else Path(base) / p).read_text(encoding="utf-8")


def compile_module(mod: dict[str, Any], clap_ms: int = 100) -> Program:
    """The program for one module, its expected length, and the text it must type."""
    check_module(mod)
    body: list[str] = []
    expected = 0.0
    verify: list[dict[str, str]] = []
    q = json.dumps
    for n, step in enumerate(mod["steps"], 1):
        kind = next(iter(step))
        if kind == "pause":
            body.append(f"  await __sleep({int(step['pause'])});")
            expected += step["pause"] / 1000.0
        elif kind == "ring":
            ms = int(step.get("ms", 700))
            body.append(f"  __ring(__need({q(step['ring'])}), {ms});")
            body.append(f"  await __sleep({ms});")
            expected += ms / 1000.0
        elif kind == "scroll":
            # The next step reads getBoundingClientRect: let a smooth scroll settle first.
            ms = int(step.get("ms", 900))
            body.append(
                f"  __scrollTo(__need({q(step['scroll'])}), {q(step.get('block', 'center'))});"
            )
            body.append(f"  await __sleep({ms});")
            expected += ms / 1000.0
        elif kind == "click":
            # Ring first: the highlight must be on screen before what it points at changes.
            ms = int(step.get("ms", 700))
            body.append(f"  __ring(__need({q(step['click'])}), {ms + 250});")
            body.append(f"  await __sleep({ms});")
            body.append(f"  __press(__need({q(step['click'])}));")
            expected += ms / 1000.0
        elif kind == "type":
            text = _text(step, mod.get("_base"))
            p = typing_plan(
                text,
                seed=int(step["seed"]),
                char_delay=float(step.get("char_delay", 0.055)),
                typo_chance=float(step.get("typo_chance", 0.0)),
            )
            body.append(f"  await __sleep({round(p.start_delay * 1000)});")
            body.append(
                f"  await __type(__need({q(step['type'])}), {q(p.ops, ensure_ascii=False)});"
            )
            # Read the value the moment typing ends: submitting clears the field later.
            body.append(
                f"  window.__demo.typed.push({{t: {q(step['type'])}, "
                f"v: __val(__need({q(step['type'])}))}});"
            )
            expected += p.seconds
            verify.append({"target": step["type"], "value": p.text})
        elif kind == "set":
            ms = int(step.get("ms", 600))
            tgt = q(step["set"])
            body.append(f"  __ring(__need({tgt}), {ms + 400});")
            body.append(f"  await __sleep({ms});")
            body.append(
                f"  {{ const el = __need({tgt}); el.focus(); "
                "Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value').set"
                f".call(el, {q(str(step['value']))}); "
                "el.dispatchEvent(new Event('input', {bubbles: true})); "
                "el.dispatchEvent(new Event('change', {bubbles: true})); }"
            )
            body.append("  await __sleep(400);")
            expected += (ms + 400) / 1000.0
        elif kind in ("wait", "gone"):
            body.append(
                f"  await __waitFor({q(step[kind])}, {int(step.get('timeout', 30000))}, "
                f"{'true' if kind == 'wait' else 'false'});"
            )
        elif kind == "follow":
            body.append(
                f"  await __follow({q(step['follow'])}, {q(step['approve'])}, "
                f"{int(step.get('hold', 2500))}, {int(step.get('ms', 1500))}, "
                f"{q(step.get('refuse', []))}, {int(step.get('max', 20))}, "
                f"{int(step.get('timeout', 900000))}, {q(bool(step.get('soft')))});"
            )
        elif kind == "caption":
            ms = int(step.get("ms", 0))
            body.append(f"  __caption({q(step['caption'])}, {ms});")
            if step.get("hold"):
                body.append(f"  await __sleep({ms});")
                expected += ms / 1000.0
        body.append(
            f"  window.__demo.marks.push([{n}, {q(kind)}, "
            "Math.round(performance.now() - window.__demo.t0)]);"
        )
        body.append(f"  window.__demo.at = {n};")
    js = (
        "(()=>{\n" + RUNTIME + "\n"
        "window.__demo = {at: 0, done: false, error: null, t0: null, t0_epoch: null, "
        "typed: [], marks: []};\n"
        "const __run = async () => {\n"
        f"  await __clap({int(clap_ms)});\n"
        "  window.__demo.t0 = performance.now();\n"
        "  window.__demo.t0_epoch = performance.timeOrigin + window.__demo.t0;\n"
        + "\n".join(body)
        + "\n};\n"
        "__run().then(() => { window.__demo.done = true; })\n"
        "       .catch(e => { window.__demo.error = String(e && e.message || e);\n"
        "                     window.__demo.done = true; });\n"
        "return true;\n"
        "})()\n"
    )
    return Program(mod["name"], js, round(expected, 2), verify)


def check_typed(program: Program, typed: list[dict[str, str]]) -> list[str]:
    """Differences between what the module should type and what the fields held."""
    problems = []
    if len(typed) != len(program.verify):
        problems.append(f"{len(typed)} typed field(s), expected {len(program.verify)}")
    for want, got in zip(program.verify, typed, strict=False):
        if got.get("v", "").rstrip("\n") != want["value"]:
            problems.append(f"{want['target']}: typed text differs from the module")
    return problems
