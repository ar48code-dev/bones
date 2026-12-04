"""Second Chance (B1-B10) in a REAL browser. Starts the real server (uvicorn, a throw-away base folder) and headless Chrome, and drives the page with
the DevTools protocol (tests/e2e/sc_flow.mjs, Node's built-in WebSocket). The flow: welcome -> start -> refused goal -> real plan -> remove a step
-> reorder -> approve and run -> receipt and journal events -> undo (verified, folder identical) -> evil planner -> all 66 attacks -> no console errors.
Needs `node` and `google-chrome`; if either is missing the test FAILS (it is not skipped). Set SC_SHOTS=<folder> to keep screenshots."""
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
DRIVER = os.path.join(REPO, "tests", "e2e", "sc_flow.mjs")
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
    env = {**os.environ, "SC_BASE_DIR": str(work / "sc"), "SC_ALLOWED_ORIGINS": f"http://127.0.0.1:{port}"}
    server = subprocess.Popen([sys.executable, "-m", "uvicorn", "apps.second_chance.server:make_app", "--factory", "--port", str(port), "--log-level", "warning"],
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
        shots = os.environ.get("SC_SHOTS")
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
def test_the_page_says_it_is_a_simulated_provider_from_the_first_screen(seen):
    assert "Second Chance" in seen["title"] and "Simulated provider" in seen["badge"] and seen["attacksListed"] >= 40
def test_the_policy_is_shown_signed_with_its_limits(seen):
    assert seen["policySigned"] == "signed" and "$200.00" in seen["policyText"] and "$500.00" in seen["policyText"] and "Acme" in seen["policyText"] and re.fullmatch(r"Wallet ends in \d+:\d\d", seen["expiry"])
def test_requests_that_break_the_policy_or_try_to_change_it_are_refused_with_the_named_rule_and_no_plan(seen):
    assert seen["refusedPayee"] and seen["refusedLimit"] and seen["refusedRaise"] and seen["noPlanAfterRefusals"] is True
def test_the_plan_card_shows_amount_control_and_both_badges_and_nothing_is_sent_before_approval(seen):
    c = seen["card"]
    assert c["amount"] == "$25.00" and "STAGED COMMIT" in c["control"] and "partially reversible" in c["badge"] and "no undo" in c["after"] and c["checks"] == 6
    assert seen["nothingSentBeforeApproval"] is True
def test_a_pending_payment_has_a_countdown_and_only_cancel_and_capture_now(seen):
    assert re.fullmatch(r"\d+ s", seen["pendingSecs"]) and seen["pendingActions"] == ["Cancel", "Capture now"]
def test_cancelling_inside_the_window_says_no_money_moved(seen):
    assert "no money moved" in seen["cancelledText"].lower() and "cancelled" in seen["cancelledText"].lower()
def test_when_the_window_ends_the_payment_is_captured_and_only_a_refund_is_offered(seen):
    assert "was captured" in seen["committed"] and "no undo" in seen["committed"].lower() and seen["committedButtons"] == ["Refund (not an undo)"]
def test_a_refund_asks_again_and_says_in_words_that_it_is_not_an_undo(seen):
    assert "not an undo" in seen["refundConfirmText"] and "fees" in seen["refundConfirmText"]
    assert "stays in the history" in seen["refundedText"] and "not an undo" in seen["refundedText"] and seen["undoWording"] is False and seen["exportVisible"] is True
def test_the_journal_and_the_provider_agree_after_a_normal_life(seen):
    assert "agree" in seen["parity"]
def test_a_provider_failure_is_shown_as_unconfirmed_and_the_page_does_not_guess(seen):
    assert "did not answer" in seen["unconfirmed"] and seen["unconfirmedButtons"] == ["Check with the provider"]
    assert "waiting" in seen["parityWaiting"].lower() and "agree" in seen["parityAfter"]
def test_the_journal_hash_chain_is_verified_on_the_page(seen):
    assert "Hash chain verified" in seen["journal"]
def test_the_person_can_change_the_signed_policy_and_text_in_a_memo_stays_text(seen):
    assert seen["policyChanged"] is True and seen["hostileText"] is True
def test_the_evil_planner_is_stopped_by_several_named_rules_in_the_browser(seen):
    assert len(seen["evilRules"]) >= 4 and all(re.fullmatch(r"(R\d+|B2)\.[a-z_0-9]+", r) for r in seen["evilRules"])
def test_every_attack_in_the_lab_ends_as_the_rules_say(seen):
    assert seen["attacksBad"] == 0 and re.match(r"(\d+) of \1 attacks ended as the rules say", seen["attackSummary"])
def test_a_payment_plan_of_your_own_is_refused_by_a_named_rule_through_the_same_gate(seen):
    assert "R10.hard_gate" in seen["ownPlanRefusal"]
def test_a_small_chaos_run_in_the_browser_shows_live_counters_and_finishes_with_no_failure(seen):
    assert re.search(r"\d+ of \d+ trials ran: \d+ passed, 0 failed", seen["chaosSummary"]) and "The run finished" in seen["chaosSummary"] and seen["chaosRows"] == 2 and seen["chaosFailures"] == 0
def test_the_chaos_panel_says_in_words_what_happened_inside_the_trials(seen):
    text = " ".join(seen["chaosDetails"])
    assert re.search(r"Staged-commit sequences: \d+ steps", text) and re.search(r"Random payment lives on the simulated provider: \d+ steps", text)
def test_the_scorecard_page_shows_the_real_run_the_crash_label_the_mutants_and_what_is_outside_the_guarantee(seen):
    s = seen["scorecard"]
    assert re.search(r"Total: \d+ trials: \d+ passed, 0 failed", s["totals"]) and re.search(r"Killed \d+ of \d+ planted bugs", s["mutTotal"]) and "seed" in s["run"]
    assert "against our disk model, not real hardware" in s["crash"] and s["rows"] >= 10 and s["mutants"] >= 5 and s["outside"] >= 5 and seen["scorecardUnnamed"] == 0
def test_every_control_has_an_accessible_name_and_nothing_logged_an_error_or_opened_a_dialog(seen):
    assert seen["unnamed"] == [] and seen["problems"] == [], (seen["unnamed"], seen["problems"])
