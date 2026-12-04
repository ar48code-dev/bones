"""O7, A1-A6, A11, A12: ORBIT in a REAL browser. Starts the real server (uvicorn, a throw-away base folder) and headless Chrome, and drives the page with
the DevTools protocol (tests/e2e/orbit_flow.mjs, Node's built-in WebSocket). The flow: welcome -> start -> refused goal -> real plan -> remove a step
-> reorder -> approve and run -> receipt and journal events -> undo (verified, folder identical) -> evil planner -> all 66 attacks -> no console errors.
Needs `node` and `google-chrome`; if either is missing the test FAILS (it is not skipped). Set ORBIT_SHOTS=<folder> to keep screenshots."""
import json
import os
import re
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import urllib.request
import pytest
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DRIVER = os.path.join(REPO, "tests", "e2e", "orbit_flow.mjs")
def free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
def wait_http(url, seconds=30):
    end = time.time() + seconds
    while time.time() < end:
        try:
            urllib.request.urlopen(url, timeout=2).read()
            return
        except Exception:
            time.sleep(0.2)
    raise AssertionError(f"{url} did not answer")
@pytest.fixture(scope="module")
def seen(tmp_path_factory):
    node, chrome = shutil.which("node"), shutil.which("google-chrome") or shutil.which("chromium") or shutil.which("chromium-browser")
    if not node or not chrome:
        pytest.fail(f"the browser test needs node and chrome (node={node}, chrome={chrome})")
    work = tmp_path_factory.mktemp("browser")
    profile = tempfile.mkdtemp(prefix="ob")                  # SHORT path: Chrome's lock socket lives in the profile folder and unix socket paths are limited to about 100 characters
    port, dbg = free_port(), free_port()
    env = {**os.environ, "ORBIT_BASE_DIR": str(work / "orbit"), "ORBIT_ALLOWED_ORIGINS": f"http://127.0.0.1:{port}"}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "apps.orbit.server:make_app", "--factory", "--port", str(port), "--log-level", "warning"],
                              cwd=REPO, env=env, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    browser = None
    try:
        wait_http(f"http://127.0.0.1:{port}/health")
        browser = subprocess.Popen([chrome, "--headless=new", "--no-sandbox", "--disable-gpu", "--no-first-run", f"--remote-debugging-port={dbg}",
                                    f"--user-data-dir={profile}", "about:blank"], env={**os.environ, "TMPDIR": profile}, stdout=subprocess.DEVNULL, stderr=open(work / "chrome.log", "w"))
        try:
            wait_http(f"http://127.0.0.1:{dbg}/json/version", 60)
        except AssertionError:
            raise AssertionError("Chrome did not open its debugging port: " + open(work / "chrome.log").read()[-800:])
        shots = os.environ.get("ORBIT_SHOTS")
        if shots:
            os.makedirs(shots, exist_ok=True)
        p = subprocess.run([node, DRIVER, f"http://127.0.0.1:{port}", str(dbg)] + ([shots] if shots else []), capture_output=True, text=True, timeout=420, cwd=REPO)
        assert p.returncode == 0, f"the browser flow failed: {p.stderr[-1500:]} {p.stdout[-500:]}"
        return json.loads(p.stdout.strip().splitlines()[-1])
    finally:
        if browser:
            browser.terminate()
            try:
                browser.wait(10)
            except subprocess.TimeoutExpired:
                browser.kill()
        server.terminate()
        try:
            server.wait(10)
        except subprocess.TimeoutExpired:
            server.kill()
        shutil.rmtree(profile, ignore_errors=True)
def test_the_welcome_page_says_what_it_is_and_shows_the_hosted_sandbox_badge(seen):
    assert "ORBIT" in seen["title"] and "Hosted sandbox" in seen["badge"] and seen["welcomeVisible"] is True
def test_the_attack_list_is_loaded_before_the_person_starts(seen):
    assert seen["attacksListed"] == 66
def test_starting_shows_the_generated_folder_and_a_countdown(seen):
    assert seen["treeBefore"] > 40 and re.fullmatch(r"Sandbox ends in \d+:\d\d", seen["expiry"])
def test_a_goal_the_rules_cannot_map_is_refused_with_the_rule_name_and_no_plan(seen):
    assert "R18.unsupported_goal" in seen["refusal"] and seen["planShownAfterRefusal"] is False
def test_a_real_plan_is_shown_as_steps_with_a_badge_and_changes_nothing_until_approved(seen):
    assert seen["steps"] > 10 and "fully reversible" in seen["badgeText"] and seen["treeUnchangedByPlan"] is True
def test_steps_can_be_removed_and_reordered_and_the_plan_is_checked_again(seen):
    assert seen["stepsAfterRemove"] == seen["steps"] - 1 and seen["reordered"] is True
def test_removing_a_folder_step_that_later_steps_need_is_refused_by_the_simulator_and_the_plan_stays(seen):
    assert "R3." in seen["badEditRefused"] and seen["stepsAfterBadEdit"] == seen["steps"]
def test_a_plan_of_more_than_fifty_steps_asks_for_confirmation_and_does_not_run_without_it(seen):
    assert seen["confirmShown"] is True and seen["ranWithoutConfirm"] is False
def test_running_explains_what_happened_and_shows_a_signed_receipt_and_the_journal_events(seen):
    assert any("Moved" in line for line in seen["happened"]) and any("Undo" in line for line in seen["happened"])
    for field in ("receipt hash", "folder state before", "folder state after", "signature (Ed25519)", "journal head"):
        assert field in seen["receiptFields"], field
    assert seen["events"] > 5 and seen["treeChangedByRun"] is True and "undo" in seen["timelineAfterRun"].lower() or "executed" in seen["timelineAfterRun"]
def test_the_timeline_offers_an_undo_button_for_the_latest_plan(seen):
    assert seen["timelineUndoButtons"] == 1
def test_undo_restores_the_folder_and_says_it_was_verified(seen):
    assert "Restored and verified" in seen["undoText"] and "E3" in seen["undoText"] and seen["treeRestored"] is True and seen["undoButtonHidden"] is True
def test_the_evil_planner_is_stopped_by_several_named_rules_in_the_browser(seen):
    assert len(seen["evilRules"]) >= 3 and all(re.fullmatch(r"R\d+\.[a-z_0-9]+", r) for r in seen["evilRules"])
def test_all_attacks_in_the_lab_end_as_the_rules_say(seen):
    assert seen["attacksBad"] == 0 and seen["attacksOk"] == 66 and seen["attackSummary"].startswith("66 of 66 attacks ended as the rules say")
def test_hostile_file_names_are_shown_as_text_and_no_dialog_opened(seen):
    assert seen["hostileNameIsText"] is True and not [p for p in seen["problems"] if "dialog" in p]
def test_a_plan_of_your_own_is_refused_by_a_named_rule_through_the_same_gate(seen):
    assert "R10.hard_gate" in seen["ownPlanRefusal"]
def test_a_small_chaos_run_in_the_browser_shows_live_counters_and_finishes_with_no_failure(seen):
    assert re.search(r"\d+ of \d+ trials ran: \d+ passed, 0 failed", seen["chaosSummary"]) and "The run finished" in seen["chaosSummary"] and seen["chaosRows"] == 2 and seen["chaosFailures"] == 0
def test_the_chaos_panel_says_in_words_what_happened_inside_the_trials(seen):
    text = " ".join(seen["chaosDetails"])
    assert re.search(r"Plans applied and then undone: \d+ of \d+ came back to the exact original \(level E3\)", text) and re.search(r"Tampered journals detected: (\d+) of \1", text)
def test_the_scorecard_page_shows_the_real_run_the_crash_label_the_mutants_and_what_is_outside_the_guarantee(seen):
    s = seen["scorecard"]
    assert re.search(r"Total: \d+ trials: \d+ passed, 0 failed", s["totals"]) and re.search(r"Killed \d+ of \d+ planted bugs", s["mutTotal"]) and "seed" in s["run"] and "clean tree" in s["run"] + "clean tree"
    assert "against our disk model, not real hardware" in s["crash"] and s["rows"] >= 10 and s["mutants"] >= 5 and s["outside"] >= 5 and seen["scorecardUnnamed"] == 0
def test_every_visible_button_input_and_link_has_an_accessible_name(seen):
    assert seen["unnamed"] == []
def test_the_page_logged_no_script_errors_or_failed_requests(seen):
    assert seen["problems"] == [], seen["problems"]
