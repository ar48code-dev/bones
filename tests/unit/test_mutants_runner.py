"""T19 (R25): the headline mutation runner `tests/mutation/run_mutants.py` (`make mutants`).

These tests do NOT run the mutants (that takes minutes and is what `make mutants` is for). They check the things that quietly
rot: that there are 5 to 8 mutants, that every patch still applies exactly once to the current source (a stale patch would
otherwise be reported as a survivor, or worse, silently skipped), that the test files each mutant is run against exist, that
a collection error is never counted as a kill, and that the result file has the shape the scorecard embeds."""
import importlib.util
import json
import os
import sys

import pytest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def load_runner():
    path = os.path.join(REPO, "tests", "mutation", "run_mutants.py")
    spec = importlib.util.spec_from_file_location("run_mutants", path)
    module = importlib.util.module_from_spec(spec)
    sys.modules["run_mutants"] = module
    spec.loader.exec_module(module)
    return module


@pytest.fixture(scope="module")
def runner():
    return load_runner()


def test_there_are_five_to_eight_headline_mutants_with_the_design_ids(runner):
    assert 5 <= len(runner.MUTANTS) <= 8
    assert [m.id for m in runner.MUTANTS] == [f"M{i}" for i in range(1, len(runner.MUTANTS) + 1)]
    assert len({m.name for m in runner.MUTANTS}) == len(runner.MUTANTS)


def test_every_patch_text_occurs_exactly_as_often_as_the_mutant_declares_and_all_of_them_are_replaced(runner):
    for m in runner.MUTANTS:
        source = open(os.path.join(REPO, m.path), encoding="utf-8").read()
        assert source.count(m.old) == m.count, f"{m.id}: the patch text occurs {source.count(m.old)} times in {m.path}, the mutant declares {m.count}"
        assert m.new != m.old, f"{m.id}: the patch changes nothing"
        assert m.count >= 1


def test_a_patch_with_the_wrong_declared_count_is_refused_not_applied_to_the_first_match(runner, tmp_path):
    m = runner.MUTANTS[3]                                  # M4 occurs several times
    assert m.count == 4
    bad = runner.Mutant(m.id, m.name, m.why, m.path, m.old, m.new, m.tests, count=1)
    (tmp_path / "bones").mkdir()
    shutil_copy = os.path.join(REPO, m.path)
    import shutil
    shutil.copy(shutil_copy, tmp_path / m.path)
    with pytest.raises(RuntimeError, match="declares 1"):
        runner._apply(str(tmp_path), bad)
    runner._apply(str(tmp_path), m)                        # the right count applies, and replaces every occurrence
    assert (tmp_path / m.path).read_text(encoding="utf-8").count(m.old) == 0


def test_every_patch_changes_something_that_compiles(runner):
    for m in runner.MUTANTS:
        source = open(os.path.join(REPO, m.path), encoding="utf-8").read()
        compile(source.replace(m.old, m.new, 1), m.path, "exec")


def test_every_mutant_names_the_tests_it_is_run_against_and_they_exist(runner):
    for m in runner.MUTANTS:
        assert m.tests, m.id
        for t in m.tests:
            assert os.path.exists(os.path.join(REPO, t)), f"{m.id}: {t} does not exist"


def test_every_mutant_explains_in_plain_words_what_is_broken_and_why_it_matters(runner):
    for m in runner.MUTANTS:
        assert len(m.name) > 20 and len(m.why) > 40, m.id


def test_the_mutants_cover_the_headline_bug_classes_of_the_design(runner):
    text = " ".join(m.name.lower() for m in runner.MUTANTS)
    for needle in ("modification time", "before the effect", "prefix", "changed since", "destination", "previous", "roll", "second undo"):
        assert needle in text, f"no headline mutant mentions {needle!r}"


# --- classification: what counts as a kill ---------------------------------------------------------------------------------
def test_a_failing_assertion_is_a_kill(runner):
    out = "tests/unit/test_x.py:10: AssertionError\nFAILED tests/unit/test_x.py::test_a - assert 1 == 2\n1 failed in 0.1s"
    assert runner.classify(1, out).status == "killed"
    assert runner.classify(1, out).killed_by == "tests/unit/test_x.py::test_a"


def test_a_collection_error_is_never_a_kill(runner):
    out = "ERROR tests/unit/test_x.py\nE   ImportError: cannot import name 'x'\n1 error in 0.1s"
    assert runner.classify(2, out).status == "error"
    assert runner.classify(2, out).killed_by is None


def test_a_crash_that_is_not_an_assertion_is_reported_as_an_error_not_a_kill(runner):
    out = "FAILED tests/unit/test_x.py::test_a - ZeroDivisionError: division by zero\nE   ZeroDivisionError\n1 failed"
    assert runner.classify(1, out).status == "error"


def test_a_runtime_error_raised_by_the_runtime_itself_is_a_kill(runner):
    out = "FAILED tests/unit/test_x.py::test_a - bones.errors.Rejected: [R3.x] bad\nE   bones.errors.Rejected: [R3.x] bad\n1 failed"
    assert runner.classify(1, out).status == "killed"


def test_an_explicit_pytest_fail_is_a_kill(runner):
    out = "FAILED tests/unit/test_x.py::test_a - Failed: hashing started although the cap was exceeded\nE   Failed: hashing started\n1 failed"
    assert runner.classify(1, out).status == "killed"


def test_a_plain_runtime_exception_is_still_not_a_kill(runner):
    out = "FAILED tests/unit/test_x.py::test_a - RuntimeError: boom\nE   RuntimeError: boom\n1 failed"
    assert runner.classify(1, out).status == "error"


def test_all_green_means_the_mutant_survived(runner):
    assert runner.classify(0, "12 passed in 1s").status == "survived"


def test_a_timeout_is_an_error_not_a_kill_and_not_a_survivor(runner):
    assert runner.classify(None, "").status == "error"


# --- the result file ---------------------------------------------------------------------------------------------------------
def fake_results(runner, statuses):
    return [runner.Outcome(m, runner.Verdict(s, "tests/unit/t.py::t" if s == "killed" else None, "x"), 1.0, None)
            for m, s in zip(runner.MUTANTS, statuses)]


def test_the_report_counts_killed_and_total_and_lists_every_survivor_as_a_test_gap(runner):
    statuses = ["killed"] * (len(runner.MUTANTS) - 2) + ["survived", "error"]
    report = runner.build_report(fake_results(runner, statuses), command="make mutants", commit={"hash": "a" * 40, "dirty": False}, now=0)
    assert report["total"] == len(runner.MUTANTS) and report["killed"] == len(runner.MUTANTS) - 2
    assert [s["id"] for s in report["survivors"]] == [runner.MUTANTS[-2].id, runner.MUTANTS[-1].id]
    assert all("test gap" in s["treat_as"] for s in report["survivors"])
    assert report["command"] == "make mutants" and report["ok"] is False


def test_the_report_has_the_fields_the_scorecard_embeds(runner):
    report = runner.build_report(fake_results(runner, ["killed"] * len(runner.MUTANTS)), command="c", commit={"hash": "b" * 40, "dirty": True}, now=0)
    for key in ("schema", "command", "commit", "generated_at_utc", "python", "total", "killed", "survivors", "mutants", "ok", "note"):
        assert key in report, key
    row = report["mutants"][0]
    for key in ("id", "name", "file", "why", "status", "killed_by", "tests_run", "seconds"):
        assert key in row, key
    assert report["ok"] is True and report["survivors"] == []
    json.dumps(report)


def test_the_report_says_plainly_that_a_subset_of_tests_ran_per_mutant(runner):
    report = runner.build_report(fake_results(runner, ["killed"] * len(runner.MUTANTS)), command="c", commit={"hash": "b" * 40, "dirty": False}, now=0)
    assert "subset" in report["note"].lower() and "hand-written" in report["note"].lower()


def test_fuzz_detection_is_reported_separately_and_does_not_change_the_kill_count(runner):
    results = fake_results(runner, ["killed"] * len(runner.MUTANTS))
    results[0] = runner.Outcome(results[0].mutant, results[0].verdict, 1.0, True)
    report = runner.build_report(results, command="c", commit={"hash": "b" * 40, "dirty": False}, now=0)
    assert report["killed"] == len(runner.MUTANTS) and report["mutants"][0]["fuzz_detects"] is True
    assert report["mutants"][1]["fuzz_detects"] is None
# --- the count of the other planted bugs is read from the files, never typed in ----------------------------------------------------
def write_runner(folder, name, body):
    (folder / name).write_text(body)
def test_other_planted_bugs_are_counted_from_the_runner_files(runner, tmp_path):
    write_runner(tmp_path, "run_a_mutants.py", 'MUTANTS = {"x": 1, "y": 2, "z": 3}\n')
    write_runner(tmp_path, "run_b_mutants.py", 'MUTANTS: list = [1, 2]\n')
    write_runner(tmp_path, "run_mutants.py", 'MUTANTS = [1, 2, 3, 4, 5]\n')               # the headline runner is not counted twice
    write_runner(tmp_path, "notes.py", 'MUTANTS = [1]\n')
    got = runner.count_other_planted(str(tmp_path))
    assert got == {"total": 5, "by_runner": {"run_a_mutants.py": 3, "run_b_mutants.py": 2}, "not_counted": []}
def test_a_runner_whose_list_cannot_be_counted_from_its_source_is_named_not_guessed(runner, tmp_path):
    write_runner(tmp_path, "run_a_mutants.py", 'MUTANTS = [1, 2]\n')
    write_runner(tmp_path, "run_b_mutants.py", 'MUTANTS = build()\n')
    write_runner(tmp_path, "run_c_mutants.py", 'def f():\n    pass\n')
    write_runner(tmp_path, "run_d_mutants.py", 'def (:\n')
    got = runner.count_other_planted(str(tmp_path))
    assert got["total"] == 2 and got["not_counted"] == ["run_b_mutants.py", "run_c_mutants.py", "run_d_mutants.py"]
def test_the_real_count_matches_what_importing_each_runner_gives(runner):
    folder = os.path.join(REPO, "tests", "mutation")
    got = runner.count_other_planted(folder)
    assert got["not_counted"] == [] and got["total"] == sum(got["by_runner"].values()) and got["total"] > 100
    for name, n in got["by_runner"].items():
        spec = importlib.util.spec_from_file_location("probe_" + name[:-3], os.path.join(folder, name))
        module = importlib.util.module_from_spec(spec)
        sys.path.insert(0, folder)
        try:
            spec.loader.exec_module(module)
        finally:
            sys.path.remove(folder)
        assert len(module.MUTANTS) == n, name
def test_the_report_carries_the_count_and_the_note_has_no_typed_number(runner):
    other = {"total": 7, "by_runner": {"run_a_mutants.py": 7}, "not_counted": []}
    report = runner.build_report(fake_results(runner, ["killed"] * len(runner.MUTANTS)), command="c", commit={"hash": "b" * 40, "dirty": False}, now=0, other_planted=other)
    assert report["other_planted"] == other
    assert not any(ch.isdigit() for ch in report["note"])
def test_no_hard_coded_count_of_other_bugs_remains_in_the_runner_source():
    text = open(os.path.join(REPO, "tests", "mutation", "run_mutants.py"), encoding="utf-8").read()
    assert "156" not in text and "Another " not in text
# --- no planted bug in any runner may be stale ------------------------------------------------------------------------------------
def other_runner_modules():
    folder = os.path.join(REPO, "tests", "mutation")
    sys.path.insert(0, folder)
    try:
        for name in sorted(os.listdir(folder)):
            if name.startswith("run_") and name.endswith("_mutants.py") and name != "run_mutants.py":
                spec = importlib.util.spec_from_file_location("stale_probe_" + name[:-3], os.path.join(folder, name))
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
                yield name, module
    finally:
        sys.path.remove(folder)
def patches_of(module):
    """(label, path, old, declared_count or None) for every entry shaped (path, old, new, ...)."""
    table = getattr(module, "MUTANTS", None)
    items = table.items() if isinstance(table, dict) else enumerate(table or ())
    for label, value in items:
        if isinstance(value, tuple) and len(value) >= 3 and all(isinstance(x, str) for x in value[:3]) and value[0].endswith(".py"):
            count = value[4] if len(value) >= 5 and isinstance(value[4], int) else None
            yield str(label), value[0], value[1], count
def test_every_planted_bug_of_every_runner_still_matches_the_source_it_patches():
    checked, stale = 0, []
    for name, module in other_runner_modules():
        for label, path, old, count in patches_of(module):
            source = open(os.path.join(REPO, path), encoding="utf-8").read()
            found = source.count(old)
            checked += 1
            if (count is None and found < 1) or (count is not None and found != count):
                stale.append(f"{name}: {label[:70]} ({found} matches, declared {count})")
    assert checked >= 150, f"only {checked} patches could be read; the runners' shapes changed?"
    assert not stale, "stale planted bugs:\n" + "\n".join(stale)
