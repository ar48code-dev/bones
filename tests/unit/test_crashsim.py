"""The disk model itself (bones/crashsim.py): the tests for the thing the exhaustive crash tests stand on.
AGAINST OUR DISK MODEL, NOT REAL HARDWARE: these tests check that the model does what it says, not that it matches a real disk."""
import os
import sys

import pytest

from bones.crashsim import CrashSimOps, SimulatedCrash, applicable_variants, damage, unsynced

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")


def write_file(ops, directory, name, data, *, fsync):
    dir_fd = ops.open_dir(str(directory))
    try:
        fd = ops.create_at(dir_fd, name)
        try:
            ops.append(fd, data)
            if fsync:
                ops.fsync(fd)
        finally:
            os.close(fd)
    finally:
        os.close(dir_fd)


def test_every_mutating_primitive_is_counted_and_the_crash_index_is_exact(tmp_path):
    ops = CrashSimOps(crash_at=2)
    ops.arm()
    dir_fd = ops.open_dir(str(tmp_path))                  # read-only: not counted
    ops.lstat_at(dir_fd, ".")                             # read-only: not counted
    fd = ops.create_at(dir_fd, "f")                       # operation 0
    ops.append(fd, b"abc")                                # operation 1
    with pytest.raises(SimulatedCrash):
        ops.fsync(fd)                                     # operation 2 crashes BEFORE it runs
    assert ops.trace == ["create_at", "append", "fsync"] and ops.crashed
    assert ops.synced[str(tmp_path / "f")] == 0           # the fsync did not happen
    os.close(fd)
    os.close(dir_fd)


def test_a_torn_append_writes_only_a_prefix(tmp_path):
    ops = CrashSimOps(crash_at=1, torn_bytes=2)
    ops.arm()
    dir_fd = ops.open_dir(str(tmp_path))
    fd = ops.create_at(dir_fd, "f")
    with pytest.raises(SimulatedCrash):
        ops.append(fd, b"abcdef")
    assert (tmp_path / "f").read_bytes() == b"ab"
    assert ops.trace[-1] == "append(torn)"
    os.close(fd)
    os.close(dir_fd)


def test_a_torn_append_never_writes_the_whole_record(tmp_path):
    ops = CrashSimOps(crash_at=1, torn_bytes=10 ** 9)
    ops.arm()
    dir_fd = ops.open_dir(str(tmp_path))
    fd = ops.create_at(dir_fd, "f")
    with pytest.raises(SimulatedCrash):
        ops.append(fd, b"abcdef")
    assert (tmp_path / "f").read_bytes() == b"abcde"
    os.close(fd)
    os.close(dir_fd)


def test_unsynced_bytes_are_reported_and_damaged_by_variant(tmp_path):
    ops = CrashSimOps()
    ops.arm()
    write_file(ops, tmp_path, "synced", b"0123456789", fsync=True)
    write_file(ops, tmp_path, "unsynced", b"0123456789", fsync=False)
    assert set(unsynced(ops)) == {str(tmp_path / "unsynced")}
    assert applicable_variants(ops) == (("keep",), ("keep", "truncate", "absent"))
    damage(ops, "keep", "keep")
    assert (tmp_path / "unsynced").stat().st_size == 10
    damage(ops, "keep", "truncate")
    assert (tmp_path / "unsynced").stat().st_size == 5          # half of the unsynced bytes survive
    damage(ops, "keep", "absent")
    assert not (tmp_path / "unsynced").exists() and (tmp_path / "synced").read_bytes() == b"0123456789"


def test_journal_variants_keep_drop_and_cut(tmp_path):
    for variant, expected in (("keep", 30), ("drop", 10), ("cut", 20)):
        folder = tmp_path / variant
        folder.mkdir()
        ops = CrashSimOps()
        ops.arm()
        fd = ops.open_append_locked(str(folder / "journal.jsonl"))
        ops.append(fd, b"x" * 10)
        ops.fsync(fd)                                      # 10 bytes durable
        ops.append(fd, b"y" * 20)                          # 20 more, not synced
        os.close(fd)
        assert applicable_variants(ops)[0] == ("keep", "drop", "cut")
        damage(ops, variant, "keep")
        assert (folder / "journal.jsonl").stat().st_size == expected, variant


def test_nothing_unsynced_means_one_variant_only(tmp_path):
    ops = CrashSimOps()
    ops.arm()
    write_file(ops, tmp_path, "f", b"data", fsync=True)
    assert applicable_variants(ops) == (("keep",), ("keep",))
    assert damage(ops, "keep", "keep") == []


def test_a_file_written_then_renamed_without_fsync_is_still_unsynced(tmp_path):
    """Found while planning the mutation check: tracking by path lost files that were renamed after their last write."""
    ops = CrashSimOps()
    ops.arm()
    fd = ops.open_trunc(str(tmp_path / "snap.tmp"))
    ops.append(fd, b"0123456789")                          # never fsynced
    os.close(fd)
    ops.rename_path(str(tmp_path / "snap.tmp"), str(tmp_path / "snap.json"))
    assert set(unsynced(ops)) == {str(tmp_path / "snap.json")}
    damage(ops, "keep", "absent")
    assert not (tmp_path / "snap.json").exists()


def test_files_inside_a_renamed_folder_are_still_tracked(tmp_path):
    ops = CrashSimOps()
    ops.arm()
    (tmp_path / "item.partial").mkdir()
    dir_fd = ops.open_dir(str(tmp_path / "item.partial"))
    fd = ops.create_at(dir_fd, "data")
    ops.append(fd, b"0123456789")                          # never fsynced
    os.close(fd)
    os.close(dir_fd)
    root_fd = ops.open_dir(str(tmp_path))
    ops.rename_noreplace(root_fd, "item.partial", root_fd, "item")
    os.close(root_fd)
    assert set(unsynced(ops)) == {str(tmp_path / "item" / "data")}
    damage(ops, "keep", "truncate")
    assert (tmp_path / "item" / "data").stat().st_size == 5


def test_a_file_that_was_fsynced_before_the_rename_is_safe(tmp_path):
    ops = CrashSimOps()
    ops.arm()
    fd = ops.open_trunc(str(tmp_path / "a.tmp"))
    ops.append(fd, b"0123456789")
    ops.fsync(fd)
    os.close(fd)
    ops.rename_path(str(tmp_path / "a.tmp"), str(tmp_path / "a"))
    assert unsynced(ops) == {} and damage(ops, "keep", "absent") == []


def test_nothing_is_counted_or_tracked_while_disarmed(tmp_path):
    ops = CrashSimOps(crash_at=0)
    write_file(ops, tmp_path, "f", b"abc", fsync=False)
    assert ops.count == 0 and ops.trace == [] and ops.written == set()
