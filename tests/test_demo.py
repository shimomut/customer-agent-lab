"""Demo recording (ADR 0031): typing plans, module compilation, takes, and joining."""

import http.server
import json
import shutil
import threading
from pathlib import Path

import pytest

from customer_agent_lab.demo import record, typeplan
from customer_agent_lab.demo.timeline import ModuleError, check_typed, compile_module

MODULE = {
    "name": "m01",
    "url": "http://127.0.0.1/",
    "ready": "#box",
    "viewport": [640, 360],
    "steps": [
        {"pause": 100},
        {"ring": "#box", "ms": 100},
        {"type": "#box", "text": "Hello, world. 42", "seed": 7},
        {"click": "@Go", "ms": 100},
        {"wait": "~done", "timeout": 5000},
        {"pause": 100},
    ],
}


def test_a_seed_types_identically_and_plans_check_themselves():
    a = typeplan.plan("Hello, world.\nNext line", seed=3)
    b = typeplan.plan("Hello, world.\nNext line", seed=3)
    assert a.ops == b.ops and typeplan.replay(a.ops) == "Hello, world.\nNext line"
    assert typeplan.plan("Hello, world.", seed=4).ops != a.ops
    assert not any("bs" in op for op in a.ops)  # no typos unless asked for
    typos = typeplan.plan("the quick brown fox jumps over the lazy dog", seed=1, typo_chance=0.5)
    assert any("bs" in op for op in typos.ops)
    assert typeplan.replay(typos.ops) == typos.text
    assert 0.5 < a.seconds < 5
    with pytest.raises(ValueError):
        typeplan.plan("\n", seed=1)


def test_compile_marks_every_step_and_lists_what_must_be_typed():
    program = compile_module(json.loads(json.dumps(MODULE)))
    assert program.js.count("window.__demo.marks.push") == len(MODULE["steps"])
    assert program.verify == [{"target": "#box", "value": "Hello, world. 42"}]
    assert program.expected_seconds > 0.3
    assert check_typed(program, [{"t": "#box", "v": "Hello, world. 42"}]) == []
    assert check_typed(program, [{"t": "#box", "v": "Hello"}]) == [
        "#box: typed text differs from the module"
    ]
    assert "1 typed field(s)" not in " ".join(check_typed(program, []))


@pytest.mark.parametrize(
    ("change", "message"),
    [
        ({"url": ""}, "needs url"),
        ({"steps": []}, "no steps"),
        ({"steps": [{"dance": 1}]}, "unrecognised"),
        ({"steps": [{"type": "#box", "text": "x"}]}, "seed"),
        ({"viewport": [1, 2, 3]}, "viewport"),
    ],
)
def test_bad_modules_are_refused(change, message):
    with pytest.raises(ModuleError, match=message):
        compile_module({**MODULE, **change})


def test_build_checks_takes_match_and_reports_boundaries(tmp_path):
    takes = []
    for name in ("m01", "m02"):
        p = tmp_path / f"{name}.mp4"
        p.write_bytes(b"x")
        takes.append(p)
    info = {"signature": "640x360 30/1 yuv420p h264", "duration": 4.0}
    out = record.build_video(tmp_path / "demo.mp4", takes, prober=lambda p: info)
    assert out["boundaries"] == [
        {"take": "m01", "start_seconds": 0.0},
        {"take": "m02", "start_seconds": 4.0},
    ]
    other = {"signature": "1280x720 30/1 yuv420p h264", "duration": 1.0}
    with pytest.raises(ValueError, match="cannot stream-copy"):
        record.build_video(
            tmp_path / "demo.mp4", takes, prober=lambda p: info if p == takes[0] else other
        )


PAGE = b"""<!doctype html><html><body>
<input id="box"><button onclick="document.getElementById('out').textContent='done'">Go</button>
<p id="out"></p><p>Account 111122223333</p></body></html>"""


@pytest.fixture
def site():
    class Handler(http.server.BaseHTTPRequestHandler):
        def do_GET(self):
            self.send_response(200)
            self.send_header("Content-Type", "text/html")
            self.end_headers()
            self.wfile.write(PAGE)

        def log_message(self, *a):
            pass

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{server.server_address[1]}/"
    server.shutdown()


def _chromium_available():
    try:
        from playwright.sync_api import sync_playwright

        with sync_playwright() as pw:
            pw.chromium.launch().close()
        return True
    except Exception:
        return False


@pytest.mark.skipif(not _chromium_available(), reason="needs Playwright Chromium")
def test_records_a_take_with_marks(site, tmp_path):
    mod = {**MODULE, "url": site}
    encoded = {}

    def encoder(raw, out, offset, duration, size):
        encoded.update(raw=raw, offset=offset, duration=duration, size=size)
        shutil.copyfile(raw, out.with_suffix(".webm"))
        return out.with_suffix(".webm")

    result = record.record_take(
        mod,
        tmp_path,
        allowed_domains=["127.0.0.1"],
        mask=[("111122223333", "<account-id>")],
        encoder=encoder,
    )
    assert [m["kind"] for m in result["marks"]] == [next(iter(s)) for s in MODULE["steps"]]
    assert result["measured_seconds"] >= result["expected_seconds"] * 0.8
    assert encoded["size"] == [640, 360] and encoded["offset"] > 0
    assert Path(result["take"]).stat().st_size > 0
    assert json.loads((tmp_path / "m01.marks.json").read_text())["name"] == "m01"


@pytest.mark.skipif(not _chromium_available(), reason="needs Playwright Chromium")
def test_a_selector_that_stops_matching_refuses_the_take(site, tmp_path):
    mod = {**MODULE, "url": site, "steps": [{"wait": "#missing", "timeout": 300}]}
    with pytest.raises(record.TakeRefused, match="timed out waiting for #missing"):
        record.record_take(mod, tmp_path, allowed_domains=["127.0.0.1"])
    assert (tmp_path / "m01.refused.json").exists()


def test_a_url_outside_allowed_domains_is_refused(tmp_path):
    with pytest.raises(record.TakeRefused, match="allowed_domains"):
        record.record_take(
            {**MODULE, "url": "https://elsewhere.example.com/"},
            tmp_path,
            allowed_domains=["example.org"],
        )
