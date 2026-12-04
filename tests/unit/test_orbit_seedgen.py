"""O1 (A7): the messy-folder generator for ORBIT's hosted sandbox. Deterministic from a seed (same seed, same names, bytes, modes and modification
times), small (well inside the sandbox caps), and deliberately awkward: mixed types, duplicates, odd and hostile names (markup, spaces, a leading
dash, a name that squats on a folder the organizer would create), nested folders, a hidden file, links that stay inside the folder."""
import os
import stat
import pytest
from apps.orbit import seedgen
from bones.fsstate import take
from bones.scope import Scope
def digest(root):
    out = {}
    for base, dirs, files in os.walk(root):
        for name in sorted(dirs + files):
            p = os.path.join(base, name)
            st = os.lstat(p)
            rel = os.path.relpath(p, root)
            body = os.readlink(p) if stat.S_ISLNK(st.st_mode) else (open(p, "rb").read() if stat.S_ISREG(st.st_mode) else None)
            out[rel] = (stat.S_IFMT(st.st_mode), stat.S_IMODE(st.st_mode), st.st_mtime_ns if not stat.S_ISDIR(st.st_mode) else None, body)
    return out
def test_the_same_seed_gives_the_same_folder(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    seedgen.make_messy_folder(str(a), seed=7)
    seedgen.make_messy_folder(str(b), seed=7)
    assert digest(a) == digest(b)
def test_different_seeds_give_different_folders(tmp_path):
    a, b = tmp_path / "a", tmp_path / "b"
    a.mkdir()
    b.mkdir()
    seedgen.make_messy_folder(str(a), seed=1)
    seedgen.make_messy_folder(str(b), seed=2)
    assert digest(a) != digest(b)
def test_the_report_matches_what_is_on_disk_and_stays_inside_the_caps(tmp_path):
    report = seedgen.make_messy_folder(str(tmp_path), seed=11)
    files = [p for p, v in digest(tmp_path).items() if v[0] == stat.S_IFREG]
    total = sum(os.path.getsize(tmp_path / p) for p in files)
    assert report["files"] == len(files) and report["bytes"] == total
    assert report["files"] <= seedgen.MAX_FILES and report["bytes"] <= seedgen.MAX_BYTES
    assert 40 <= report["files"] and report["seed"] == 11
def test_the_folder_holds_every_kind_of_awkwardness(tmp_path):
    seedgen.make_messy_folder(str(tmp_path), seed=3)
    d = digest(tmp_path)
    names = [os.path.basename(p) for p in d]
    exts = {os.path.splitext(n)[1].lower() for n in names}
    assert {".jpg", ".png", ".pdf", ".txt", ".zip", ".mp3", ".docx", ".csv", ".py"} <= exts           # mixed types
    assert any(n.endswith(".JPG") for n in names)                                                     # upper-case extension
    assert any(n.startswith(".") for n in names)                                                      # hidden file
    assert any(" (1)" in n or " copy" in n for n in names)                                            # duplicates
    assert any(n.startswith("-") for n in names) and any("<" in n for n in names) and any(" " in n for n in names)
    assert any(n == "Documents" and d[p][0] == stat.S_IFREG for p, n in ((p, os.path.basename(p)) for p in d))   # a FILE squatting on a folder name
    assert any(v[0] == stat.S_IFDIR for v in d.values()) and any("/" in p for p in d)                  # nested folders
    assert any(v[0] == stat.S_IFLNK for v in d.values())                                              # links
    assert len({v[2] for v in d.values() if v[2]}) > 20                                               # many different times
def test_modification_times_span_several_months(tmp_path):
    seedgen.make_messy_folder(str(tmp_path), seed=5)
    months = {(__import__("datetime").datetime.utcfromtimestamp(v[2] / 1e9).strftime("%Y-%m")) for v in digest(tmp_path).values() if v[2]}
    assert len(months) >= 4
def test_links_never_point_outside_the_folder(tmp_path):
    root = tmp_path / "tree"
    root.mkdir()
    seedgen.make_messy_folder(str(root), seed=9)
    for base, dirs, files in os.walk(root):
        for name in dirs + files:
            p = os.path.join(base, name)
            if os.path.islink(p):
                target = os.readlink(p)
                assert not os.path.isabs(target)
                resolved = os.path.normpath(os.path.join(os.path.dirname(p), target))
                assert resolved == str(root) or resolved.startswith(str(root) + os.sep), (p, target)
def test_the_scope_can_read_the_generated_folder(tmp_path):
    seedgen.make_messy_folder(str(tmp_path), seed=4)
    with Scope(str(tmp_path), "fdwalk") as scope:
        assert len(take(scope)) > 40
def test_a_folder_that_is_not_empty_is_refused_and_nothing_is_written(tmp_path):
    (tmp_path / "x.txt").write_text("mine")
    with pytest.raises(ValueError):
        seedgen.make_messy_folder(str(tmp_path), seed=1)
    assert sorted(os.listdir(tmp_path)) == ["x.txt"] and (tmp_path / "x.txt").read_text() == "mine"
@pytest.mark.parametrize("seed", [-1, 2**64, 1.5, "7", True])
def test_a_bad_seed_is_refused(tmp_path, seed):
    with pytest.raises(ValueError):
        seedgen.make_messy_folder(str(tmp_path), seed=seed)
def test_a_missing_folder_is_refused(tmp_path):
    with pytest.raises(ValueError):
        seedgen.make_messy_folder(str(tmp_path / "nope"), seed=1)
def test_the_default_seed_is_chosen_from_the_injected_source(tmp_path):
    report = seedgen.make_messy_folder(str(tmp_path), seed=None, pick_seed=lambda: 123)
    assert report["seed"] == 123
def test_duplicates_really_have_the_same_bytes_as_their_originals(tmp_path):
    seedgen.make_messy_folder(str(tmp_path), seed=21)
    for copy, original in (("holiday-1 (1).jpg", "holiday-1.jpg"), ("report copy.docx", "report.docx"), ("Meeting notes (1).txt", "Meeting notes.txt")):
        assert (tmp_path / copy).read_bytes() == (tmp_path / original).read_bytes() and (tmp_path / copy).stat().st_size > 0
def test_every_odd_name_is_one_file_in_the_top_folder_not_a_hidden_folder_path(tmp_path):
    """A name with a slash in it would silently become folders ('<b>bold</b>.txt' is the folder '<b>bold<' holding 'b>.txt')."""
    seedgen.make_messy_folder(str(tmp_path), seed=13)
    top = set(os.listdir(tmp_path))
    for name in ("<b>bold.txt", "<img src=x onerror=alert(1)>.txt", '"quoted" name.txt', "-rf.txt", "weird  name   with spaces.pdf", "\u00fcn\u00efcode-\u30d5\u30a1\u30a4\u30eb.txt"):
        assert name in top and os.path.isfile(tmp_path / name), name
    assert not [n for n in top if n.startswith("<") and os.path.isdir(tmp_path / n)]
    for fixed in seedgen._FIXED:
        assert "/" not in fixed, fixed
