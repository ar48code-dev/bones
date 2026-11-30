"""T2: the startup probe and syscall wrappers (R22). Linux only; kernel-dependent tests skip with a stated reason."""
import errno
import os
import sys

import pytest

from bones import platform as bp
from bones.errors import UnsupportedPlatform

pytestmark = pytest.mark.skipif(not sys.platform.startswith("linux"), reason="Linux-only")
needs_openat2 = pytest.mark.skipif(not bp.kernel_mode_available(), reason="openat2 with RESOLVE_BENEATH is not available on this kernel or sandbox")
needs_renameat2 = pytest.mark.skipif(not bp.probe().renameat2, reason="renameat2(RENAME_NOREPLACE) is not available here")


def test_supported_here():
    bp.require_supported()  # must not raise on the machine running the tests
    assert bp.machine() in bp.SUPPORTED_ARCHES


@pytest.mark.parametrize("platform_name", ["darwin", "win32", "freebsd13"])
def test_refuses_non_linux(monkeypatch, platform_name):
    monkeypatch.setattr(bp.sys, "platform", platform_name)
    with pytest.raises(UnsupportedPlatform, match="Linux-only"):
        bp.require_supported()


@pytest.mark.parametrize("arch", ["armv7l", "i686", "ppc64le", "riscv64", "s390x"])
def test_refuses_other_architectures(monkeypatch, arch):
    monkeypatch.setattr(bp, "machine", lambda: arch)
    with pytest.raises(UnsupportedPlatform, match="architecture"):
        bp.require_supported()


def test_kernel_mode_available_never_raises_on_unsupported_systems(monkeypatch):
    bp.probe.cache_clear()
    monkeypatch.setattr(bp.sys, "platform", "darwin")
    try:
        assert bp.kernel_mode_available() is False
    finally:
        monkeypatch.undo()
        bp.probe.cache_clear()


def test_syscall_table_has_both_architectures_and_both_calls():
    assert set(bp.SYSCALLS) == set(bp.SUPPORTED_ARCHES)
    assert all(set(table) == {"openat2", "renameat2"} for table in bp.SYSCALLS.values())
    assert bp.SYSCALLS["x86_64"] == {"openat2": 437, "renameat2": 316}


def test_probe_reports_modes_consistently():
    caps = bp.probe()
    assert caps.scope_mode == ("kernel" if caps.openat2 else "fdwalk")
    assert caps.rename_mode == ("atomic" if caps.renameat2 else "locked")
    assert "Linux-only" in caps.describe() and caps.scope_mode in caps.describe()
    assert bp.kernel_mode_available() == caps.openat2
    assert bp.probe() is caps  # probed once per process


@needs_openat2
def test_openat2_beneath_refuses_dotdot_and_upward_symlinks(tmp_path):
    (tmp_path / "sub").mkdir()
    os.symlink("..", tmp_path / "sub" / "up")
    os.symlink(str(tmp_path), tmp_path / "sub" / "abs")
    inner = os.open(tmp_path / "sub", os.O_RDONLY | os.O_DIRECTORY)
    try:
        for escape in ("..", "up/", "abs/", "../sub"):
            with pytest.raises(OSError) as excinfo:
                bp.openat2(inner, escape, bp.OPEN_PATH_FLAGS, bp.RESOLVE_BENEATH | bp.RESOLVE_NO_MAGICLINKS)
            assert excinfo.value.errno == errno.EXDEV, escape
    finally:
        os.close(inner)


@needs_openat2
def test_openat2_rejects_embedded_nul(tmp_path):
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(ValueError):
            bp.openat2(fd, "a\x00b", bp.OPEN_PATH_FLAGS, bp.RESOLVE_BENEATH)
    finally:
        os.close(fd)


@needs_renameat2
def test_renameat2_noreplace_refuses_to_overwrite_and_renames_when_free(tmp_path):
    (tmp_path / "a").write_text("A")
    (tmp_path / "b").write_text("B")
    fd = os.open(tmp_path, os.O_RDONLY | os.O_DIRECTORY)
    try:
        with pytest.raises(OSError) as excinfo:
            bp.renameat2(fd, "a", fd, "b", bp.RENAME_NOREPLACE)
        assert excinfo.value.errno == errno.EEXIST
        assert (tmp_path / "a").read_text() == "A" and (tmp_path / "b").read_text() == "B"
        bp.renameat2(fd, "a", fd, "c", bp.RENAME_NOREPLACE)
        assert not (tmp_path / "a").exists() and (tmp_path / "c").read_text() == "A"
    finally:
        os.close(fd)


def test_probe_leaves_no_files_behind(tmp_path):
    before = sorted(os.listdir(tmp_path))
    assert isinstance(bp.probe_renameat2(str(tmp_path)), bool)
    assert sorted(os.listdir(tmp_path)) == before
