"""Property P8 (R13): editing, deleting, reordering or truncating any journal record is detected by verify_journal.

For random histories (1 to 8 records with random kinds, Unicode names including a lone surrogate, integers, nested data)
written by the real Journal, apply one random tampering to journal.jsonl or journal.head and require verification to fail.
Tamperings: edit a byte, insert a byte, delete a byte, delete a record, swap two records, duplicate a record, truncate at a
record boundary, truncate in the middle of a record, append a complete garbage line, replace the tail with records from another
history, remove the anchor, edit an anchor byte.

Two cases are NOT required to fail, because they are indistinguishable from a crash and the design says so:
  * a partial last line with no newline (a torn write): verify reports `torn_tail`, not an error, when the anchor agrees;
  * the anchor removed when exactly one record exists (a crash between the record and its anchor).
A third limit is tested in tests/unit/test_journal.py: whoever rewrites BOTH files consistently is not detected.
Every example also checks that the untampered journal verifies, so a verifier that rejects everything cannot pass."""
import json
import os
import sys
import tempfile

import pytest
from hypothesis import assume, event, given, strategies as st

from bones.journal import ANCHOR_NAME, JOURNAL_NAME, Journal, canonical, record_hash, verify_journal

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")

text = st.one_of(st.text(max_size=12), st.sampled_from(["caf\u00e9", "e\u0301", "\u4e2d", "\U0001f600", "\udc80", "a\\b", "%2e%2e", ""]))
leaf = st.one_of(st.none(), st.booleans(), st.integers(-2 ** 62, 2 ** 62), text)
data_values = st.recursive(leaf, lambda c: st.lists(c, max_size=3) | st.dictionaries(text, c, max_size=3), max_leaves=6)
records = st.lists(
    st.tuples(st.sampled_from(["intent", "done", "undone", "plan_begin", "plan_end", "recovered"]),
              st.dictionaries(text, data_values, max_size=4)),
    min_size=1, max_size=8)
modes = st.tuples(st.sampled_from(["kernel", "fdwalk"]), st.sampled_from(["atomic", "locked"]))


def write_history(directory, history, mode_pair, start=1):
    ticks = iter(range(start, start + 100))
    with Journal(directory, scope_mode=mode_pair[0], rename_mode=mode_pair[1], clock=lambda: next(ticks)) as journal:
        for kind, data in history:
            journal.append(kind, data)


def read(directory):
    return (open(os.path.join(directory, JOURNAL_NAME), "rb").read(), open(os.path.join(directory, ANCHOR_NAME), "rb").read())


def put(directory, journal=None, anchor=...):
    if journal is not None:
        with open(os.path.join(directory, JOURNAL_NAME), "wb") as f:
            f.write(journal)
    if anchor is None:
        os.remove(os.path.join(directory, ANCHOR_NAME))
    elif anchor is not ...:
        with open(os.path.join(directory, ANCHOR_NAME), "wb") as f:
            f.write(anchor)


@given(history=records, mode_pair=modes, other=records, data=st.data())
def test_p8_any_tampering_is_detected(history, mode_pair, other, data):
    with tempfile.TemporaryDirectory(prefix="bones-p8-") as tmp:
        d = os.path.join(tmp, "a")
        write_history(d, history, mode_pair)
        original_journal, original_anchor = read(d)
        assert verify_journal(d).ok, "the untampered journal must verify"
        lines = original_journal.split(b"\n")[:-1]
        n = len(lines)

        kind = data.draw(st.sampled_from([
            "edit_byte", "insert_byte", "delete_byte", "delete_record", "swap_records", "duplicate_record",
            "truncate_at_boundary", "truncate_mid_record", "append_garbage_line", "splice_other_history",
            "remove_anchor", "edit_anchor_byte", "edit_and_rehash_one_record", "delete_journal_file",
            "reformat_one_record"]))

        event(f"tamper: {kind}")
        if kind == "edit_byte":
            pos = data.draw(st.integers(0, len(original_journal) - 1))
            new = data.draw(st.integers(0, 255).filter(lambda b: b != original_journal[pos]))
            put(d, original_journal[:pos] + bytes([new]) + original_journal[pos + 1:])
        elif kind == "insert_byte":
            pos = data.draw(st.integers(0, len(original_journal) - 1))  # not at the very end: that is a torn tail
            put(d, original_journal[:pos] + bytes([data.draw(st.integers(0, 255))]) + original_journal[pos:])
        elif kind == "delete_byte":
            pos = data.draw(st.integers(0, len(original_journal) - 1))
            put(d, original_journal[:pos] + original_journal[pos + 1:])
        elif kind == "delete_record":
            i = data.draw(st.integers(0, n - 1))
            put(d, b"".join(line + b"\n" for j, line in enumerate(lines) if j != i))
        elif kind == "swap_records":
            assume(n >= 2)
            i, j = data.draw(st.tuples(st.integers(0, n - 1), st.integers(0, n - 1)).filter(lambda t: t[0] != t[1]))
            swapped = list(lines)
            swapped[i], swapped[j] = swapped[j], swapped[i]
            put(d, b"".join(line + b"\n" for line in swapped))
        elif kind == "duplicate_record":
            i, at = data.draw(st.integers(0, n - 1)), data.draw(st.integers(0, n))
            duplicated = list(lines)
            duplicated.insert(at, lines[i])
            put(d, b"".join(line + b"\n" for line in duplicated))
        elif kind == "truncate_at_boundary":
            keep = data.draw(st.integers(0, n - 1))
            put(d, b"".join(line + b"\n" for line in lines[:keep]))
        elif kind == "truncate_mid_record":
            cut = data.draw(st.integers(0, len(original_journal) - 1))
            put(d, original_journal[:cut])
        elif kind == "append_garbage_line":
            garbage = data.draw(st.binary(min_size=0, max_size=40).filter(lambda b: b"\n" not in b))
            put(d, original_journal + garbage + b"\n")
        elif kind == "splice_other_history":
            e = os.path.join(tmp, "b")
            write_history(e, other, mode_pair, start=5000)
            other_lines = read(e)[0].split(b"\n")[:-1]
            keep = data.draw(st.integers(0, n - 1))
            put(d, b"".join(line + b"\n" for line in lines[:keep] + other_lines))
        elif kind == "edit_and_rehash_one_record":  # a careful forger fixes the edited record's own hash, but not the chain
            i = data.draw(st.integers(0, n - 1))
            rec = json.loads(lines[i])
            rec["data"] = {**rec["data"], "forged": data.draw(st.integers(0, 10 ** 6))}
            rec["hash"] = record_hash({k: v for k, v in rec.items() if k != "hash"})
            forged = list(lines)
            forged[i] = canonical(rec)
            put(d, b"".join(line + b"\n" for line in forged))
        elif kind == "reformat_one_record":  # same JSON value and same hash fields, different bytes (spaces, key order)
            i = data.draw(st.integers(0, n - 1))
            style = data.draw(st.sampled_from(["spaces", "unsorted", "indent", "unicode"]))
            rec = json.loads(lines[i])
            if style == "spaces":
                text_ = json.dumps(rec, sort_keys=True)
            elif style == "unsorted":
                text_ = json.dumps(dict(reversed(list(rec.items()))), separators=(",", ":"))
            elif style == "indent":
                text_ = json.dumps(rec, sort_keys=True, indent=1).replace("\n", " ")
            else:
                text_ = json.dumps(rec, sort_keys=True, separators=(",", ":"), ensure_ascii=False)
            reformatted = list(lines)
            reformatted[i] = text_.encode("utf-8", "surrogatepass")  # a lone surrogate must reach the verifier, not crash the test
            put(d, b"".join(line + b"\n" for line in reformatted))
        elif kind == "delete_journal_file":
            os.remove(os.path.join(d, JOURNAL_NAME))
        elif kind == "remove_anchor":
            assume(n >= 2)  # with one record, a missing anchor looks exactly like a crash before the anchor was written
            put(d, anchor=None)
        else:
            pos = data.draw(st.integers(0, len(original_anchor) - 1))
            new = data.draw(st.integers(0, 255).filter(lambda b: b != original_anchor[pos]))
            put(d, anchor=original_anchor[:pos] + bytes([new]) + original_anchor[pos + 1:])

        now_journal, now_anchor = (open(os.path.join(d, JOURNAL_NAME), "rb").read() if os.path.exists(os.path.join(d, JOURNAL_NAME)) else None,
                                   open(os.path.join(d, ANCHOR_NAME), "rb").read() if os.path.exists(os.path.join(d, ANCHOR_NAME)) else None)
        assume((now_journal, now_anchor) != (original_journal, original_anchor))  # a no-op "tampering" is not tampering
        assert not verify_journal(d).ok, f"{kind}: tampering was not detected ({len(history)} records)"


@given(history=records, mode_pair=modes)
def test_p8_restoring_the_original_bytes_makes_it_verify_again(history, mode_pair):
    with tempfile.TemporaryDirectory(prefix="bones-p8-") as tmp:
        d = os.path.join(tmp, "a")
        write_history(d, history, mode_pair)
        j, a = read(d)
        put(d, j[: len(j) // 2])
        assert not verify_journal(d).ok or len(history) == 0
        put(d, j)
        assert verify_journal(d).ok
