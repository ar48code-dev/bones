"""The proof that both apps stand on ONE skeleton (Skeleton Crew: a lean skeleton plus two distinct apps from it).

`bones.skeleton.build_report(repo)` reads the Python files with `ast` and records, for each app, which `bones` modules it imports (directly and through
other `bones` modules), which ones both apps share, which only one uses, and whether the two boundary rules hold (`bones` imports no app; the apps do not
import each other). Nothing is typed in: `docs/skeleton.json` is the output of `python3 scripts/render_skeleton.py --write`, and a test here fails if the
committed file is stale. The numbers are line counts and import counts, not a claim about quality."""
import json
import os
import subprocess
import sys

import pytest

from bones.skeleton import SkeletonError, build_report, load

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def tree(tmp_path, files):
    for rel, text in files.items():
        path = tmp_path / rel
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text)
    return str(tmp_path)


BASE = {
    "bones/__init__.py": "",
    "bones/a.py": "X = 1\nY = 2\n",
    "bones/b.py": "from .a import X\nZ = X\n",
    "bones/c.py": "import bones.a\n",
    "bones/d.py": "from bones import a\n",
    "bones/unused.py": "U = 1\n",
    "apps/__init__.py": "",
    "apps/one/__init__.py": "",
    "apps/one/svc.py": "from bones.b import Z\nfrom bones.c import *\n",
    "apps/two/__init__.py": "",
    "apps/two/svc.py": "from bones.a import X\nfrom bones import d\n",
}


def test_it_lists_the_bones_modules_each_app_imports_and_follows_imports_inside_bones(tmp_path):
    r = build_report(tree(tmp_path, BASE))
    one, two = {a["folder"]: a for a in r["apps"]}["apps/one"], {a["folder"]: a for a in r["apps"]}["apps/two"]
    assert one["bones_modules_direct"] == ["bones.b", "bones.c"]
    assert one["bones_modules"] == ["bones.a", "bones.b", "bones.c"]                    # b imports a, c imports a
    assert two["bones_modules_direct"] == ["bones.a", "bones.d"]                       # `from bones import d` names the module d
    assert two["bones_modules"] == ["bones.a", "bones.d"]
    assert r["shared"] == ["bones.a"] and r["only"] == {"apps/one": ["bones.b", "bones.c"], "apps/two": ["bones.d"]}
    assert r["shared_direct"] == [] and r["only_direct"] == {"apps/one": ["bones.b", "bones.c"], "apps/two": ["bones.a", "bones.d"]}      # what each app's own code imports
    assert r["skeleton"]["modules"] == ["bones.a", "bones.b", "bones.c", "bones.d", "bones.unused"] and r["skeleton"]["unused_by_both"] == ["bones.unused"]


def test_lines_are_physical_lines_of_python_files_only(tmp_path):
    files = dict(BASE)
    files.update({"apps/one/static/app.js": "x\n" * 500, "apps/one/__pycache__/junk.py": "x = 1\n" * 99, "apps/one/tests/t.py": "x = 1\n" * 99})
    r = build_report(tree(tmp_path, files))
    one = {a["folder"]: a for a in r["apps"]}["apps/one"]
    assert one["lines"] == 2 and one["python_files"] == 2                                # __init__.py (0) + svc.py (2): static files, caches and tests are not counted
    assert r["skeleton"]["lines"] == 2 + 2 + 1 + 1 + 1 and one["skeleton_lines_used"] == 2 + 2 + 1       # the lines of a, b and c: the modules app one needs


def test_the_boundary_rules_are_checked_and_a_violation_is_reported_not_hidden(tmp_path):
    ok = build_report(tree(tmp_path / "ok", BASE))
    assert ok["rules"] == {"bones_imports_no_app": True, "apps_import_each_other": False}
    bad_files = dict(BASE)
    bad_files["bones/a.py"] = "from apps.one import svc\n"
    bad_files["apps/one/svc.py"] += "from apps.two import svc as other\n"
    bad = build_report(tree(tmp_path / "bad", bad_files))
    assert bad["rules"] == {"bones_imports_no_app": False, "apps_import_each_other": True}


def test_each_app_is_labelled_with_the_control_its_modules_show(tmp_path):
    files = dict(BASE)
    files["bones/engine.py"] = "E = 1\n"
    files["bones/commit.py"] = "C = 1\n"
    files["apps/one/svc.py"] += "from bones.engine import E\n"
    files["apps/two/svc.py"] += "from bones.commit import C\n"
    r = build_report(tree(tmp_path, files))
    by = {a["folder"]: a for a in r["apps"]}
    assert by["apps/one"]["controls"] == ["JOURNAL_UNDO"] and by["apps/two"]["controls"] == ["STAGED_COMMIT"]


def test_a_missing_folder_is_an_error_not_an_empty_report(tmp_path):
    with pytest.raises(SkeletonError):
        build_report(str(tmp_path))
    with pytest.raises(SkeletonError):
        build_report(tree(tmp_path, {"bones/a.py": "X = 1\n"}))


def test_a_file_that_is_not_valid_python_is_an_error(tmp_path):
    files = dict(BASE)
    files["apps/one/broken.py"] = "def (:\n"
    with pytest.raises(SkeletonError):
        build_report(tree(tmp_path, files))


def test_load_refuses_a_missing_malformed_or_foreign_file(tmp_path):
    for content in (None, "not json", "[]", json.dumps({"schema": 2})):
        d = tmp_path / ("x" + str(abs(hash(content))))
        d.mkdir()
        if content is not None:
            (d / "skeleton.json").write_text(content)
        with pytest.raises(SkeletonError):
            load(str(d))
    d = tmp_path / "good"
    d.mkdir()
    (d / "skeleton.json").write_text(json.dumps(build_report(tree(tmp_path / "t", BASE))))
    assert load(str(d))["schema"] == 1


# --- the real repository --------------------------------------------------------------------------------------------------------------
def test_the_committed_skeleton_file_is_what_the_code_gives_today():
    committed = json.load(open(os.path.join(REPO, "docs", "skeleton.json"), encoding="utf-8"))
    assert committed == build_report(REPO), "docs/skeleton.json is stale: run `python3 scripts/render_skeleton.py --write`"


def test_the_real_apps_share_one_skeleton_and_the_boundary_rules_hold():
    r = build_report(REPO)
    by = {a["folder"]: a for a in r["apps"]}
    assert set(by) == {"apps/orbit", "apps/second_chance"}
    assert r["rules"] == {"bones_imports_no_app": True, "apps_import_each_other": False}
    assert r["shared"] and set(r["shared"]) <= set(r["skeleton"]["modules"])
    assert r["shared_direct"] and set(r["shared_direct"]) <= set(r["shared"])                       # both apps' own code imports the same skeleton modules
    assert all(r["only_direct"][a] for a in r["only_direct"])                                        # and each app also uses modules the other does not
    for app in by.values():
        assert app["bones_modules"] and set(app["bones_modules"]) <= set(r["skeleton"]["modules"]) and app["lines"] > 0
    assert by["apps/orbit"]["controls"] == ["JOURNAL_UNDO"] and by["apps/second_chance"]["controls"] == ["STAGED_COMMIT"]


def test_the_script_check_exits_zero_when_fresh_and_one_when_stale(tmp_path):
    script = os.path.join(REPO, "scripts", "render_skeleton.py")
    assert subprocess.run([sys.executable, script, "--check"], capture_output=True, text=True, timeout=60, cwd=REPO).returncode == 0
    work = tmp_path / "w"
    tree(work, BASE)
    (work / "docs").mkdir()
    (work / "docs" / "skeleton.json").write_text("{}")
    r = subprocess.run([sys.executable, script, "--check", "--repo", str(work)], capture_output=True, text=True, timeout=60)
    assert r.returncode == 1 and "stale" in (r.stdout + r.stderr).lower()
    w = subprocess.run([sys.executable, script, "--write", "--repo", str(work)], capture_output=True, text=True, timeout=60)
    assert w.returncode == 0
    assert subprocess.run([sys.executable, script, "--check", "--repo", str(work)], capture_output=True, text=True, timeout=60).returncode == 0
