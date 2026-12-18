"""Evidence store: everything a run produces goes under ``<runs_root>/<run_id>/``.

Layout::

    <run_id>/
      manifest.json        # evidence list handed to the Judge (schemas/manifest.schema.json)
      journal.jsonl        # every evidence item, in order, as it was recorded
      evidence/            # files referenced by the manifest
      workspace/           # scratch dir for the Customer Agent's commands (not evidence)
      agent_transcript.jsonl # Customer Agent's full conversation, appended as it happens,
                             # with summarization events (ADR 0023); NOT given to the Judge (D3)
"""

from __future__ import annotations

import json
import re
import secrets
import threading
from dataclasses import asdict, dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

TRANSCRIPT_FILE = "agent_transcript.jsonl"

EVIDENCE_KINDS = (
    "command",
    "screenshot",
    "page",
    "note",
    "approval",
    "guide",
    "browser",
    "fault",  # injected by the harness (ADR 0011); never shown to the Customer Agent
)


def utcnow() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds").replace("+00:00", "Z")


def new_run_id(now: datetime | None = None) -> str:
    """``YYYYMMDDTHHMMSSZ-xxxxxx``: sortable, unique enough, safe for tags and paths."""
    now = now or datetime.now(UTC)
    return f"{now:%Y%m%dT%H%M%SZ}-{secrets.token_hex(3)}"


class Masker:
    """Replaces sensitive values with placeholders in text bound for evidence or the model.

    Known values (e.g. the test account ID) map to stable placeholders that can be
    reversed with :meth:`unmask`, so the agent can still refer to them. Credential-shaped
    strings are always redacted and never reversible.
    """

    _CREDENTIAL_PATTERNS = (
        re.compile(r"\b(?:AKIA|ASIA)[A-Z0-9]{16}\b"),
        re.compile(
            r"(?i)(\"?(?:aws_)?(?:secret_?access_?key|session_?token|secretaccesskey|sessiontoken)"
            r"\"?\s*[:=]\s*\"?)([A-Za-z0-9/+=]{16,})"
        ),
        # Bearer values in URL query strings: console sign-in (``SigninToken``), SigV4/SigV2
        # presigned URLs (``aws s3 presign`` and similar), and SageMaker presigned URLs
        # (Studio ``token``, notebook instance and MLflow ``authToken``). The rest of the
        # URL stays readable. Also matches URL-encoded (``%26token%3D``) and JSON-escaped
        # (``\u0026token=``) parameters.
        re.compile(
            r"(?i)((?:\b|(?<=%26)|(?<=%3F)|(?<=\\u0026))"
            r"(?:SigninToken|X-Amz-Signature|X-Amz-Credential|X-Amz-Security-Token|Signature"
            r"|authToken|token)(?:=|%3D))(?:(?!%26)[^&\s\"'\\<>#])+"
        ),
    )

    def __init__(self, known: dict[str, str] | None = None) -> None:
        # placeholder -> real value
        self._known: dict[str, str] = {}
        for value, placeholder in (known or {}).items():
            self.add(value, placeholder)

    def add(self, value: str, placeholder: str) -> None:
        if value:
            self._known[placeholder] = value

    def add_account(self, account_id: str, placeholder: str = "<account-id>") -> None:
        """Mask an account ID, including the console's ``1234-5678-9012`` display form."""
        self.add(account_id, placeholder)
        if len(account_id) == 12 and account_id.isdigit():
            dashed = f"{account_id[:4]}-{account_id[4:8]}-{account_id[8:]}"
            self.add(dashed, placeholder[:-1] + "-dashed>")

    def mask(self, text: str) -> str:
        for placeholder, value in self._known.items():
            text = text.replace(value, placeholder)
        text = self._CREDENTIAL_PATTERNS[0].sub("<redacted-access-key-id>", text)
        text = self._CREDENTIAL_PATTERNS[1].sub(r"\1<redacted>", text)
        text = self._CREDENTIAL_PATTERNS[2].sub(r"\1<redacted>", text)
        return text

    def unmask(self, text: str) -> str:
        for placeholder, value in self._known.items():
            text = text.replace(placeholder, value)
        return text

    def pairs(self) -> list[tuple[str, str]]:
        """(placeholder, real value) pairs, for masking outside Python (e.g. in a page)."""
        return list(self._known.items())


@dataclass
class EvidenceItem:
    seq: int
    kind: str
    summary: str
    recorded_at: str
    path: str | None = None  # relative to the run directory
    data: dict[str, Any] = field(default_factory=dict)


class EvidenceStore:
    """Thread-safe recorder for one run's evidence."""

    def __init__(self, runs_root: str | Path, run_id: str, masker: Masker | None = None) -> None:
        self.run_id = run_id
        self.run_dir = Path(runs_root) / run_id
        self.evidence_dir = self.run_dir / "evidence"
        self.workspace_dir = self.run_dir / "workspace"
        self.masker = masker or Masker()
        self.items: list[EvidenceItem] = []
        self._lock = threading.Lock()
        for d in (self.evidence_dir, self.workspace_dir):
            d.mkdir(parents=True, exist_ok=True)

    def _next_name(self, kind: str, suffix: str) -> tuple[int, Path]:
        seq = len(self.items) + 1
        return seq, self.evidence_dir / f"{seq:04d}-{kind}{suffix}"

    def record(
        self,
        kind: str,
        summary: str,
        *,
        text: str | None = None,
        json_data: Any = None,
        binary: bytes | None = None,
        suffix: str | None = None,
        data: dict[str, Any] | None = None,
    ) -> EvidenceItem:
        """Record an item, optionally with a file. Text and JSON content is masked."""
        if kind not in EVIDENCE_KINDS:
            raise ValueError(f"unknown evidence kind: {kind}")
        with self._lock:
            seq = len(self.items) + 1
            rel: str | None = None
            if text is not None or json_data is not None or binary is not None:
                if binary is not None:
                    content: bytes = binary
                    default_suffix = ".bin"
                elif json_data is not None:
                    raw = json.dumps(json_data, indent=2, ensure_ascii=False, default=str)
                    content = self.masker.mask(raw).encode()
                    default_suffix = ".json"
                else:
                    content = self.masker.mask(text or "").encode()
                    default_suffix = ".txt"
                _, path = self._next_name(kind, suffix or default_suffix)
                path.write_bytes(content)
                rel = str(path.relative_to(self.run_dir))
            item = EvidenceItem(
                seq=seq,
                kind=kind,
                summary=self.masker.mask(summary),
                recorded_at=utcnow(),
                path=rel,
                data=json.loads(self.masker.mask(json.dumps(data or {}, default=str))),
            )
            self.items.append(item)
            with (self.run_dir / "journal.jsonl").open("a", encoding="utf-8") as f:
                f.write(json.dumps(asdict(item), ensure_ascii=False) + "\n")
            return item

    def write_json(self, name: str, data: Any) -> Path:
        path = self.run_dir / name
        raw = json.dumps(data, indent=2, ensure_ascii=False, default=str)
        path.write_text(self.masker.mask(raw) + "\n", encoding="utf-8")
        return path

    def items_as_objects(self) -> list[EvidenceItem]:
        with self._lock:
            return list(self.items)

    def items_as_dicts(self) -> list[dict[str, Any]]:
        with self._lock:
            return [asdict(i) for i in self.items]
