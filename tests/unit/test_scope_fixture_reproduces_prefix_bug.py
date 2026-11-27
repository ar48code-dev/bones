"""Fixture check, no bones code involved (standard library only).

The scope tests are only meaningful if the on-disk layout really triggers the known flaw
(docs/KNOWN_SEED_ISSUES.md #1): a string-prefix scope check accepts a sibling folder that
shares the scope's name prefix. This test runs that flawed algorithm, written out here as
a characterization of the bug, against the layout and asserts that it fails to stop the
escape. It passes today and keeps passing; it is NOT an implementation of anything.
"""
import os
import sys

import pytest

from tests.scope_layout import LOOKALIKE, build_layout

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee (case-sensitive filesystem assumed)")


def flawed_prefix_check(root, rel) -> bool:
    """True = 'inside scope' according to the flawed algorithm."""
    return os.path.realpath(os.path.join(root, rel)).startswith(os.path.realpath(root))


def test_layout_triggers_the_string_prefix_bug(tmp_path):
    layout = build_layout(tmp_path)
    # The flawed check lets these escapes through:
    assert flawed_prefix_check(layout.root, "../tree2/evil") is True
    assert flawed_prefix_check(layout.root, "../tree2/secret.txt") is True
    assert flawed_prefix_check(layout.root, "../tree-evil/x") is True
    # ...while it does catch escapes that share no prefix with the scope root:
    assert flawed_prefix_check(layout.root, "../outside/secret.txt") is False
    assert flawed_prefix_check(layout.root, "link_out/secret.txt") is False
    # The lookalike and case-variant siblings are real, distinct folders on this filesystem:
    assert (tmp_path / LOOKALIKE / "secret.txt").is_file()
    assert (tmp_path / "TREE" / "secret.txt").is_file()
    assert (tmp_path / "tree" / "top.txt").is_file()
    assert os.path.realpath(tmp_path / "TREE") != os.path.realpath(tmp_path / "tree")
