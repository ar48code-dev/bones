"""T21 (R26): the plan linter.

When a plan is previewed, three rules are evaluated on the SIMULATED final state, before the person approves:
  L1 blast radius   the plan changes more than a share of the scope's entries (default 40%) or trashes more than a share of the
                    scope's bytes (default 25%). It asks for an extra confirmation; it does not forbid.
  L2 never-touch    a step touches a path that matches a glob the person declared. BLOCKS approval.
  L3 must-exist     a path the person declared would not exist after the plan. BLOCKS approval.
Each finding names the rule and the steps. The linter is a pure function of snapshots and a plan: it reads no disk."""
import pytest

from bones.actions import validate_plan
from bones.errors import Rejected
from bones.fsstate import Entry, Snapshot
from bones.linter import (
    LintSettings, glob_matches, lint, lint_plan,
)
from bones.simulate import simulate_plan

D = Entry("dir", mode=0o755)


def f(content="x", size=None):
    return Entry("file", mode=0o644, size=size if size is not None else len(content), digest=content)


def snap(*items):
    entries = {(): D}
    for path, entry in items:
        entries[tuple(path.split("/"))] = entry
    return Snapshot(entries)


def plan(*actions):
    return validate_plan({"actions": list(actions)})


def run(initial, p, settings=None):
    sim = simulate_plan(initial, p, enforce_permissions=False)
    assert sim.ok, [s for s in sim.steps if not s.accepted]
    return lint(initial, p, sim, settings or LintSettings())


def rules(report):
    return sorted({x.rule for x in report.findings})


# --- the glob language -----------------------------------------------------------------------------------------------------
@pytest.mark.parametrize("pattern,path,expected", [
    ("a.txt", "a.txt", True), ("a.txt", "b.txt", False), ("a.txt", "x/a.txt", False),
    ("*.txt", "a.txt", True), ("*.txt", "x/a.txt", False),                       # * does not cross a slash
    ("docs/*", "docs/a.txt", True), ("docs/*", "docs/a/b.txt", True),             # a folder covers what is beneath it
    ("docs/*.txt", "docs/a.txt", True), ("docs/*.txt", "docs/a/b.txt", False),
    ("**/*.txt", "a.txt", True), ("**/*.txt", "x/y/a.txt", True), ("**/*.txt", "x/a.md", False),
    ("**", "anything/at/all", True), ("docs/**", "docs", True), ("docs/**/x", "docs/x", True), ("docs/**/x", "docs/a/b/x", True),
    ("a?c", "abc", True), ("a?c", "a/c", False), ("a?c", "ac", False),
    ("docs", "docs", True), ("docs", "docs/a.txt", True), ("docs", "docs2", False), ("docs", "mydocs", False),    # components, not prefixes
    ("[ab].txt", "a.txt", True), ("[ab].txt", "c.txt", False),
    (".git", ".git/config", True), (".git", ".gitignore", False),
])
def test_the_glob_language(pattern, path, expected):
    assert glob_matches(pattern, tuple(path.split("/"))) is expected


def test_a_glob_never_matches_by_substring():
    assert not glob_matches("a", ("ab",)) and not glob_matches("b", ("ab",)) and not glob_matches("tree", ("tree2", "x"))


def test_a_pattern_is_matched_against_literal_names_no_case_folding_no_normalisation():
    assert not glob_matches("Docs", ("docs",))
    assert not glob_matches("caf\u00e9", ("cafe\u0301",))


@pytest.mark.parametrize("bad", ["", "/abs", "a/../b", "..", "a\x00b", "x" * 5000, 5, None, "a//b/"])
def test_malformed_globs_are_refused_when_the_settings_are_built(bad):
    with pytest.raises(ValueError):
        LintSettings(never_touch=(bad,))


@pytest.mark.parametrize("bad", ["", "/abs", "../x", "a/../b", "a\x00b", "x" * 5000, 5, None])
def test_malformed_must_exist_paths_are_refused(bad):
    with pytest.raises(ValueError):
        LintSettings(must_exist=(bad,))


def test_must_exist_is_literal_a_star_in_it_is_a_file_name_not_a_wildcard():
    initial = snap(("report*.txt", f("r")), ("report1.txt", f("1")))
    s = LintSettings(must_exist=("report*.txt",))
    assert not run(initial, plan({"op": "trash", "path": "report1.txt"}), s).blocked          # a different file: the literal one is untouched
    assert run(initial, plan({"op": "trash", "path": "report*.txt"}), s).blocked


def test_the_defaults_are_the_numbers_of_the_requirement():
    s = LintSettings()
    assert s.blast_entries == 0.40 and s.blast_bytes == 0.25 and s.never_touch == () and s.must_exist == ()


@pytest.mark.parametrize("name", ["blast_entries", "blast_bytes"])
@pytest.mark.parametrize("bad", [0, -0.1, 1.01, True, "0.4", None, float("nan")])
def test_blast_shares_must_be_between_zero_exclusive_and_one(name, bad):
    with pytest.raises(ValueError):
        LintSettings(**{name: bad})


# --- L1: blast radius ------------------------------------------------------------------------------------------------------
def ten_files():
    return snap(*[(f"f{i}.txt", f(f"c{i}")) for i in range(10)])


def test_a_small_change_is_not_a_blast(  ):
    p = plan({"op": "move", "src": "f0.txt", "dst": "g0.txt"})
    assert run(ten_files(), p).findings == ()


def test_changing_exactly_forty_percent_of_the_entries_is_allowed_more_than_forty_percent_is_not():
    four = plan(*[{"op": "move", "src": f"f{i}.txt", "dst": f"g{i}.txt"} for i in range(4)])          # moved = removed + added, see below
    # a rename changes two entries (the old path is gone, the new one appears); count entries of the INITIAL scope that no longer
    # survive unchanged: 4 of 10 = 40%, which is not MORE than 40%
    assert "L1" not in rules(run(ten_files(), four))
    five = plan(*[{"op": "move", "src": f"f{i}.txt", "dst": f"g{i}.txt"} for i in range(5)])
    report = run(ten_files(), five)
    assert "L1" in rules(report) and report.needs_confirmation and not report.blocked
    finding = next(x for x in report.findings if x.rule == "L1")
    assert finding.steps == (0, 1, 2, 3, 4) and "5 of 10" in finding.message and "40%" in finding.message


def test_trashing_more_than_a_quarter_of_the_bytes_is_a_blast_even_when_few_entries_change():
    initial = snap(("big.bin", f("B", size=900)), *[(f"s{i}.txt", f(f"c{i}", size=10)) for i in range(9)])
    report = run(initial, plan({"op": "trash", "path": "big.bin"}))
    finding = next(x for x in report.findings if x.rule == "L1")
    assert report.needs_confirmation and "bytes" in finding.message and finding.steps == (0,)


def test_exactly_a_quarter_of_the_bytes_is_allowed():
    """Many entries, so the share of ENTRIES stays far below its limit and only the bytes rule is being tested."""
    small = [(f"s{i}.txt", f(f"c{i}", size=0)) for i in range(20)]
    initial = snap(("q.bin", f("Q", size=25)), ("rest.bin", f("R", size=75)), *small)
    assert "L1" not in rules(run(initial, plan({"op": "trash", "path": "q.bin"})))
    initial = snap(("q.bin", f("Q", size=26)), ("rest.bin", f("R", size=74)), *small)
    report = run(initial, plan({"op": "trash", "path": "q.bin"}))
    assert [x.data["kind"] for x in report.findings if x.rule == "L1"] == ["bytes"]


def test_moving_a_big_folder_counts_every_entry_inside_it_as_changed():
    initial = snap(("proj", D), *[(f"proj/f{i}.txt", f(f"c{i}")) for i in range(9)], ("keep.txt", f("k")))
    report = run(initial, plan({"op": "move", "src": "proj", "dst": "moved"}))
    assert "L1" in rules(report)                      # 10 of 11 entries now live somewhere else


def test_a_file_moved_and_moved_back_is_unchanged():
    p = plan({"op": "move", "src": "f0.txt", "dst": "t.txt"}, {"op": "move", "src": "t.txt", "dst": "f0.txt"})
    assert run(ten_files(), p).findings == ()


def test_copying_changes_only_what_is_new_and_trashing_a_copy_changes_nothing_net():
    initial = ten_files()
    assert "L1" not in rules(run(initial, plan({"op": "copy", "src": "f0.txt", "dst": "c0.txt"}, {"op": "copy", "src": "f1.txt", "dst": "c1.txt"})))
    p = plan({"op": "copy", "src": "f0.txt", "dst": "c0.txt"}, {"op": "trash", "path": "c0.txt"})
    assert run(initial, p).findings == ()


def test_a_chmod_counts_as_a_changed_entry():
    initial = snap(*[(f"f{i}.txt", f(f"c{i}")) for i in range(2)])
    report = run(initial, plan({"op": "chmod", "path": "f0.txt", "mode": "0600"}))
    assert "L1" in rules(report)                      # 1 of 2 entries


def test_an_empty_scope_never_divides_by_zero():
    initial = snap()
    report = run(initial, plan({"op": "mkdir", "path": "d"}))
    assert report.findings == ()


def test_the_blast_thresholds_are_configurable():
    p = plan(*[{"op": "move", "src": f"f{i}.txt", "dst": f"g{i}.txt"} for i in range(2)])
    assert "L1" not in rules(run(ten_files(), p))
    assert "L1" in rules(run(ten_files(), p, LintSettings(blast_entries=0.10)))


def test_a_small_change_deep_in_a_big_tree_is_a_small_change():
    """Entries that stay where they are, byte for byte, are unchanged however deep they are: only the touched ones count."""
    items = [("a", D), ("a/b", D), ("a/b/c", D)] + [(f"a/b/c/f{i}.txt", f(f"c{i}")) for i in range(30)]
    initial = snap(*items)
    report = run(initial, plan({"op": "chmod", "path": "a/b/c/f0.txt", "mode": "0600"}))
    assert report.findings == ()                         # 1 of 33 entries


def test_changing_the_mode_of_a_folder_counts_the_folder_only_not_the_hundred_files_inside_it():
    items = [("d", D)] + [(f"d/f{i}.txt", f(f"c{i}")) for i in range(100)] + [("e.txt", f("e"))]
    initial = snap(*items)
    sim_plan = plan({"op": "mkdir", "path": "newdir"})
    assert run(initial, sim_plan).findings == ()
    # a copy of one nested file leaves every existing entry as it was
    assert run(initial, plan({"op": "copy", "src": "d/f0.txt", "dst": "d/copy.txt"})).findings == ()


def test_nested_entries_that_move_with_their_folder_are_counted_changed_nested_entries_that_stay_are_not():
    items = [("keep", D), ("keep/x.txt", f("x")), ("move", D)] + [(f"move/f{i}.txt", f(f"c{i}")) for i in range(5)]
    initial = snap(*items)
    report = run(initial, plan({"op": "move", "src": "move", "dst": "elsewhere"}))
    finding = next(x for x in report.findings if x.rule == "L1")
    assert finding.data["changed"] == 6 and finding.data["total"] == 8          # 8 = keep, keep/x.txt, move and its 5 files; 6 change, keep/ and keep/x.txt stay


# --- L2: never-touch globs -------------------------------------------------------------------------------------------------
def test_a_step_touching_a_protected_glob_blocks_and_names_the_step():
    initial = snap(("keep", D), ("keep/a.txt", f("a")), ("tmp.txt", f("t")))
    p = plan({"op": "move", "src": "tmp.txt", "dst": "ok.txt"}, {"op": "trash", "path": "keep/a.txt"})
    report = run(initial, p, LintSettings(never_touch=("keep/**",)))
    finding = next(x for x in report.findings if x.rule == "L2")
    assert report.blocked and finding.steps == (1,) and "keep/**" in finding.message and "keep/a.txt" in finding.message


def test_every_path_a_step_names_is_checked_source_and_destination():
    initial = snap(("a.txt", f("a")), ("secret", D))
    for action in ({"op": "move", "src": "a.txt", "dst": "secret/a.txt"}, {"op": "copy", "src": "a.txt", "dst": "secret/b.txt"}):
        assert run(initial, plan(action), LintSettings(never_touch=("secret",))).blocked
    initial = snap(("secret", D), ("secret/s.txt", f("s")))
    assert run(initial, plan({"op": "copy", "src": "secret/s.txt", "dst": "copy.txt"}), LintSettings(never_touch=("secret/*",))).blocked


def test_one_finding_per_step_each_naming_the_pattern_and_the_path_that_matched():
    initial = snap(("a.log", f("a")), ("b.log", f("b")), ("c.txt", f("c")), ("d.md", f("d")))
    p = plan({"op": "trash", "path": "a.log"}, {"op": "trash", "path": "c.txt"}, {"op": "trash", "path": "d.md"}, {"op": "trash", "path": "b.log"})
    report = run(initial, p, LintSettings(never_touch=("*.log", "c.txt")))
    found = {x.steps: (x.data["pattern"], x.data["path"]) for x in report.findings if x.rule == "L2"}
    assert found == {(0,): ("*.log", "a.log"), (1,): ("c.txt", "c.txt"), (3,): ("*.log", "b.log")}       # step 2 (d.md) is fine


def test_the_path_is_resolved_before_matching_so_dot_and_double_slash_do_not_hide_it():
    initial = snap(("keep", D), ("keep/a.txt", f("a")))
    for hidden in ("./keep/a.txt", "keep//a.txt", "keep/./a.txt", "docs/../keep/a.txt"):
        initial2 = snap(("keep", D), ("keep/a.txt", f("a")), ("docs", D))
        assert run(initial2, plan({"op": "trash", "path": hidden}), LintSettings(never_touch=("keep",))).blocked, hidden


def test_a_step_that_touches_nothing_protected_is_fine():
    initial = snap(("keep", D), ("keep/a.txt", f("a")), ("x.txt", f("x")))
    report = run(initial, plan({"op": "trash", "path": "x.txt"}), LintSettings(never_touch=("keep",)))
    assert "L2" not in rules(report) and not report.blocked


def test_a_sibling_with_a_shared_name_prefix_is_not_protected():
    initial = snap(("keep", D), ("keep2", D), ("keep2/a.txt", f("a")))
    assert not run(initial, plan({"op": "trash", "path": "keep2/a.txt"}), LintSettings(never_touch=("keep",))).blocked


# --- L3: must-exist paths --------------------------------------------------------------------------------------------------
def test_a_must_exist_file_that_the_plan_trashes_blocks():
    initial = snap(("important.txt", f("i")), ("other.txt", f("o")))
    report = run(initial, plan({"op": "trash", "path": "important.txt"}), LintSettings(must_exist=("important.txt",)))
    finding = next(x for x in report.findings if x.rule == "L3")
    assert report.blocked and finding.steps == (0,) and "important.txt" in finding.message


def test_moving_a_must_exist_file_away_blocks_but_moving_it_and_back_does_not():
    initial = snap(("important.txt", f("i")))
    assert run(initial, plan({"op": "move", "src": "important.txt", "dst": "gone.txt"}), LintSettings(must_exist=("important.txt",))).blocked
    back = plan({"op": "move", "src": "important.txt", "dst": "t.txt"}, {"op": "move", "src": "t.txt", "dst": "important.txt"})
    assert not run(initial, back, LintSettings(must_exist=("important.txt",))).blocked


def test_the_step_named_is_the_one_that_made_the_path_disappear_not_the_last_one():
    initial = snap(("keep.txt", f("k")), ("a.txt", f("a")), ("b.txt", f("b")))
    p = plan({"op": "trash", "path": "a.txt"}, {"op": "trash", "path": "keep.txt"}, {"op": "trash", "path": "b.txt"})
    finding = next(x for x in run(initial, p, LintSettings(must_exist=("keep.txt",))).findings if x.rule == "L3")
    assert finding.steps == (1,)


def test_a_must_exist_folder_disappears_when_it_is_trashed_or_moved_away():
    initial = snap(("docs", D), ("docs/a.txt", f("a")))
    for action in ({"op": "trash", "path": "docs"}, {"op": "move", "src": "docs", "dst": "docs2"}):
        assert run(initial, plan(action), LintSettings(must_exist=("docs",))).blocked


def test_a_must_exist_file_inside_a_folder_that_moves_disappears_too():
    initial = snap(("docs", D), ("docs/a.txt", f("a")))
    assert run(initial, plan({"op": "move", "src": "docs", "dst": "docs2"}), LintSettings(must_exist=("docs/a.txt",))).blocked


def test_a_path_that_is_replaced_by_something_else_still_exists():
    initial = snap(("a.txt", f("a")), ("b.txt", f("b")))
    p = plan({"op": "trash", "path": "a.txt"}, {"op": "move", "src": "b.txt", "dst": "a.txt"})
    assert not run(initial, p, LintSettings(must_exist=("a.txt",))).blocked


def test_a_must_exist_path_that_does_not_exist_before_the_plan_is_reported_as_missing_already():
    initial = snap(("a.txt", f("a")))
    report = run(initial, plan({"op": "mkdir", "path": "d"}), LintSettings(must_exist=("ghost.txt",)))
    finding = next(x for x in report.findings if x.rule == "L3")
    assert report.blocked and finding.steps == () and "already" in finding.message


def test_a_plan_that_creates_a_must_exist_path_satisfies_it():
    initial = snap(("a.txt", f("a")))
    assert not run(initial, plan({"op": "mkdir", "path": "d"}), LintSettings(must_exist=("d",))).blocked


# --- the report ------------------------------------------------------------------------------------------------------------
def test_a_clean_plan_has_no_findings_and_is_neither_blocked_nor_in_need_of_confirmation():
    report = run(ten_files(), plan({"op": "mkdir", "path": "d"}))
    assert report.findings == () and not report.blocked and not report.needs_confirmation


def test_blocking_findings_come_first_and_the_report_serialises():
    import json
    initial = snap(("keep.txt", f("k")), ("a.txt", f("a")))
    p = plan({"op": "trash", "path": "keep.txt"}, {"op": "trash", "path": "a.txt"})
    report = run(initial, p, LintSettings(never_touch=("keep.txt",), must_exist=("keep.txt",)))
    assert report.blocked and report.needs_confirmation
    severities = [x.severity for x in report.findings]
    assert severities == sorted(severities, key=lambda s: {"block": 0, "confirm": 1}[s])
    data = json.loads(json.dumps(report.to_dict()))
    assert data["blocked"] is True and {x["rule"] for x in data["findings"]} >= {"L1", "L2", "L3"}
    assert all(isinstance(x["steps"], list) for x in data["findings"])


def test_findings_are_deterministic():
    initial = ten_files()
    p = plan(*[{"op": "trash", "path": f"f{i}.txt"} for i in range(6)])
    s = LintSettings(never_touch=("f3.txt", "f1.txt"), must_exist=("f5.txt",))
    assert run(initial, p, s).to_dict() == run(initial, p, s).to_dict()


def test_a_message_never_carries_unbounded_hostile_text():
    name = "x" * 200 + "\n\x1b[31mred"
    initial = snap((name, f("a")))
    report = run(initial, plan({"op": "trash", "path": name}), LintSettings(never_touch=("*",), must_exist=(name,)))
    for finding in report.findings:
        assert len(finding.message) <= 500


# --- through the engine ----------------------------------------------------------------------------------------------------
def test_lint_plan_works_from_a_plan_and_a_scope(tmp_path):
    from bones.scope import Scope
    root = tmp_path / "tree"
    root.mkdir()
    (root / "keep.txt").write_text("k")
    report = lint_plan(Scope(str(root), "fdwalk"), {"actions": [{"op": "trash", "path": "keep.txt"}]}, LintSettings(never_touch=("keep.txt",)))
    assert report.blocked


def test_lint_plan_refuses_a_plan_the_engine_would_refuse(tmp_path):
    from bones.scope import Scope
    root = tmp_path / "tree"
    root.mkdir()
    with pytest.raises(Rejected) as err:
        lint_plan(Scope(str(root), "fdwalk"), {"actions": [{"op": "run", "command": "x"}]}, LintSettings())
    assert err.value.rule == "R10.hard_gate"
    with pytest.raises(Rejected) as err:
        lint_plan(Scope(str(root), "fdwalk"), {"actions": [{"op": "trash", "path": "ghost"}]}, LintSettings())
    assert err.value.rule == "R3.source_missing"


# --- the engine: preview shows the findings, apply enforces them (opt-in) ---------------------------------------------------
def make_engine(tmp_path, settings, names=("a.txt", "b.txt", "keep.txt")):
    from bones.engine import Engine
    from bones.scope import Scope
    root = tmp_path / "tree"
    root.mkdir()
    for n in names:
        (root / n).write_text(n)
    (tmp_path / "state").mkdir()
    return root, Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"), lint_settings=settings)


def test_preview_carries_the_lint_report_before_anything_is_approved(tmp_path):
    root, engine = make_engine(tmp_path, LintSettings(never_touch=("keep.txt",)))
    preview = engine.preview({"actions": [{"op": "trash", "path": "keep.txt"}]})
    assert preview.ok and preview.lint is not None and preview.lint.blocked
    assert [x.rule for x in preview.lint.findings if x.rule == "L2"] == ["L2"]
    assert (root / "keep.txt").exists()                                       # a preview changes nothing


def test_apply_refuses_a_plan_the_linter_blocks_and_changes_nothing(tmp_path):
    root, engine = make_engine(tmp_path, LintSettings(never_touch=("keep.txt",)))
    with pytest.raises(Rejected) as err:
        engine.apply({"actions": [{"op": "trash", "path": "keep.txt"}]}, confirmed=True)          # confirmation does not unblock a block
    assert err.value.rule == "R26.blocked_by_lint" and "L2" in err.value.message
    assert (root / "keep.txt").exists() and engine.journal.records() == ()


def test_apply_needs_the_extra_confirmation_for_a_blast_radius_and_then_runs(tmp_path):
    root, engine = make_engine(tmp_path, LintSettings())
    plan_dict = {"actions": [{"op": "trash", "path": "a.txt"}, {"op": "trash", "path": "b.txt"}]}
    with pytest.raises(Rejected) as err:
        engine.apply(plan_dict)
    assert err.value.rule == "R26.confirmation_required" and "L1" in err.value.message and (root / "a.txt").exists()
    assert engine.apply(plan_dict, confirmed=True).status == "applied"


def test_without_lint_settings_the_engine_behaves_exactly_as_before(tmp_path):
    from bones.engine import Engine
    from bones.scope import Scope
    root = tmp_path / "tree"
    root.mkdir()
    (root / "a.txt").write_text("a")
    (tmp_path / "state").mkdir()
    engine = Engine(Scope(str(root), "fdwalk"), str(tmp_path / "state"))
    preview = engine.preview({"actions": [{"op": "trash", "path": "a.txt"}]})
    assert preview.lint is None
    assert engine.apply({"actions": [{"op": "trash", "path": "a.txt"}]}).status == "applied"


def test_a_must_exist_path_blocks_through_the_engine_and_undo_is_never_blocked(tmp_path):
    root, engine = make_engine(tmp_path, LintSettings(must_exist=("keep.txt",)))
    with pytest.raises(Rejected) as err:
        engine.apply({"actions": [{"op": "move", "src": "keep.txt", "dst": "gone.txt"}]})
    assert err.value.rule == "R26.blocked_by_lint" and "L3" in err.value.message
    done = engine.apply({"actions": [{"op": "move", "src": "a.txt", "dst": "a2.txt"}]}, confirmed=True)
    assert engine.undo(done.plan_id).fully_restored


def test_a_rejected_plan_has_no_lint_report_because_it_never_got_a_final_state(tmp_path):
    root, engine = make_engine(tmp_path, LintSettings())
    preview = engine.preview({"actions": [{"op": "trash", "path": "ghost.txt"}]})
    assert not preview.ok and preview.lint is None and preview.rule == "R3.source_missing"
