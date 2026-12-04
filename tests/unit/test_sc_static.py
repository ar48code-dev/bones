"""Second Chance (B10): the front end's files, checked as text. The Content-Security-Policy the server sends allows no inline script and no inline style, so the page
must have none. File names and everything else that comes from the server are DATA: the script may only put them on the page as text. The page must
show the hosted-sandbox badge, teach the five steps, say what is real and what is not, and be usable by keyboard and screen reader. The real
browser run is in tests/e2e/test_sc_browser.py."""
import os
import re
import subprocess
import shutil
import pytest
from fastapi.testclient import TestClient
REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STATIC = os.path.join(REPO, "apps", "second_chance", "static")
def read(name):
    with open(os.path.join(STATIC, name), encoding="utf-8") as handle:
        return handle.read()
HTML, JS, CSS = read("index.html"), read("app.js"), read("style.css")
def test_the_page_has_no_inline_script_no_inline_style_and_no_event_attributes():
    assert not re.search(r"<script(?![^>]*\bsrc=)[^>]*>", HTML) and not re.search(r"<style", HTML, re.I)
    assert not re.search(r"\sstyle\s*=", HTML, re.I) and not re.search(r"\son[a-z]+\s*=", HTML, re.I)
    assert not re.search(r"javascript:", HTML + JS, re.I)
def test_the_page_makes_no_request_to_another_site():
    for text in (HTML, JS, CSS):
        assert not re.search(r"(?:https?:)?//(?!www\.w3\.org)[a-z0-9.-]+\.[a-z]{2,}", re.sub(r"<!--.*?-->", "", text, flags=re.S).replace("http://www.w3.org/2000/svg", "")), "an external address"
    assert "@import" not in CSS and "url(http" not in CSS
def test_the_script_never_turns_text_into_markup():
    for banned in ("innerHTML", "outerHTML", "insertAdjacentHTML", "document.write", "eval(", "new Function", "setTimeout(\"", "setInterval(\"", "srcdoc"):
        assert banned not in JS, banned
def test_the_script_uses_strict_mode_and_sends_the_csrf_header_on_every_change():
    assert JS.lstrip().startswith('"use strict"') and "X-CSRF-Token" in JS and 'credentials: "same-origin"' in JS
def test_the_script_is_valid_javascript():
    if not shutil.which("node"):
        pytest.fail("node is needed to syntax-check the front end (it is also needed by the browser test)")
    p = subprocess.run(["node", "--check", os.path.join(STATIC, "app.js")], capture_output=True, text=True, timeout=30)
    assert p.returncode == 0, p.stderr
def test_the_simulated_provider_badge_is_always_in_the_page_header_and_no_text_claims_real_money_moved():
    assert re.search(r'<header.*?Simulated provider.*?</header>', HTML, re.S) and 'id="sim-badge"' in HTML
    visible = re.sub(r"<script.*?</script>|<!--.*?-->", "", HTML, flags=re.S).lower() + JS.lower()
    for banned in ("real money", "your bank", "your card", "money has been sent", "payment sent to", "you paid", "charged"):
        for hit in re.finditer(re.escape(banned), visible):
            context = visible[max(0, hit.start() - 40):hit.end() + 20]
            assert "no " in context or "not " in context or "never" in context or "nothing" in context, (banned, context)
def test_the_welcome_teaches_the_five_steps_says_what_is_simulated_and_never_calls_a_refund_an_undo():
    for word in ("Plan", "Policy", "Approve", "Window", "Capture"):
        assert re.search(rf"<strong>\d\. {word}\.", HTML), word
    for phrase in ("Simulated:", "Real:", "Not AI:", "Only you can approve", "no undo, only a refund"):
        assert phrase in HTML, phrase
    assert "Refund (not an undo)" in JS and "not an undo" in JS.lower() and "undo this" not in (HTML + JS).lower()
def test_the_page_has_the_landmarks_and_names_a_screen_reader_needs():
    assert '<html lang="en">' in HTML and "<title>" in HTML and 'name="viewport"' in HTML
    assert '<main id="main"' in HTML and 'class="skip" href="#main"' in HTML and 'role="status" aria-live="polite"' in HTML and 'role="alert"' in HTML
    for field in ("goal", "pol-per", "pol-day", "pol-payees", "chaos-op", "chaos-kind"):
        assert f'for="{field}"' in HTML, field
    ids = set(re.findall(r'\sid="([^"]+)"', HTML))
    assert len(ids) == len(re.findall(r'\sid="([^"]+)"', HTML)), "duplicate ids"
    for ref in re.findall(r'aria-labelledby="([^"]+)"', HTML) + re.findall(r'\sfor="([^"]+)"', HTML):
        assert ref in ids, ref
    for button in re.findall(r"<button\b[^>]*>(.*?)</button>", HTML, re.S):
        assert re.sub(r"<[^>]+>", "", button).strip() or "aria-label" in button
def test_every_script_target_id_exists_in_the_page():
    ids = set(re.findall(r'\sid="([^"]+)"', HTML))
    used = set(re.findall(r'\$\("([^"]+)"\)', JS))
    assert used <= ids, sorted(used - ids)
def test_the_css_shows_keyboard_focus_respects_reduced_motion_and_hides_with_the_hidden_attribute():
    assert ":focus-visible" in CSS and "prefers-reduced-motion:reduce" in CSS and "[hidden]{display:none" in CSS
def test_text_and_background_colours_have_enough_contrast():
    def lum(hexv):
        r, g, b = (int(hexv[i:i + 2], 16) / 255 for i in (1, 3, 5))
        f = lambda c: c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4
        return 0.2126 * f(r) + 0.7152 * f(g) + 0.0722 * f(b)
    def ratio(a, b):
        la, lb = sorted((lum(a), lum(b)), reverse=True)
        return (la + 0.05) / (lb + 0.05)
    var = dict(re.findall(r"--([a-z0-9-]+):(#[0-9a-fA-F]{6})", CSS))
    for fg in ("bone", "ash", "dim", "ember", "amber", "blood", "moss"):
        for bg in ("ink", "ink-2"):
            assert ratio(var[fg], var[bg]) >= 4.5, (fg, bg, round(ratio(var[fg], var[bg]), 2))
    assert ratio("#160a04", var["ember"]) >= 4.5                       # the dark text on the orange primary button
def test_the_server_serves_the_page_with_the_policy_and_the_script_with_a_javascript_type(tmp_path):
    from apps.second_chance.server import create_app
    from apps.second_chance.service import SCConfig, SecondChanceService
    service = SecondChanceService(SCConfig(base_dir=str(tmp_path / "o")))
    client = TestClient(create_app(service, allowed_origins=["http://testserver"], agent_token="a" * 40), base_url="http://testserver")
    try:
        page = client.get("/")
        assert page.status_code == 200 and "Simulated provider" in page.text and "default-src 'self'" in page.headers["content-security-policy"]
        js = client.get("/app.js")
        assert js.status_code == 200 and "javascript" in js.headers["content-type"]
        assert client.get("/style.css").status_code == 200 and client.get("/../server.py").status_code in (404, 400)
        assert client.get("/service.py").status_code == 404                  # only the static folder is served, never the Python files
    finally:
        client.close()
        service.close()
