"""A seeded, human-looking typing plan for demo modules (ADR 0031).

The plan is decided before anything is recorded, so a retake with the same seed types with
the same rhythm and the join still matches the narration. It is a list of operations
``{"t": char, "g": ms}`` (type a character, then pause) and ``{"bs": 1, "g": ms}``
(Backspace). The tempo drifts between words; capitals, digits, and symbols are slower;
pauses are longer after clauses and sentences. Typos are off by default: on a customer
video, a typo fixed with Backspace reads as sloppy, not authentic.

The plan checks itself by replaying the operations and refuses one that would not leave
exactly the text behind.
"""

from __future__ import annotations

import random
from dataclasses import dataclass, field
from typing import Any

START_DELAY = 0.3
JITTER = 0.35
HESITATION_CHANCE = 0.015
# Keys next to each other on a QWERTY keyboard, for typos.
_ROWS = ("qwertyuiop", "asdfghjkl", "zxcvbnm")


@dataclass
class Plan:
    text: str
    ops: list[dict[str, Any]] = field(default_factory=list)
    start_delay: float = START_DELAY

    @property
    def seconds(self) -> float:
        """Screen time: the start delay and every pause but the last, which no one waits."""
        return round(self.start_delay + sum(op["g"] for op in self.ops[:-1]) / 1000.0, 3)


def _neighbor(ch: str, rng: random.Random) -> str | None:
    low = ch.lower()
    for row in _ROWS:
        i = row.find(low)
        if i >= 0:
            options = [row[j] for j in (i - 1, i + 1) if 0 <= j < len(row)]
            pick = rng.choice(options)
            return pick.upper() if ch.isupper() else pick
    return None


def _gap(prev: str, ch: str, base: float, tempo: float, rng: random.Random) -> float:
    g = base * tempo
    if ch.isupper() or ch.isdigit() or not (ch.isalnum() or ch.isspace()):
        g *= 1.4
    if prev in ",;:" and ch == " ":
        g *= 3.0
    elif prev in ".!?" and ch == " ":
        g *= 5.0
    elif ch == "\n":
        g *= 4.0
    g *= rng.uniform(1 - JITTER, 1 + JITTER)
    if rng.random() < HESITATION_CHANCE:
        g += rng.uniform(0.3, 0.8)
    return g


def replay(ops: list[dict[str, Any]]) -> str:
    out: list[str] = []
    for op in ops:
        if op.get("bs"):
            if out:
                out.pop()
        else:
            out.append(op["t"])
    return "".join(out)


def plan(text: str, *, seed: int, char_delay: float = 0.055, typo_chance: float = 0.0) -> Plan:
    text = text.replace("\r\n", "\n").replace("\r", "\n").rstrip("\n")
    if not text:
        raise ValueError("nothing to type")
    rng = random.Random(seed)
    tempo = 1.0
    ops: list[dict[str, Any]] = []
    prev = ""
    for ch in text:
        if ch == " ":
            tempo = min(1.4, max(0.7, tempo * rng.uniform(0.9, 1.1)))
        if typo_chance and ch.isalpha() and rng.random() < typo_chance:
            wrong = _neighbor(ch, rng)
            if wrong:
                ops.append(
                    {"t": wrong, "g": round(_gap(prev, wrong, char_delay, tempo, rng) * 1000)}
                )
                ops.append({"bs": 1, "g": round(rng.uniform(0.15, 0.35) * 1000)})
        ops.append({"t": ch, "g": round(_gap(prev, ch, char_delay, tempo, rng) * 1000)})
        prev = ch
    if replay(ops) != text:
        raise ValueError("the typing plan failed its self-check")
    return Plan(text, ops)
