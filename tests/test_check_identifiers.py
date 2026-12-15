"""Tests for scripts/check_identifiers.py (issue #13)."""

import importlib.util
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPT = Path(__file__).resolve().parents[1] / "scripts" / "check_identifiers.py"
_spec = importlib.util.spec_from_file_location("check_identifiers", SCRIPT)
ci = importlib.util.module_from_spec(_spec)
sys.modules[_spec.name] = ci
_spec.loader.exec_module(ci)

# Built at runtime so this file never contains a non-placeholder account ID.
REAL_ID = "".join(str(d) for d in (9, 8, 7, 6, 5, 4, 3, 2, 1, 0, 9, 8))


def test_placeholders_are_allowed():
    text = "arn:aws:iam::123456789012:role/x and 111122223333 and <test-account-id>"
    assert ci.scan_text("f", text, []) == []


def test_account_id_and_arn_are_flagged_and_masked():
    findings = ci.scan_text("f", f"a\nid {REAL_ID}\narn:aws:s3:us-west-2:{REAL_ID}:x", [])
    assert [(f.line, f.kind) for f in findings] == [(2, "account ID"), (3, "account ID")]
    assert REAL_ID not in str(findings[0])
    assert str(findings[0]).startswith("f:2: account ID: 98")


@pytest.mark.parametrize("text", [REAL_ID + "3", "x" + REAL_ID, "sha256:ab" + REAL_ID + "cd"])
def test_longer_numbers_and_hashes_are_ignored(text):
    assert ci.scan_text("f", text, []) == []


def test_private_patterns_from_file_and_env(tmp_path):
    (tmp_path / ci.PATTERNS_FILE).write_text("# comment\n\nsecret-team\n")
    patterns = ci.load_private_patterns(tmp_path, env={})
    assert [f.kind for f in ci.scan_text("f", "Ask Secret-Team", patterns)] == ["private pattern"]

    other = tmp_path / "other.txt"
    other.write_text(r"proj-\d+")
    patterns = ci.load_private_patterns(tmp_path, env={ci.PATTERNS_ENV: str(other)})
    assert len(ci.scan_text("f", "proj-42 secret-team", patterns)) == 1


def test_missing_patterns_file_is_fine(tmp_path):
    assert ci.load_private_patterns(tmp_path, env={}) == []


def test_invalid_pattern_exits(tmp_path):
    (tmp_path / ci.PATTERNS_FILE).write_text("(unclosed\n")
    with pytest.raises(SystemExit, match="invalid pattern"):
        ci.load_private_patterns(tmp_path, env={})


def _git(repo, *args):
    subprocess.run(["git", *args], cwd=repo, check=True, capture_output=True)


@pytest.fixture
def repo(tmp_path, monkeypatch):
    _git(tmp_path, "init", "-q")
    _git(tmp_path, "config", "user.email", "test@example.com")
    _git(tmp_path, "config", "user.name", "Test")
    monkeypatch.chdir(tmp_path)
    monkeypatch.delenv(ci.PATTERNS_ENV, raising=False)
    return tmp_path


def test_main_tracked_files_and_binary(repo, capsys):
    (repo / "ok.txt").write_text("123456789012\n")
    (repo / "bin.dat").write_bytes(b"\0" + REAL_ID.encode())
    _git(repo, "add", ".")
    assert ci.main([]) == 0

    (repo / "bad.txt").write_text(f"x {REAL_ID}\n")
    _git(repo, "add", "bad.txt")
    assert ci.main([]) == 1
    assert "bad.txt:1: account ID" in capsys.readouterr().err


def test_main_staged_checks_index_not_worktree(repo):
    (repo / "a.txt").write_text(f"{REAL_ID}\n")
    _git(repo, "add", "a.txt")
    (repo / "a.txt").write_text("clean\n")
    assert ci.main(["--staged"]) == 1


def test_main_message_ignores_comment_lines(repo, tmp_path):
    msg = tmp_path / "MSG"
    msg.write_text(f"Fix thing\n# {REAL_ID} in template comment\n")
    assert ci.main(["--message", str(msg)]) == 0
    msg.write_text(f"Fix account {REAL_ID}\n")
    assert ci.main(["--message", str(msg)]) == 1


def test_main_commits(repo):
    (repo / "a.txt").write_text("a\n")
    _git(repo, "add", ".")
    _git(repo, "commit", "-qm", "clean")
    assert ci.main(["--commits", "HEAD"]) == 0
    _git(repo, "commit", "-q", "--allow-empty", "-m", f"leak {REAL_ID}")
    assert ci.main(["--commits", "HEAD~1..HEAD"]) == 1
