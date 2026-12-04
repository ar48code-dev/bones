"""ORBIT through its own service (A1-A6, P1/P2/P7 at the app level): for ANY sandbox seed, either goal, and an optional edit, the plan the app shows
can be run and undone, undo restores the folder to the exact original (names, bytes, modes, modification times, links) and is verified at E3,
a second undo changes nothing, and the signed receipt chain verifies against the published public key."""
import itertools
import os
import shutil
import stat
import tempfile
from hypothesis import HealthCheck, given, settings, strategies as st
from apps.orbit.service import OrbitConfig, OrbitService
from bones.receipts import load_chain, verify_chain
def digest(root):
    out = {}
    for base, dirs, files in os.walk(root):
        for name in sorted(dirs + files):
            p = os.path.join(base, name)
            st_ = os.lstat(p)
            body = os.readlink(p) if stat.S_ISLNK(st_.st_mode) else (open(p, "rb").read() if stat.S_ISREG(st_.st_mode) else None)
            out[os.path.relpath(p, root)] = (stat.S_IFMT(st_.st_mode), stat.S_IMODE(st_.st_mode), st_.st_mtime_ns, body)
    return out
@settings(max_examples=25, deadline=None, suppress_health_check=[HealthCheck.too_slow, HealthCheck.function_scoped_fixture])
@given(seed=st.integers(0, 2**31 - 1), goal=st.sampled_from(["organize my files by type", "sort my files by date"]), drop=st.integers(-1, 6))
def test_run_then_undo_through_the_app_restores_the_folder_exactly(seed, goal, drop):
    base = tempfile.mkdtemp(prefix="orp")
    counter = itertools.count(1)
    service = OrbitService(OrbitConfig(base_dir=base, ids=lambda: f"{next(counter):032x}", confirm_above=500))
    try:
        sid = service.create_sandbox(seed=seed)["sandbox_id"]
        tree = os.path.join(base, "sandboxes", sid, "tree")
        before = digest(tree)
        plan = service.propose(sid, goal)
        assert plan["ok"], plan
        if drop >= 0:                                               # remove one MOVE step (never a folder step the others need)
            moves = [s["index"] for s in plan["steps"] if s["op"] == "move"]
            plan = service.edit(sid, plan["plan_id"], remove=[moves[drop % len(moves)]])
            assert plan["ok"], plan
        assert digest(tree) == before                              # proposing and editing change nothing
        ran = service.run(sid, plan["plan_id"])
        assert ran["ok"] and ran["status"] == "applied" and digest(tree) != before
        undone = service.undo(sid)
        assert undone["fully_restored"] is True and undone["level"] == "E3" and undone["conflicts"] == []
        assert digest(tree) == before
        again = service.undo(sid)
        assert again["status"] == "noop" and digest(tree) == before
        chain = load_chain(os.path.join(base, "sandboxes", sid, "state", "receipts.jsonl"))
        assert len(chain) == 1 and verify_chain(chain, bytes.fromhex(service.public_key_hex())).ok
    finally:
        service.close()
        shutil.rmtree(base, ignore_errors=True)
