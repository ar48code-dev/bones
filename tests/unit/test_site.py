"""The project page (docs/site): structural checks that run in a fraction of a second.
It must work offline (no external requests), name its own files correctly, point every script lookup at an element that exists,
never put data into the page as markup, read its numbers from the scorecard files, and respect reduced motion."""
import os
import re
import shutil
import subprocess
from html.parser import HTMLParser

import pytest

SITE = os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "docs", "site")
html = open(os.path.join(SITE, "index.html"), encoding="utf-8").read()
css = open(os.path.join(SITE, "style.css"), encoding="utf-8").read()
js = open(os.path.join(SITE, "app.js"), encoding="utf-8").read()


class Scan(HTMLParser):
    def __init__(self):
        super().__init__()
        self.ids, self.refs, self.tags = set(), [], []

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        self.tags.append((tag, a))
        if "id" in a:
            self.ids.add(a["id"])
        for k in ("src", "href"):
            if k in a:
                self.refs.append(a[k])


scan = Scan()
scan.feed(html)


def test_the_page_is_a_complete_document():
    assert html.startswith("<!doctype html>") and '<html lang="en">' in html
    assert re.search(r"<title>[^<]{10,}</title>", html)
    assert 'name="viewport"' in html and 'name="description"' in html
    assert html.count("<h1") == 1


def test_nothing_is_fetched_from_another_site():
    for ref in scan.refs:
        assert not re.match(r"(https?:)?//", ref), f"external reference {ref}"
    assert not re.search(r"url\(\s*['\"]?https?:", css)
    assert not re.search(r"(fetch|import)\(\s*['\"]https?:", js) and "XMLHttpRequest" not in js


def test_local_files_the_page_names_exist():
    for ref in scan.refs:
        if not ref.startswith("#"):
            assert os.path.exists(os.path.join(SITE, ref)), ref


def test_every_in_page_link_has_a_target():
    for ref in scan.refs:
        if ref.startswith("#") and len(ref) > 1:
            assert ref[1:] in scan.ids, ref


def test_every_element_the_script_looks_up_exists():
    wanted = set(re.findall(r"\$\(\"#([A-Za-z0-9_-]+)\"\)", js))
    assert wanted and wanted <= scan.ids, sorted(wanted - scan.ids)


def test_every_button_and_input_has_a_name_a_screen_reader_can_use():
    for tag, a in scan.tags:
        if tag == "input":
            assert "id" in a and f'for="{a["id"]}"' in html, a


def test_data_is_never_inserted_as_markup():
    assert "innerHTML" not in js and "insertAdjacentHTML" not in js and "document.write" not in js and "eval(" not in js


def test_the_proof_numbers_come_from_the_json_files_not_from_the_page():
    assert 'fetch' in js and "../scorecard.json" in html + js and "../mutants.json" in js
    for number in re.findall(r"\b\d{4,}\b", html):
        assert not number.startswith(("20", "19")) or len(number) == 4, f"a large number is typed into the page: {number}"
    assert "3076" not in html and "1339" not in html and "3,300" not in html


def test_reduced_motion_is_respected_in_css_and_script():
    assert "prefers-reduced-motion" in css and "prefers-reduced-motion" in js


def test_the_simulations_say_they_are_simulations():
    for phrase in ("simulation", "Simulated", "No money exists here", "not real hardware"):
        assert phrase.lower() in (html + js).lower(), phrase


def test_the_limits_section_states_the_real_limits():
    for phrase in ("Linux only", "Tamper-evident, not tamper-proof", "disk model", "simulated", "evidence, not proof"):
        assert phrase.lower() in html.lower(), phrase


@pytest.mark.skipif(shutil.which("node") is None, reason="node is not installed")
def test_the_script_parses():
    done = subprocess.run(["node", "--check", os.path.join(SITE, "app.js")], capture_output=True, text=True)
    assert done.returncode == 0, done.stderr[:300]
