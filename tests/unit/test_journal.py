"""T4: the on-disk journal (R5, R13, R22). The format is defined in design.md "Journal file format"."""
import hashlib
import json
import os
import sys

import pytest

from bones.errors import Conflict, Rejected
from bones.ioops import Ops
from bones.journal import (
    ANCHOR_NAME, GENESIS, JOURNAL_NAME, MAX_RECORD_BYTES, Journal, canonical, record_hash, verify_journal,
    verify_journal_bytes,
)

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")


@pytest.fixture
def jdir(tmp_path):
    return str(tmp_path / "state")


def open_journal(jdir, **kw):
    kw.setdefault("scope_mode", "fdwalk")
    kw.setdefault("rename_mode", "atomic")
    kw.setdefault("clock", lambda: 1_000)
    return Journal(jdir, **kw)


def filled(jdir, n=5):
    with open_journal(jdir) as j:
        for i in range(n):
            j.append("intent" if i % 2 == 0 else "done", {"i": i, "name": f"file-{i}.txt"})
    return os.path.join(jdir, JOURNAL_NAME), os.path.join(jdir, ANCHOR_NAME)


def lines_of(path):
    return open(path, "rb").read().split(b"\n")[:-1]


def write_lines(path, lines):
    with open(path, "wb") as f:
        f.write(b"".join(line + b"\n" for line in lines))


# --- the format, pinned independently of the implementation -------------------------------------------------------------

def test_known_answer_the_hash_input_is_what_the_design_says():
    body = {"v": 1, "seq": 0, "ts_ns": 7, "scope_mode": "kernel", "rename_mode": "atomic", "kind": "intent",
            "data": {"z": 1, "a": ["caf\u00e9", None, True]}, "prev": GENESIS}
    by_hand = ('{"data":{"a":["caf\\u00e9",null,true],"z":1},"kind":"intent","prev":"' + GENESIS +
               '","rename_mode":"atomic","scope_mode":"kernel","seq":0,"ts_ns":7,"v":1}')
    assert canonical(body) == by_hand.encode("ascii")
    expected = hashlib.sha256(b"bones-journal-v1\n" + by_hand.encode("ascii")).hexdigest()
    assert record_hash(body) == expected
    # pinned: computed with plain hashlib over the hand-written string above (not with the implementation),
    # so an accidental change of the format shows up here
    assert expected == "cd761f1514258453bc130cb3380153e68843b11ba9731704059284a3ab340c6d"


def test_a_line_on_disk_is_canonical_sorted_ascii_with_a_newline(jdir):
    jpath, apath = filled(jdir, 2)
    first = lines_of(jpath)[0]
    obj = json.loads(first)
    assert list(obj) == sorted(obj) == ["data", "hash", "kind", "prev", "rename_mode", "scope_mode", "seq", "ts_ns", "v"]
    assert first.isascii() and b" " not in first.replace(b"file-0.txt", b"")
    assert obj["prev"] == GENESIS and obj["seq"] == 0 and obj["scope_mode"] == "fdwalk" and obj["rename_mode"] == "atomic"
    anchor = open(apath, "rb").read()
    assert anchor == canonical({"v": 1, "count": 2, "head": json.loads(lines_of(jpath)[1])["hash"]}) + b"\n"


def test_non_ascii_and_non_utf8_names_round_trip_losslessly(jdir):
    names = ["caf\u00e9", "e\u0301", "\u4e2d\u6587", "\U0001f600", os.fsdecode(b"bad\xff\xfename"), "\udc80"]
    with open_journal(jdir) as j:
        for name in names:
            j.append("intent", {"path": name})
    result = verify_journal(jdir)
    assert result.ok and [r.data["path"] for r in result.records] == names  # no normalisation of any kind


def test_records_chain_and_carry_the_modes_and_the_injected_clock(jdir):
    ticks = iter(range(100, 200))
    with open_journal(jdir, scope_mode="kernel", rename_mode="locked", clock=lambda: next(ticks)) as j:
        a = j.append("intent", {"x": 1})
        b = j.append("done", {})
    assert (a.seq, b.seq, a.prev, b.prev) == (0, 1, GENESIS, a.hash)
    assert (a.ts_ns, b.ts_ns, a.scope_mode, a.rename_mode) == (100, 101, "kernel", "locked")


def test_reopening_continues_the_chain(jdir):
    filled(jdir, 3)
    with open_journal(jdir) as j:
        assert j.count == 3
        r = j.append("done", {})
        assert r.seq == 3 and r.prev == verify_journal(jdir).records[2].hash
    assert verify_journal(jdir).ok and verify_journal(jdir).count == 4


def test_an_empty_journal_verifies(jdir):
    with open_journal(jdir):
        pass
    result = verify_journal(jdir)
    assert result.ok and result.count == 0 and result.head == GENESIS


def test_appending_fsyncs_the_file_and_the_directory_in_the_right_order(jdir):
    calls = []

    class Spy(Ops):
        def append(self, fd, data): calls.append("append"); super().append(fd, data)
        def fsync(self, fd): calls.append("fsync"); super().fsync(fd)
        def fsync_dir(self, path): calls.append("fsync_dir"); super().fsync_dir(path)
        def write_atomic(self, path, data): calls.append("anchor"); super().write_atomic(path, data)

    with open_journal(jdir, ops=Spy()) as j:
        calls.clear()
        j.append("intent", {})
    assert calls[:2] == ["append", "fsync"], "the record must be written and fsynced before anything else"
    assert calls.index("anchor") > calls.index("fsync"), "the anchor is written after the record is durable"


# --- tamper detection: edit, delete, reorder, truncate ---------------------------------------------------------------------

def fails(jdir, needle=None):
    result = verify_journal(jdir)
    assert not result.ok, "tampering was not detected"
    if needle:
        assert needle in result.explain(), result.explain()
    return result


def test_clean_journal_verifies(jdir):
    filled(jdir)
    assert verify_journal(jdir).ok


@pytest.mark.parametrize("index", [0, 2, 4])
def test_editing_a_record_is_detected(jdir, index):
    jpath, _ = filled(jdir)
    lines = lines_of(jpath)
    lines[index] = lines[index].replace(b"file-", b"fi1e-")
    write_lines(jpath, lines)
    assert fails(jdir).problems[0].index == index


def test_editing_a_record_and_recomputing_only_its_own_hash_is_detected_by_the_next_record(jdir):
    jpath, _ = filled(jdir)
    lines = lines_of(jpath)
    rec = json.loads(lines[1])
    rec["data"]["name"] = "forged"
    body = {k: v for k, v in rec.items() if k != "hash"}
    rec["hash"] = record_hash(body)
    lines[1] = canonical(rec)
    write_lines(jpath, lines)
    result = fails(jdir)
    assert result.problems[0].index == 2 and "prev" in result.problems[0].reason


@pytest.mark.parametrize("index", [0, 2, 4])
def test_deleting_a_record_is_detected(jdir, index):
    jpath, _ = filled(jdir)
    lines = lines_of(jpath)
    del lines[index]
    write_lines(jpath, lines)
    fails(jdir)


def test_reordering_two_records_is_detected(jdir):
    jpath, _ = filled(jdir)
    lines = lines_of(jpath)
    lines[1], lines[2] = lines[2], lines[1]
    write_lines(jpath, lines)
    fails(jdir)


def test_duplicating_a_record_is_detected(jdir):
    jpath, _ = filled(jdir)
    lines = lines_of(jpath)
    lines.insert(3, lines[2])
    write_lines(jpath, lines)
    fails(jdir)


@pytest.mark.parametrize("keep", [0, 1, 3, 4])
def test_truncating_the_tail_is_detected_by_the_anchor(jdir, keep):
    jpath, _ = filled(jdir)
    write_lines(jpath, lines_of(jpath)[:keep])
    fails(jdir, "truncated")


def test_truncating_in_the_middle_of_a_line_is_detected(jdir):
    jpath, _ = filled(jdir)
    raw = open(jpath, "rb").read()
    with open(jpath, "wb") as f:
        f.write(raw[: len(raw) - 40])
    fails(jdir, "truncated")


def test_emptying_the_journal_file_is_detected(jdir):
    jpath, _ = filled(jdir)
    open(jpath, "wb").close()
    fails(jdir, "truncated")


def test_deleting_the_journal_but_keeping_the_anchor_is_detected(jdir):
    jpath, _ = filled(jdir)
    os.remove(jpath)
    fails(jdir, "missing")


def test_deleting_the_anchor_is_detected_when_more_than_one_record_exists(jdir):
    _, apath = filled(jdir)
    os.remove(apath)
    fails(jdir, "not covered by the anchor")


def test_editing_the_anchor_is_detected(jdir):
    _, apath = filled(jdir)
    for bad in (b"{}\n", b"garbage", canonical({"v": 1, "count": 5, "head": "f" * 64}) + b"\n",
                canonical({"v": 1, "count": 3, "head": json.loads(lines_of(os.path.join(jdir, JOURNAL_NAME))[4])["hash"]}) + b"\n"):
        with open(apath, "wb") as f:
            f.write(bad)
        fails(jdir)


@pytest.mark.parametrize("make_bad", [
    lambda line: line + b" ",                                           # trailing space
    lambda line: line.replace(b'"kind"', b' "kind"'),                   # whitespace inside
    lambda line: b"\xef\xbb\xbf" + line,                                # byte-order mark
    lambda line: line.replace(b"{", b"{\"seq\":0,", 1),                 # duplicate key
    lambda line: line[:-1] + b',"extra":1}',                            # unexpected field
    lambda line: b"",                                                   # blank line
    lambda line: b"not json",
    lambda line: line.replace(b'"ts_ns":1000', b'"ts_ns":1000.0'),      # float
    lambda line: line.replace(b'"seq":1', b'"seq":"1"'),                # wrong type
])
def test_any_non_canonical_form_is_detected(jdir, make_bad):
    jpath, _ = filled(jdir, 3)
    lines = lines_of(jpath)
    lines[1] = make_bad(lines[1])
    write_lines(jpath, lines)
    assert fails(jdir).problems[0].index in (1, None)


def test_a_non_utf8_byte_is_detected(jdir):
    jpath, _ = filled(jdir, 3)
    raw = bytearray(open(jpath, "rb").read())
    raw[20] = 0xFF
    open(jpath, "wb").write(bytes(raw))
    fails(jdir)


def test_the_first_bad_record_is_named(jdir):
    jpath, _ = filled(jdir, 6)
    lines = lines_of(jpath)
    lines[3] = lines[3].replace(b"file-", b"FILE-")
    lines[5] = lines[5].replace(b"file-", b"FILE-")
    write_lines(jpath, lines)
    result = verify_journal(jdir)
    assert not result.ok and result.problems[0].index == 3 and result.count == 3
    assert "record 3" in result.explain()


def test_opening_a_tampered_journal_is_refused_with_a_rule(jdir):
    jpath, _ = filled(jdir)
    write_lines(jpath, lines_of(jpath)[:3])
    with pytest.raises(Rejected) as excinfo:
        open_journal(jdir)
    assert excinfo.value.rule == "R13.journal_invalid"


def test_records_refuses_to_return_data_from_a_tampered_journal(jdir):
    jpath, _ = filled(jdir)
    with open_journal(jdir) as j:
        write_lines(jpath, lines_of(jpath)[:2])
        with pytest.raises(Rejected):
            j.records()


# --- the documented limits are real (so nobody claims more than is true) -----------------------------------------------------

def test_limit_rewriting_both_files_consistently_passes_verification(jdir):
    """Tamper-EVIDENT, not tamper-proof: whoever can write both files can rebuild the chain and the anchor."""
    jpath, apath = filled(jdir, 4)
    keep = 2
    records = verify_journal(jdir).records[:keep]
    write_lines(jpath, [r.line()[:-1] for r in records])
    with open(apath, "wb") as f:
        f.write(canonical({"v": 1, "count": keep, "head": records[-1].hash}) + b"\n")
    assert verify_journal(jdir).ok


def test_limit_one_forged_record_after_a_crash_before_the_anchor_passes_as_unanchored(jdir):
    jpath, _ = filled(jdir, 3)
    last = verify_journal(jdir).records[-1]
    body = {"v": 1, "seq": 3, "ts_ns": 1, "scope_mode": "fdwalk", "rename_mode": "atomic", "kind": "done", "data": {"forged": True}, "prev": last.hash}
    forged = canonical({**body, "hash": record_hash(body)}) + b"\n"
    with open(jpath, "ab") as f:
        f.write(forged)
    result = verify_journal(jdir)
    assert result.ok and result.unanchored == 1


def test_two_unanchored_records_fail(jdir):
    jpath, _ = filled(jdir, 3)
    records = list(verify_journal(jdir).records)
    for seq in (3, 4):
        body = {"v": 1, "seq": seq, "ts_ns": 1, "scope_mode": "fdwalk", "rename_mode": "atomic", "kind": "done", "data": {}, "prev": records[-1].hash}
        line = canonical({**body, "hash": record_hash(body)}) + b"\n"
        with open(jpath, "ab") as f:
            f.write(line)
        records = list(verify_journal(jdir).records) if seq == 3 else records
    fails(jdir, "not covered by the anchor")


# --- crashes: a torn last line and a lagging anchor ---------------------------------------------------------------------

def test_a_torn_last_line_is_reported_as_torn_not_as_tampering(jdir):
    jpath, _ = filled(jdir, 3)
    with open(jpath, "ab") as f:
        f.write(b'{"data":{"half":')  # a crash in the middle of the next append
    result = verify_journal(jdir)
    assert result.ok and result.torn_tail and result.count == 3


def test_appending_to_a_torn_journal_is_refused_until_repaired(jdir):
    jpath, _ = filled(jdir, 3)
    with open(jpath, "ab") as f:
        f.write(b'{"data":{"half":')
    with open_journal(jdir) as j:
        assert j.torn_tail
        with pytest.raises(Conflict):
            j.append("intent", {})
        assert j.repair_torn_tail() is True
        j.append("intent", {"after": "repair"})
    result = verify_journal(jdir)
    assert result.ok and result.count == 4 and not result.torn_tail


def test_a_crash_between_the_record_and_its_anchor_is_repaired(jdir):
    jpath, apath = filled(jdir, 3)
    with open_journal(jdir) as j:
        j.append("done", {})
    anchor_before = canonical({"v": 1, "count": 3, "head": verify_journal(jdir).records[2].hash}) + b"\n"
    with open(apath, "wb") as f:
        f.write(anchor_before)  # as if the process died after the record's fsync and before the new anchor
    result = verify_journal(jdir)
    assert result.ok and result.unanchored == 1
    with open_journal(jdir) as j:
        j.repair_torn_tail()
    final = verify_journal(jdir)
    assert final.ok and final.unanchored == 0 and final.count == 4


def test_a_failed_write_marks_the_journal_broken(jdir):
    class Failing(Ops):
        fail = False
        def append(self, fd, data):
            if self.fail:
                raise OSError(28, "No space left on device")
            super().append(fd, data)

    ops = Failing()
    with open_journal(jdir, ops=ops) as j:
        j.append("intent", {})
        ops.fail = True
        with pytest.raises(OSError):
            j.append("intent", {})
        ops.fail = False
        with pytest.raises(Conflict):
            j.append("intent", {})


# --- single writer, limits, input checks -----------------------------------------------------------------------------------

def test_a_second_writer_is_refused(jdir):
    with open_journal(jdir):
        with pytest.raises(Conflict):
            open_journal(jdir)
    open_journal(jdir).close()  # fine once the first one is closed


@pytest.mark.parametrize("data", [{"f": 1.5}, {"f": float("nan")}, {"b": b"x"}, {1: 2}, {"big": 2 ** 63}, {"s": {1, 2}},
                                  {"deep": [[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[[["x"]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]]}])
def test_values_the_encoding_cannot_hold_exactly_are_refused_before_writing(jdir, data):
    with open_journal(jdir) as j:
        with pytest.raises(Rejected) as excinfo:
            j.append("intent", data)
        assert excinfo.value.rule == "R13.bad_record"
        assert j.count == 0
    assert verify_journal(jdir).count == 0


@pytest.mark.parametrize("kind", ["", "Intent", "in tent", "intent!", "x" * 33, "ünï", None, 5])
def test_kind_is_checked(jdir, kind):
    with open_journal(jdir) as j:
        with pytest.raises(Rejected):
            j.append(kind, {})


def test_a_record_over_the_size_limit_is_refused_and_nothing_is_written(jdir):
    with open_journal(jdir) as j:
        with pytest.raises(Rejected) as excinfo:
            j.append("intent", {"blob": "x" * MAX_RECORD_BYTES})
        assert excinfo.value.rule == "R13.record_too_large"
        j.append("intent", {"blob": "x" * 60000})  # large but allowed
    assert verify_journal(jdir).count == 1


def test_modes_and_clock_are_validated(jdir):
    with pytest.raises(ValueError):
        open_journal(jdir, scope_mode="magic")
    with pytest.raises(ValueError):
        open_journal(jdir, rename_mode="maybe")
    with open_journal(jdir, clock=lambda: 1.5) as j:
        with pytest.raises(ValueError):
            j.append("intent", {})


def test_the_journal_does_not_follow_a_symlink_at_its_own_name(jdir, tmp_path):
    os.makedirs(jdir)
    target = tmp_path / "elsewhere.jsonl"
    target.write_bytes(b"")
    os.symlink(target, os.path.join(jdir, JOURNAL_NAME))
    with pytest.raises(OSError):
        open_journal(jdir)
    assert target.read_bytes() == b""


def test_verify_never_writes(jdir):
    filled(jdir)
    before = {n: open(os.path.join(jdir, n), "rb").read() for n in os.listdir(jdir)}
    verify_journal(jdir)
    assert {n: open(os.path.join(jdir, n), "rb").read() for n in os.listdir(jdir)} == before


def test_verify_bytes_is_a_pure_function():
    assert verify_journal_bytes(b"", None).ok
    assert not verify_journal_bytes(b"garbage\n", None).ok
