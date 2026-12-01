"""Write-ahead journal: JSONL, fsync, hash chain, head anchor, `verify_journal` (R5, R13, R22).

The file format, the canonical encoding and the hash input are defined in design.md, section "Journal file format".
Read that first; this module implements it and nothing else. In short: each line is one canonical JSON record with
`seq`, `prev` and `hash`; `journal.head` stores the record count and head hash and is rewritten after every append,
which is what makes removal of the last records detectable.

What this does NOT give you: the chain is unkeyed. Someone who can write both files can rewrite the whole history,
recompute every hash and the anchor, and verification will pass. It is tamper-evident against accidental damage and
naive edits, not tamper-proof against the machine's own user.

`verify_journal_bytes` is a pure function over the two files' bytes; everything else is thin I/O around it.
"""
from __future__ import annotations

import hashlib
import json
import os
import re
import time
from dataclasses import dataclass, field
from typing import Any, Callable, Mapping

from .errors import Conflict, Rejected
from .ioops import Ops

VERSION = 1
GENESIS = "0" * 64
HASH_PREFIX = b"bones-journal-v1\n"
MAX_RECORD_BYTES = 65536
MAX_DEPTH = 32
JOURNAL_NAME = "journal.jsonl"
ANCHOR_NAME = "journal.head"
SCOPE_MODES = ("kernel", "fdwalk")
RENAME_MODES = ("atomic", "locked")
_KIND = re.compile(r"[a-z_]{1,32}")
_HEX64 = re.compile(r"[0-9a-f]{64}")
_FIELDS = {"v", "seq", "ts_ns", "scope_mode", "rename_mode", "kind", "data", "prev", "hash"}
_INT_LIMIT = 2 ** 63


# --- canonical encoding and hashing ------------------------------------------------------------------------------------

def canonical(obj: Any) -> bytes:
    """The one encoding used for hashing and for writing (design.md)."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), ensure_ascii=True, allow_nan=False).encode("ascii")


def record_hash(record_without_hash: Mapping[str, Any]) -> str:
    return hashlib.sha256(HASH_PREFIX + canonical(record_without_hash)).hexdigest()


def check_data(value: Any, where: str = "data", depth: int = 0) -> None:
    """Refuse anything the canonical encoding cannot represent exactly: floats, bytes, non-string keys, huge integers."""
    if depth > MAX_DEPTH:
        raise Rejected("R13.bad_record", f"{where}: nested more than {MAX_DEPTH} levels")
    if value is None or isinstance(value, (bool, str)):
        return
    if isinstance(value, int):
        if abs(value) >= _INT_LIMIT:
            raise Rejected("R13.bad_record", f"{where}: integer out of range")
        return
    if isinstance(value, (list, tuple)):
        for i, item in enumerate(value):
            check_data(item, f"{where}[{i}]", depth + 1)
        return
    if isinstance(value, dict):
        for key, item in value.items():
            if not isinstance(key, str):
                raise Rejected("R13.bad_record", f"{where}: object keys must be strings")
            check_data(item, f"{where}.{key[:40]}", depth + 1)
        return
    raise Rejected("R13.bad_record", f"{where}: {type(value).__name__} is not allowed (no floats or bytes; use integers or hex strings)")


@dataclass(frozen=True)
class Record:
    seq: int
    ts_ns: int
    scope_mode: str
    rename_mode: str
    kind: str
    data: Any
    prev: str
    hash: str
    v: int = VERSION

    def body(self) -> dict[str, Any]:
        return {"v": self.v, "seq": self.seq, "ts_ns": self.ts_ns, "scope_mode": self.scope_mode,
                "rename_mode": self.rename_mode, "kind": self.kind, "data": self.data, "prev": self.prev}

    def line(self) -> bytes:
        return canonical({**self.body(), "hash": self.hash}) + b"\n"


@dataclass(frozen=True)
class Problem:
    index: int | None   # record index (0-based), or None for a problem with the anchor or the file as a whole
    reason: str


@dataclass(frozen=True)
class Verification:
    ok: bool
    count: int                  # complete, valid records
    head: str                   # hash of the last valid record (GENESIS when empty)
    unanchored: int             # 0, or 1 when the last record is not yet in the anchor (allowed after a crash)
    torn_tail: bool             # a partial last line (crash during an append), consistent with the anchor
    problems: tuple[Problem, ...] = field(default_factory=tuple)
    records: tuple[Record, ...] = field(default_factory=tuple)

    def explain(self) -> str:
        if self.ok:
            return f"ok: {self.count} records, head {self.head[:12]}" + (", 1 unanchored" if self.unanchored else "") + (", torn tail" if self.torn_tail else "")
        first = self.problems[0]
        where = f"record {first.index}" if first.index is not None else "journal"
        return f"FAILED at {where}: {first.reason}"


# --- verification (pure) ---------------------------------------------------------------------------------------------

def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    out: dict[str, Any] = {}
    for key, value in pairs:
        if key in out:
            raise ValueError(f"duplicate key {key!r}")
        out[key] = value
    return out


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not allowed")


def _no_float(text: str) -> Any:
    raise ValueError("floating point numbers are not allowed")


def _parse_line(line: bytes, index: int, prev_hash: str) -> Record | str:
    """A Record, or a string naming what is wrong."""
    if line == b"":
        return "empty line"
    try:
        text = line.decode("ascii")
    except UnicodeDecodeError:
        return "not canonical: contains a non-ASCII byte"
    try:
        obj = json.loads(text, object_pairs_hook=_reject_duplicates, parse_float=_no_float, parse_constant=_no_constant)
    except (ValueError, RecursionError) as exc:
        return f"not valid JSON ({str(exc)[:80]})"
    if not isinstance(obj, dict):
        return "not a JSON object"
    if set(obj) != _FIELDS:
        missing, extra = sorted(_FIELDS - set(obj)), sorted(set(obj) - _FIELDS)
        return f"wrong fields (missing {missing}, unexpected {extra})"
    ints = ("v", "seq", "ts_ns")
    if any(type(obj[k]) is not int for k in ints):
        return "v, seq and ts_ns must be integers"
    if obj["v"] != VERSION:
        return f"unsupported version {obj['v']}"
    if not (isinstance(obj["kind"], str) and _KIND.fullmatch(obj["kind"])):
        return "bad kind"
    if obj["scope_mode"] not in SCOPE_MODES or obj["rename_mode"] not in RENAME_MODES:
        return "bad scope_mode or rename_mode"
    for name in ("prev", "hash"):
        if not (isinstance(obj[name], str) and _HEX64.fullmatch(obj[name])):
            return f"{name} is not a SHA-256 hex digest"
    if not isinstance(obj["data"], dict):
        return "data must be an object"
    try:
        check_data(obj["data"])
    except Rejected as exc:
        return exc.message
    if obj["seq"] != index:
        return f"seq is {obj['seq']} but this is record {index} (removed, duplicated or reordered record)"
    if obj["prev"] != prev_hash:
        return "prev does not match the previous record's hash (removed, reordered or edited record)"
    record = Record(seq=obj["seq"], ts_ns=obj["ts_ns"], scope_mode=obj["scope_mode"], rename_mode=obj["rename_mode"],
                    kind=obj["kind"], data=obj["data"], prev=obj["prev"], hash=obj["hash"])
    if record_hash(record.body()) != record.hash:
        return "hash does not match the record's content (edited record)"
    if record.line() != line + b"\n":
        return "not byte-identical to its canonical encoding"
    return record


def _parse_anchor(raw: bytes) -> tuple[int, str] | str:
    try:
        obj = json.loads(raw.decode("ascii"), object_pairs_hook=_reject_duplicates, parse_float=_no_float, parse_constant=_no_constant)
    except (ValueError, UnicodeDecodeError, RecursionError):
        return "anchor is not valid JSON"
    if not isinstance(obj, dict) or set(obj) != {"v", "count", "head"}:
        return "anchor has the wrong fields"
    if type(obj["v"]) is not int or obj["v"] != VERSION or type(obj["count"]) is not int or obj["count"] < 0:
        return "anchor has a bad version or count"
    if not (isinstance(obj["head"], str) and _HEX64.fullmatch(obj["head"])):
        return "anchor head is not a SHA-256 hex digest"
    if canonical(obj) + b"\n" != raw:
        return "anchor is not byte-identical to its canonical encoding"
    return obj["count"], obj["head"]


def verify_journal_bytes(journal: bytes, anchor: bytes | None) -> Verification:
    """Verify the two files' bytes. Stops at the first bad record (later records cannot be trusted)."""
    records: list[Record] = []
    parts = journal.split(b"\n")
    partial = parts.pop()  # after the last newline: b"" for a clean file, else a torn (or truncated) last line
    torn = partial != b""
    prev = GENESIS
    for index, line in enumerate(parts):
        parsed = _parse_line(line, index, prev)
        if isinstance(parsed, str):
            return Verification(False, len(records), prev, 0, False, (Problem(index, parsed),), tuple(records))
        records.append(parsed)
        prev = parsed.hash
    n = len(records)

    anchor_count, anchor_head = 0, GENESIS
    if anchor is not None:
        parsed_anchor = _parse_anchor(anchor)
        if isinstance(parsed_anchor, str):
            return Verification(False, n, prev, 0, torn, (Problem(None, parsed_anchor),), tuple(records))
        anchor_count, anchor_head = parsed_anchor
    problems: list[Problem] = []
    if anchor_count > n:
        problems.append(Problem(None, f"journal truncated: the anchor says {anchor_count} records, the journal has {n}"))
    elif anchor_count > 0 and records[anchor_count - 1].hash != anchor_head:
        problems.append(Problem(None, "the anchor's head hash does not match the record it points at (journal rewritten or anchor edited)"))
    elif anchor_count == 0 and anchor_head != GENESIS:
        problems.append(Problem(None, "an anchor with count 0 must carry the genesis head"))
    elif n - anchor_count > 1:
        problems.append(Problem(None, f"{n - anchor_count} records are not covered by the anchor (at most 1 is expected after a crash)"))
    if problems:
        return Verification(False, n, prev, 0, torn, tuple(problems), tuple(records))
    return Verification(True, n, prev, n - anchor_count, torn, (), tuple(records))


def verify_journal(directory: str, ops: Ops | None = None) -> Verification:
    """Read `journal.jsonl` and `journal.head` in `directory` and verify them. Writes nothing."""
    ops = ops or Ops()
    raw = ops.read_file(os.path.join(directory, JOURNAL_NAME))
    anchor = ops.read_file(os.path.join(directory, ANCHOR_NAME))
    if raw is None:
        if anchor is not None:
            return Verification(False, 0, GENESIS, 0, False, (Problem(None, "the journal file is missing but an anchor exists"),))
        return Verification(True, 0, GENESIS, 0, False)
    return verify_journal_bytes(raw, anchor)


# --- the journal -------------------------------------------------------------------------------------------------------

class Journal:
    """Append-only journal in `directory` (which must lie outside every scope). One writer at a time."""

    def __init__(self, directory: str, *, scope_mode: str, rename_mode: str, ops: Ops | None = None,
                 clock: Callable[[], int] = time.time_ns) -> None:
        if scope_mode not in SCOPE_MODES or rename_mode not in RENAME_MODES:
            raise ValueError("scope_mode must be kernel or fdwalk; rename_mode must be atomic or locked")
        self.directory = os.path.abspath(directory)
        self.scope_mode, self.rename_mode = scope_mode, rename_mode
        self._ops, self._clock = ops or Ops(), clock
        self._ops.makedirs(self.directory)
        self._path = os.path.join(self.directory, JOURNAL_NAME)
        self._anchor_path = os.path.join(self.directory, ANCHOR_NAME)
        self._fd: int | None = self._ops.open_append_locked(self._path)
        self._broken = False
        try:
            result = self.verify()
            if not result.ok:
                raise Rejected("R13.journal_invalid", result.explain())
        except BaseException:
            self.close()
            raise
        self._count, self._head, self.torn_tail = result.count, result.head, result.torn_tail
        self._unanchored = result.unanchored

    # --- reading -----------------------------------------------------------------------------------------------
    def verify(self) -> Verification:
        return verify_journal(self.directory, self._ops)

    def records(self) -> tuple[Record, ...]:
        """All records, re-read from disk and verified; raises Rejected if verification fails."""
        result = self.verify()
        if not result.ok:
            raise Rejected("R13.journal_invalid", result.explain())
        return result.records

    @property
    def count(self) -> int:
        return self._count

    @property
    def head(self) -> str:
        return self._head

    # --- writing -----------------------------------------------------------------------------------------------
    def append(self, kind: str, data: Mapping[str, Any] | None = None) -> Record:
        """Durably add one record: write, fsync, then update the anchor. Returns the record."""
        if self._fd is None:
            raise ValueError("journal is closed")
        if self._broken:
            raise Conflict("an earlier write failed; reopen the journal and recover before appending")
        if self.torn_tail:
            raise Conflict("the journal ends in a partial record (crash); repair it before appending")
        if not (isinstance(kind, str) and _KIND.fullmatch(kind)):
            raise Rejected("R13.bad_record", "kind must be 1 to 32 characters from a-z and _")
        payload = {} if data is None else data
        if not isinstance(payload, dict):
            raise Rejected("R13.bad_record", "data must be an object")
        check_data(payload)
        ts = self._clock()
        if type(ts) is not int or abs(ts) >= _INT_LIMIT:
            raise ValueError("the clock must return an integer number of nanoseconds")
        body = {"v": VERSION, "seq": self._count, "ts_ns": ts, "scope_mode": self.scope_mode,
                "rename_mode": self.rename_mode, "kind": kind, "data": payload, "prev": self._head}
        record = Record(seq=self._count, ts_ns=ts, scope_mode=self.scope_mode, rename_mode=self.rename_mode, kind=kind,
                        data=payload, prev=self._head, hash=record_hash(body))
        line = record.line()
        if len(line) > MAX_RECORD_BYTES:
            raise Rejected("R13.record_too_large", f"a record may be at most {MAX_RECORD_BYTES} bytes; this one is {len(line)}")
        try:
            self._ops.append(self._fd, line)
            self._ops.fsync(self._fd)
        except BaseException:
            self._broken = True
            raise
        self._count, self._head = self._count + 1, record.hash
        self._write_anchor()
        return record

    def _write_anchor(self) -> None:
        try:
            self._ops.write_atomic(self._anchor_path, canonical({"v": VERSION, "count": self._count, "head": self._head}) + b"\n")
        except BaseException:
            self._broken = True
            raise

    def repair_torn_tail(self) -> bool:
        """Remove a partial last line left by a crash (only when verification says the rest is consistent).
        Returns True if something was removed. Also re-writes a lagging anchor for a record we have verified."""
        if self._fd is None:
            raise ValueError("journal is closed")
        raw = self._ops.read_file(self._path) or b""
        complete = raw[: raw.rfind(b"\n") + 1]
        removed = len(complete) != len(raw)
        if removed:
            self._ops.truncate(self._fd, len(complete))
            self._ops.fsync(self._fd)
        self.torn_tail = False
        result = self.verify()
        if not result.ok:
            raise Rejected("R13.journal_invalid", result.explain())
        if result.unanchored:  # a crash between the record and its anchor: the record verified, so anchor it
            self._count, self._head = result.count, result.head
            self._write_anchor()
        self._broken = False
        return removed

    def close(self) -> None:
        if self._fd is not None:
            fd, self._fd = self._fd, None
            self._ops.close(fd)

    def __enter__(self) -> "Journal":
        return self

    def __exit__(self, *exc: object) -> None:
        self.close()
