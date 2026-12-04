"""What the hosted scorecard page shows (P-5, P-8). It reads ONLY what real runs wrote: `scorecard.json` (`make fuzz`), `mutants.json` (`make mutants`),
and the list of what is outside the guarantee from section 10 of `CONTRACT.md`. It adds no number of its own. A missing or malformed file is an error,
never a made-up default. Standard library only."""
from __future__ import annotations

import json
import os
import re
from typing import Any

MAX_BYTES = 2_000_000
SCHEMA = 1


class ScorecardError(Exception):
    """A result file is missing or not what a real run writes. The message names the file, never a path."""


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _read(folder: str, name: str) -> str:
    path = os.path.join(folder, name)
    try:
        if os.path.getsize(path) > MAX_BYTES:
            raise ScorecardError(f"{name} is larger than {MAX_BYTES} bytes")
        with open(path, encoding="utf-8") as handle:
            return handle.read()
    except OSError:
        raise ScorecardError(f"{name} is missing or unreadable") from None


def _json(folder: str, name: str) -> dict[str, Any]:
    try:
        value = json.loads(_read(folder, name), object_pairs_hook=_no_duplicates, parse_constant=lambda c: (_ for _ in ()).throw(ValueError(c)))
    except ValueError:
        raise ScorecardError(f"{name} is not valid JSON") from None
    if not isinstance(value, dict) or value.get("schema") != SCHEMA:
        raise ScorecardError(f"{name} is not a schema {SCHEMA} result file")
    return value


def _is_int(v: Any) -> bool:
    return type(v) is int


def _check_card(card: dict[str, Any]) -> None:
    commit = card.get("commit")
    ok = (isinstance(card.get("command"), str) and _is_int(card.get("seed")) and _is_int(card.get("trials_per_check")) and isinstance(card.get("generated_at_utc"), str)
          and isinstance(commit, dict) and isinstance(commit.get("hash"), str) and isinstance(commit.get("dirty"), bool) and isinstance(card.get("environment"), dict)
          and isinstance(card.get("checks"), dict) and isinstance(card.get("limits"), list) and isinstance(card.get("ok"), bool) and isinstance(card.get("failures"), list)
          and _is_int(card.get("failures_total")))
    if not ok:
        raise ScorecardError("scorecard.json lacks fields a real run always writes")


def _check_mutants(muts: dict[str, Any]) -> None:
    total, killed = muts.get("total"), muts.get("killed")
    ok = (_is_int(total) and _is_int(killed) and 0 <= killed <= total and isinstance(muts.get("survivors"), list) and isinstance(muts.get("command"), str)
          and isinstance(muts.get("mutants"), list) and isinstance(muts.get("generated_at_utc"), str))
    if not ok:
        raise ScorecardError("mutants.json lacks fields a real run always writes")


def outside_the_guarantee(contract_text: str) -> list[str]:
    """The bullets of section 10 of the contract, as plain text."""
    lines = contract_text.splitlines()
    start = next((i for i, l in enumerate(lines) if re.match(r"^##\s+10\.", l)), None)
    if start is None:
        raise ScorecardError("CONTRACT.md has no section 10 (outside the guarantee)")
    out: list[str] = []
    for line in lines[start + 1:]:
        if line.startswith("## "):
            break
        if line.startswith("- "):
            out.append(line[2:].replace("**", "").replace("`", "").strip())
    if not out:
        raise ScorecardError("section 10 of CONTRACT.md lists nothing")
    return out


def load(docs_dir: str) -> dict[str, Any]:
    card = _json(docs_dir, "scorecard.json")
    muts = _json(docs_dir, "mutants.json")
    _check_card(card)
    _check_mutants(muts)
    return {"scorecard": card, "mutants": muts, "outside_the_guarantee": outside_the_guarantee(_read(docs_dir, "CONTRACT.md")),
            "sources": {"scorecard": "docs/scorecard.json (make fuzz)", "mutants": "docs/mutants.json (make mutants)", "guarantee": "docs/CONTRACT.md section 10"}}
