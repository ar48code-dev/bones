"""T5: the vault (R12): content-kept trash by id, capacity check, retention, orphans. Everything goes through ioops.Ops."""
import os
import stat
import sys

import pytest

from bones.errors import Conflict, Rejected
from bones.fsstate import take
from bones.ioops import Ops
from bones.scope import Scope
from bones.vault import Vault

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")
ID = "0123456789abcdef0123456789abcdef"
ID2 = "fedcba9876543210fedcba9876543210"


@pytest.fixture
def world(tmp_path):
    root = tmp_path / "scope"
    root.mkdir()
    (root / "docs").mkdir()
    (root / "docs" / "a.txt").write_text("alpha")
    (root / "docs" / "sub").mkdir()
    (root / "docs" / "sub" / "b.bin").write_bytes(b"\x00\x01\x02" * 100)
    os.symlink("a.txt", root / "docs" / "link")
    (root / "single.txt").write_text("single")
    os.chmod(root / "docs" / "a.txt", 0o640)
    os.utime(root / "docs" / "a.txt", ns=(1, 1_600_000_000_123_456_789))
    os.utime(root / "docs" / "sub", ns=(1, 1_500_000_000_000_000_001))
    os.utime(root / "docs", ns=(1, 1_400_000_000_000_000_002))
    scope = Scope(root)
    vault = Vault(str(tmp_path / "state" / "vault"), ops=Ops())
    yield root, scope, vault
    scope.close()


def parent_fd(scope):
    return scope.root_fd


def test_stash_keeps_content_modes_mtimes_and_links_in_the_manifest(world):
    root, scope, vault = world
    item = vault.stash(ID, scope.root_fd, "docs")
    assert item.id == ID and item.total_bytes == 5 + 300 and vault.has(ID)
    manifest = vault.manifest(ID)
    by_path = {tuple(e["p"]): e for e in manifest["entries"]}
    assert by_path[("a.txt",)]["mode"] == 0o640 and by_path[("a.txt",)]["mtime_ns"] == 1_600_000_000_123_456_789
    assert by_path[("sub",)]["kind"] == "dir" and by_path[("sub",)]["mtime_ns"] == 1_500_000_000_000_000_001
    assert by_path[("link",)] == {**by_path[("link",)], "kind": "symlink", "target": "a.txt"}
    assert by_path[()]["kind"] == "dir" and by_path[()]["mtime_ns"] == 1_400_000_000_000_000_002


def test_stash_does_not_change_the_scope(world):
    root, scope, vault = world
    before = take(scope)
    vault.stash(ID, scope.root_fd, "docs")
    assert before.equivalent(take(scope), "E3")


def test_the_vault_copy_is_owner_only(world):
    root, scope, vault = world
    vault.stash(ID, scope.root_fd, "docs")
    for dirpath, dirnames, filenames in os.walk(vault.directory, followlinks=False):
        for name in dirnames:
            assert stat.S_IMODE(os.lstat(os.path.join(dirpath, name)).st_mode) & 0o077 == 0
        for name in filenames:
            p = os.path.join(dirpath, name)
            if not os.path.islink(p):
                assert stat.S_IMODE(os.lstat(p).st_mode) & 0o077 == 0


def test_a_single_file_can_be_stashed(world):
    root, scope, vault = world
    item = vault.stash(ID, scope.root_fd, "single.txt")
    assert item.total_bytes == 6 and vault.manifest(ID)["entries"][0]["kind"] == "file"


def test_verify_detects_a_damaged_copy(world):
    root, scope, vault = world
    vault.stash(ID, scope.root_fd, "docs")
    assert vault.verify(ID) == []
    victim = os.path.join(vault.directory, ID, "data", "a.txt")
    with open(victim, "wb") as f:
        f.write(b"tampered")
    assert any("a.txt" in p for p in vault.verify(ID))
    os.remove(victim)
    assert any("a.txt" in p for p in vault.verify(ID))


def test_restore_puts_back_the_same_tree_at_e3(world):
    root, scope, vault = world
    before = take(scope)
    vault.stash(ID, scope.root_fd, "docs")
    ops = Ops()
    ops.remove_tree_at(scope.root_fd, "docs")
    assert not (root / "docs").exists()
    vault.restore(ID, scope.root_fd, "docs")
    after = take(scope)
    differences = [d for d in before.diff(after, "E3", limit=50) if not d.startswith(".:")]  # the root's own mtime is the engine's job
    assert differences == [], differences


def test_restore_refuses_an_occupied_name_and_leaves_no_litter(world):
    root, scope, vault = world
    vault.stash(ID, scope.root_fd, "docs")
    before = sorted(os.listdir(root))
    with pytest.raises(Conflict):
        vault.restore(ID, scope.root_fd, "docs")  # "docs" still exists
    assert sorted(os.listdir(root)) == before and (root / "docs" / "a.txt").read_text() == "alpha"


def test_restore_refuses_a_damaged_copy_before_touching_the_scope(world):
    root, scope, vault = world
    vault.stash(ID, scope.root_fd, "single.txt")
    Ops().remove_tree_at(scope.root_fd, "single.txt")
    with open(os.path.join(vault.directory, ID, "data"), "wb") as f:
        f.write(b"tampered")
    with pytest.raises(Conflict):
        vault.restore(ID, scope.root_fd, "single.txt")
    assert not (root / "single.txt").exists() and sorted(os.listdir(root)) == ["docs"]


def test_ids_are_validated_so_a_path_cannot_be_smuggled_in(world):
    root, scope, vault = world
    for bad in ("../x", "a/b", "", "UPPER" * 4, "x" * 100, ".", ".."):
        with pytest.raises(Rejected):
            vault.stash(bad, scope.root_fd, "single.txt")
    with pytest.raises(Rejected):
        vault.has("../etc")


def test_an_existing_id_is_not_overwritten(world):
    root, scope, vault = world
    vault.stash(ID, scope.root_fd, "single.txt")
    with pytest.raises(Conflict):
        vault.stash(ID, scope.root_fd, "docs")
    assert vault.manifest(ID)["entries"][0]["kind"] == "file"


# --- capacity (R12) ---------------------------------------------------------------------------------------------------

def test_capacity_is_checked_before_anything_is_written(world, tmp_path):
    root, scope, _ = world
    small = Vault(str(tmp_path / "small"), ops=Ops(), max_bytes=100)
    small.check_capacity(100)
    with pytest.raises(Rejected) as excinfo:
        small.check_capacity(101)
    assert excinfo.value.rule == "R12.vault_capacity"


def test_capacity_counts_what_is_already_stored(world, tmp_path):
    root, scope, _ = world
    vault = Vault(str(tmp_path / "v"), ops=Ops(), max_bytes=400)
    vault.stash(ID, scope.root_fd, "docs")          # 305 bytes
    assert vault.used_bytes() == 305
    vault.check_capacity(95)
    with pytest.raises(Rejected):
        vault.check_capacity(96)
    vault.discard(ID)
    assert vault.used_bytes() == 0
    vault.check_capacity(400)


def test_capacity_also_looks_at_the_real_free_space(world, tmp_path, monkeypatch):
    root, scope, _ = world
    vault = Vault(str(tmp_path / "v"), ops=Ops())
    monkeypatch.setattr(vault, "free_space", lambda: 50)
    vault.check_capacity(50)
    with pytest.raises(Rejected) as excinfo:
        vault.check_capacity(51)
    assert excinfo.value.rule == "R12.vault_capacity"


def test_a_stash_that_would_overflow_is_refused_without_leaving_a_copy(world, tmp_path):
    root, scope, _ = world
    vault = Vault(str(tmp_path / "v"), ops=Ops(), max_bytes=10)
    with pytest.raises(Rejected):
        vault.stash(ID, scope.root_fd, "docs")
    assert vault.items() == [] and vault.orphans() == []


# --- orphans and retention ---------------------------------------------------------------------------------------------

def test_a_half_written_copy_is_an_orphan_and_is_removed(world):
    root, scope, vault = world
    partial = os.path.join(vault.directory, ID2 + ".partial")
    os.makedirs(os.path.join(partial, "data"))
    with open(os.path.join(partial, "data", "half"), "wb") as f:
        f.write(b"half a file")
    vault.stash(ID, scope.root_fd, "single.txt")
    assert vault.orphans() == [ID2] and vault.items() == [ID]
    assert vault.remove_orphans() == [ID2]
    assert vault.orphans() == [] and vault.items() == [ID] and not os.path.exists(partial)


def test_a_failure_while_copying_leaves_only_an_orphan_never_a_committed_item(world):
    root, scope, _ = world

    class Failing(Ops):
        calls = 0
        def copy_file_at(self, *a, **kw):
            Failing.calls += 1
            if Failing.calls == 2:
                raise OSError(28, "No space left on device")
            return super().copy_file_at(*a, **kw)

    vault = Vault(os.path.join(os.path.dirname(root), "state2", "vault"), ops=Failing())
    with pytest.raises(OSError):
        vault.stash(ID, scope.root_fd, "docs")
    assert vault.items() == [] and vault.has(ID) is False
    assert vault.remove_orphans() == [ID]


def test_retention_removes_old_leftovers_but_never_a_protected_item(world, tmp_path):
    root, scope, _ = world
    now = [1_000]
    vault = Vault(str(tmp_path / "r"), ops=Ops(), retention_ns=500, clock=lambda: now[0])
    vault.stash(ID, scope.root_fd, "single.txt")
    now[0] = 1_400
    vault.stash(ID2, scope.root_fd, "docs")
    now[0] = 1_600      # ID is 600 old, ID2 is 200 old
    assert vault.purge_expired(protected=set()) == [ID]
    assert vault.items() == [ID2]
    now[0] = 9_999
    assert vault.purge_expired(protected={ID2}) == []     # a plan can still be undone: its copy is never purged
    assert vault.purge_expired(protected=set()) == [ID2]


def test_without_a_retention_setting_nothing_expires(world, tmp_path):
    root, scope, _ = world
    vault = Vault(str(tmp_path / "r"), ops=Ops(), clock=lambda: 10 ** 18)
    vault.stash(ID, scope.root_fd, "single.txt")
    assert vault.purge_expired(protected=set()) == []


def test_every_write_goes_through_ops(world, tmp_path):
    root, scope, _ = world
    seen = []

    class Spy(Ops):
        def mkdir_at(self, *a, **kw): seen.append("mkdir_at"); return super().mkdir_at(*a, **kw)
        def copy_file_at(self, *a, **kw): seen.append("copy_file_at"); return super().copy_file_at(*a, **kw)
        def write_atomic(self, *a, **kw): seen.append("write_atomic"); return super().write_atomic(*a, **kw)
        def rename_noreplace(self, *a, **kw): seen.append("rename_noreplace"); return super().rename_noreplace(*a, **kw)

    vault = Vault(str(tmp_path / "spy"), ops=Spy())
    vault.stash(ID, scope.root_fd, "docs")
    assert {"mkdir_at", "copy_file_at", "write_atomic", "rename_noreplace"} <= set(seen)
