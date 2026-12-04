"""P-5, P-8 (proof playground): what the hosted scorecard page shows. `bones.scorecard.load(docs_dir)` reads ONLY the files a real run wrote
(`scorecard.json` from `make fuzz`, `mutants.json` from `make mutants`) and the list of what is outside the guarantee from section 10 of `docs/CONTRACT.md`.
It adds no number of its own. A missing or malformed file is an error, never a made-up default."""
import json
import os
import shutil
import pytest
from bones import scorecard
from bones.scorecard import ScorecardError, load
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DOCS = os.path.join(REPO, "docs")
def make(tmp_path, card=None, muts=None, contract=None):
    d = tmp_path / "docs"
    d.mkdir()
    shutil.copy(os.path.join(DOCS, "scorecard.json"), d / "scorecard.json")
    shutil.copy(os.path.join(DOCS, "mutants.json"), d / "mutants.json")
    shutil.copy(os.path.join(DOCS, "CONTRACT.md"), d / "CONTRACT.md")
    for name, value in (("scorecard.json", card), ("mutants.json", muts)):
        if value is not None:
            (d / name).write_text(value if isinstance(value, str) else json.dumps(value))
    if contract is not None:
        (d / "CONTRACT.md").write_text(contract)
    return str(d)
def test_the_real_files_load_and_carry_the_run_identity_the_page_must_show():
    got = load(DOCS)
    card, muts = got["scorecard"], got["mutants"]
    assert card["command"].startswith("python -m bones.fuzz") and isinstance(card["seed"], int) and len(card["commit"]["hash"]) == 40 and card["generated_at_utc"].endswith("Z")
    assert card["environment"]["rename_mode"] in ("atomic", "locked") and card["environment"]["scope_modes"] and "limits" in card
    assert muts["total"] >= 5 and muts["killed"] <= muts["total"] and isinstance(muts["survivors"], list) and muts["command"].startswith("python tests/mutation/")
    assert card["checks"]["crash"]["label"] == "against our disk model, not real hardware"
def test_the_numbers_are_exactly_the_files_numbers_and_nothing_is_added():
    got = load(DOCS)
    assert got["scorecard"] == json.load(open(os.path.join(DOCS, "scorecard.json"))) and got["mutants"] == json.load(open(os.path.join(DOCS, "mutants.json")))
def test_the_outside_the_guarantee_list_comes_from_section_10_of_the_contract():
    out = load(DOCS)["outside_the_guarantee"]
    text = " ".join(out)
    assert len(out) >= 5 and "Linux only" in text and "disk model" in text and "tamper-proof" in text and "random testing is evidence" in text.lower()
    assert all("**" not in line and "`" not in line for line in out)
def test_the_list_follows_the_contract_when_the_contract_changes(tmp_path):
    d = make(tmp_path, contract="# C\n## 9. x\n- not me\n## 10. Outside the guarantee (state these)\n- **First:** a thing with `code`.\n- Second thing.\nplain line\n## 11. Evidence\n- not me either\n")
    assert load(d)["outside_the_guarantee"] == ["First: a thing with code.", "Second thing."]
def test_a_contract_without_section_10_is_an_error_not_an_empty_list(tmp_path):
    with pytest.raises(ScorecardError):
        load(make(tmp_path, contract="# C\n## 9. x\n- a\n"))
@pytest.mark.parametrize("name", ["scorecard.json", "mutants.json", "CONTRACT.md"])
def test_a_missing_file_is_an_error_that_names_it(tmp_path, name):
    d = make(tmp_path)
    os.remove(os.path.join(d, name))
    with pytest.raises(ScorecardError) as e:
        load(d)
    assert name in str(e.value) and d not in str(e.value)
@pytest.mark.parametrize("bad", ["", "not json", "[]", "null", '{"schema": 99}', '{"schema": 1}'])
def test_a_malformed_scorecard_is_refused(tmp_path, bad):
    with pytest.raises(ScorecardError):
        load(make(tmp_path, card=bad))
@pytest.mark.parametrize("bad", ["", "nope", "[]", '{"total": 3}', '{"total": 3, "killed": 4, "survivors": [], "command": "x"}'])
def test_a_malformed_mutants_file_is_refused(tmp_path, bad):
    with pytest.raises(ScorecardError):
        load(make(tmp_path, muts=bad))
def test_a_scorecard_with_failures_or_survivors_is_shown_as_it_is(tmp_path):
    card = json.load(open(os.path.join(DOCS, "scorecard.json")))
    card["ok"], card["failures_total"] = False, 2
    card["failures"] = [{"check": "clean", "mode": "fdwalk", "key": "1:clean:fdwalk:3", "message": "x"}]
    muts = json.load(open(os.path.join(DOCS, "mutants.json")))
    muts["killed"], muts["ok"], muts["survivors"] = muts["total"] - 1, False, [{"id": "M3", "name": "n", "status": "survived"}]
    got = load(make(tmp_path, card=card, muts=muts))
    assert got["scorecard"]["failures_total"] == 2 and got["mutants"]["survivors"][0]["id"] == "M3"
def test_a_huge_file_is_refused_instead_of_read(tmp_path):
    d = make(tmp_path, card="{" + '"a":1,' * 2_000_000 + '"b":2}')
    with pytest.raises(ScorecardError):
        load(d)
def test_a_json_file_with_duplicate_keys_is_refused(tmp_path):
    with pytest.raises(ScorecardError):
        load(make(tmp_path, card='{"schema": 1, "schema": 1}'))
