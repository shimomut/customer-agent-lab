# 0031: Demo video recording (`purpose: demo`)

- Status: accepted for the local backend; AgentCore pending a spike
- Date: 2026-12-18
- Issue: #66

## Context

design.md lists demo video recording (explore → script → record → edit) as a use case,
and ADR 0016 left it out. Decision on #66 (2026-12-18): fold in the operator's existing
scripted demo-recording workflow, so other teams can use it, keeping only the generic,
public-safe parts here and product-specific content in private test directories.

That workflow, proven on real products, rests on these points:

- A long demo is built from short **modules**, each recorded as its own take, so a product
  change costs one take, not the whole video.
- A module runs as **one program in the page**, on the page's own clock. Driving the UI
  with one call per action lost about 8 seconds in 36 to round trips no one could see,
  and made the timeline unknowable. The program marks every step boundary; the marks, not
  arithmetic over the declared pauses, map steps to video time.
- **`pause` is pacing, `wait` is correctness.** A wait fails the take on timeout; a pause
  records a screen where nothing happened and looks like a good take.
- Typing follows a **seeded plan**, so a retake types identically; typos are off for
  customer-facing video. Budget about 95 ms per character.
- A take is **refused** when a selector stops matching, a wait times out, or the typed
  text differs from the module.
- Content gates: rehearse the whole journey once before scripting; route around known
  defects rather than filming them; use an account with no one else's data; clear
  first-run prompts and consent banners before rolling; reload before each take; write the
  narration yourself and never lift numbers from the product's own generated text, which
  can be derived or mislabelled; narration first, then set the pauses from its length.
- That implementation captured a desktop Chrome window on macOS. Most of its pre-flight
  checks exist because screen capture records whatever is on screen: windows drawn over
  the page, the browser's bookmarks bar, wrong crop geometry across displays.

## Decision

- `purpose: demo` is a **rehearsal**. The Customer Agent walks the guide's happy path as a
  presenter, with a `section` note per journey step and observations for anything that
  would spoil a take (defects, workarounds, long waits, pop-ups, other people's data, the
  screen each step ends on). The built-in rubric `demo` has the Judge write a *Demo plan*:
  every step, `filmable` (`yes`, `route_around`, `no`, `not_reached`), the reason, and
  the end screen; the harness adds minutes per step from the section notes.
- The operator (or a coding agent, ADR 0018) writes **module JSON files** from that plan
  in the product's own (private) test directory. The step language and the in-page
  runtime come from the existing workflow (`demo/timeline.py`). The typing model is
  rewritten here (`demo/typeplan.py`) because the original depends on a private tool.
- `customer-agent-lab demo record <module>` records a take with **Playwright video** of the
  viewport, on the local backend's Chromium. Only the page is recorded, so browser chrome
  and other windows cannot reach the file, and the window-geometry checks are not needed.
  The video starts when the page opens; the program reports the epoch time of its
  timeline 0, right after a short magenta clapperboard, and ffmpeg cuts and encodes the
  take from there (H.264, 30 fps, 4:2:0) so that takes join by stream copy. Each take
  gets `<name>.marks.json`.
- Recording uses `allowed_domains` from the test. Text that must not appear (account IDs,
  names) is replaced in the page as it renders (`--mask`), because video cannot be masked
  after the fact; the CLI warns when the test masks account IDs in evidence.
- Sign-in for takes: `demo login` opens a visible browser, the operator signs in by hand,
  and the session is saved to a file (mode 0600, under the gitignored `runs/`) that
  `demo record --storage-state` reuses. Any sign-in works this way, and no credential
  passes through the harness.
- `demo build OUT TAKES...` joins takes after checking that they match, and prints the
  module boundaries the narration is written against. Narration audio and subtitles are
  added afterwards, outside this repository.
- **AgentCore** is not supported yet. AgentCore Browser's own recording is a DOM replay,
  not video (ADR 0004). Before building it, a spike checks CDP screencast
  (`Page.startScreencast`) over the existing connection, with frames encoded by ffmpeg in
  the Runtime container or a batch job (never in Lambda, D14).

## Consequences

- A team can rehearse a demo as a lab run, script modules from the report, and record and
  re-record takes on a laptop without the macOS-specific capture pipeline.
- Playwright renders the page itself, so OS-level effects (the real cursor, native
  dialogs) do not appear; the drawn ring stands in for pointer highlights, as before.
- Takes are recorded headless by default; `--headed` shows the browser.
- The macOS screen-capture backend (for desktop apps such as an editor over CDP) stays in
  the operator's private tooling.
