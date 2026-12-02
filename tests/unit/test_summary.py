"""T9: grouped summaries and confirmation thresholds (R11). Written before the code.

R11: when a plan has more than N actions the summary groups counts by action type, risk class and top-level folder; above M actions
execution requires an additional confirmation. R11 does not give N and M: the defaults (10 and 50) are this project's own choice
and are configurable (`SummaryConfig`)."""
import itertools
import os
import sys

import pytest
from hypothesis import given, strategies as st

from bones.actions import RiskBadge, validate_plan
from bones.errors import Rejected
from bones.journal import verify_journal
from bones.summary import ROOT_LABEL, Summary, SummaryConfig, summarize
from tests.crash_world import build_world, make_engine

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux-only guarantee")


def plan_of(*actions):
    return validate_plan({"actions": list(actions)})


def mkdirs(n, prefix="d"):
    return [{"op": "mkdir", "path": f"{prefix}{i}"} for i in range(n)]


MIXED = [
    {"op": "move", "src": "docs/a.txt", "dst": "photos/a.txt"},
    {"op": "move", "src": "docs/b.txt", "dst": "archive/b.txt"},
    {"op": "trash", "path": "photos/p.jpg"},
    {"op": "copy", "src": "docs/a.txt", "dst": "docs/a-copy.txt"},
    {"op": "chmod", "path": "top.txt", "mode": "0600"},
    {"op": "mkdir", "path": "archive"},
]


def test_counts_by_action_type_risk_badge_and_top_level_folder():
    s = summarize(plan_of(*MIXED))
    assert s.total == 6
    assert dict(s.by_op) == {"move": 2, "trash": 1, "copy": 1, "chmod": 1, "mkdir": 1}
    assert dict(s.by_badge) == {"FULLY_REVERSIBLE": 6}
    assert dict(s.by_folder) == {"docs": 3, "photos": 1, ROOT_LABEL: 2}      # grouped by where each action's primary path lives
    assert dict(s.by_control) == {"JOURNAL_UNDO": 6}
    assert s.plan_badge == RiskBadge.FULLY_REVERSIBLE.value


def test_the_counts_are_listed_biggest_first_then_by_name():
    s = summarize(plan_of(*MIXED))
    assert s.by_op[0] == ("move", 2) and [name for name, _ in s.by_op[1:]] == ["chmod", "copy", "mkdir", "trash"]
    assert s.by_folder[0] == ("docs", 3)


def test_the_folders_a_plan_touches_include_destinations():
    s = summarize(plan_of(*MIXED))
    assert s.folders_touched == ("archive", "docs", "photos", ROOT_LABEL)


@pytest.mark.parametrize("path,folder", [
    ("docs/a.txt", "docs"), ("./docs/a.txt", "docs"), ("docs//deep/er/x", "docs"), ("docs/../photos/p.jpg", "photos"),
    ("top.txt", ROOT_LABEL), ("./top.txt", ROOT_LABEL), ("docs/..", ROOT_LABEL), ("a/b/../../c.txt", ROOT_LABEL),
    ("../outside", "(outside the scope)"), ("docs/../../x", "(outside the scope)"), ("/abs/path", "(outside the scope)"),
])
def test_the_top_level_folder_rule(path, folder):
    assert summarize(plan_of({"op": "trash", "path": path})).by_folder == ((folder, 1),)


def test_a_folder_name_that_looks_like_a_prefix_of_another_is_a_different_folder():
    s = summarize(plan_of({"op": "trash", "path": "tree/x"}, {"op": "trash", "path": "tree2/x"}, {"op": "trash", "path": "tree-evil/x"}))
    assert dict(s.by_folder) == {"tree": 1, "tree2": 1, "tree-evil": 1}


def test_grouping_starts_above_n_and_confirmation_above_m():
    config = SummaryConfig(group_above=10, confirm_above=50)
    for n, grouped, confirm in [(1, False, False), (10, False, False), (11, True, False), (50, True, False), (51, True, True)]:
        s = summarize(plan_of(*mkdirs(n)), config)
        assert (s.grouped, s.needs_confirmation) == (grouped, confirm), n


def test_defaults_are_ten_and_fifty():
    assert (SummaryConfig().group_above, SummaryConfig().confirm_above) == (10, 50)


@pytest.mark.parametrize("bad", [dict(group_above=0), dict(group_above=-1), dict(confirm_above=0), dict(group_above=5.5), dict(group_above=True),
                                 dict(group_above=20, confirm_above=10)])
def test_bad_thresholds_are_refused(bad):
    with pytest.raises(ValueError):
        SummaryConfig(**bad)


def test_the_text_lines_state_the_groupings_and_the_threshold_that_applied():
    small = summarize(plan_of(*MIXED))
    assert any("6 actions" in line and "2 move" in line for line in small.lines)
    assert not any("grouped" in line.lower() for line in small.lines)
    big = summarize(plan_of(*mkdirs(60)))
    text = "\n".join(big.lines)
    assert "60 actions" in text and "60 mkdir" in text and "FULLY_REVERSIBLE" in text and "(scope root)" in text
    assert "more than 10" in text and "confirmation" in text and "more than 50" in text


def test_the_text_is_deterministic():
    assert summarize(plan_of(*MIXED)).lines == summarize(plan_of(*MIXED)).lines


def test_a_500_action_plan_is_summarised_quickly_and_completely():
    s = summarize(plan_of(*mkdirs(500)))
    assert s.total == 500 and sum(c for _, c in s.by_op) == 500 and sum(c for _, c in s.by_folder) == 500 and s.needs_confirmation


@given(st.lists(st.tuples(st.sampled_from(["move", "mkdir", "trash", "copy", "chmod"]),
                          st.sampled_from(["a", "b/c", "d/e/f", "./g", "h/../i", "..", "x/../../y"]),
                          st.sampled_from(["a", "b/c", "z"])), min_size=1, max_size=40))
def test_every_grouping_adds_up_to_the_total(items):
    actions = []
    for op, one, two in items:
        actions.append({"move": {"op": "move", "src": one, "dst": two}, "mkdir": {"op": "mkdir", "path": one}, "trash": {"op": "trash", "path": one},
                        "copy": {"op": "copy", "src": one, "dst": two}, "chmod": {"op": "chmod", "path": one, "mode": "0644"}}[op])
    s = summarize(plan_of(*actions))
    assert s.total == len(actions)
    for grouping in (s.by_op, s.by_badge, s.by_folder, s.by_control):
        assert sum(count for _, count in grouping) == s.total


# --- the engine enforces the confirmation threshold ----------------------------------------------------------------------------------

def fresh(tmp_path, **kw):
    build_world(tmp_path)
    return make_engine(tmp_path, **kw)


def test_a_plan_above_the_confirmation_threshold_is_refused_until_confirmed(tmp_path):
    scope, engine = fresh(tmp_path, summary_config=SummaryConfig(group_above=2, confirm_above=3))
    big = {"actions": mkdirs(4)}
    with pytest.raises(Rejected) as excinfo:
        engine.apply(big)
    assert excinfo.value.rule == "R11.confirmation_required" and "4 actions" in excinfo.value.message
    assert verify_journal(str(tmp_path / "state")).count == 0 and not (tmp_path / "tree" / "d0").exists(), "refused before anything changed"
    assert engine.apply(big, confirmed=True).status == "applied"
    assert (tmp_path / "tree" / "d3").is_dir()


def test_a_plan_at_the_threshold_needs_no_confirmation(tmp_path):
    scope, engine = fresh(tmp_path, summary_config=SummaryConfig(group_above=2, confirm_above=3))
    assert engine.apply({"actions": mkdirs(3)}).status == "applied"


def test_confirmation_is_recorded_in_the_journal(tmp_path):
    scope, engine = fresh(tmp_path, summary_config=SummaryConfig(group_above=2, confirm_above=3))
    engine.apply({"actions": mkdirs(4)}, confirmed=True)
    engine.apply({"actions": mkdirs(1, "e")})
    begins = [r for r in verify_journal(str(tmp_path / "state")).records if r.kind == "plan_begin"]
    assert [b.data["confirmed"] for b in begins] == [True, False]


def test_a_rejected_plan_is_reported_as_rejected_not_as_needing_confirmation(tmp_path):
    scope, engine = fresh(tmp_path, summary_config=SummaryConfig(group_above=1, confirm_above=2))
    bad = {"actions": mkdirs(3) + [{"op": "move", "src": "missing", "dst": "x"}]}
    with pytest.raises(Rejected) as excinfo:
        engine.apply(bad)
    assert excinfo.value.rule == "R3.source_missing", "a plan that can never run is not offered for confirmation"


def test_preview_includes_the_summary_and_says_whether_confirmation_is_needed(tmp_path):
    scope, engine = fresh(tmp_path, summary_config=SummaryConfig(group_above=2, confirm_above=3))
    preview = engine.preview({"actions": mkdirs(4)})
    assert preview.ok and isinstance(preview.summary, Summary) and preview.summary.needs_confirmation and preview.summary.grouped
    assert not engine.preview({"actions": mkdirs(1)}).summary.grouped
    assert engine.preview({"actions": [{"op": "shell", "command": "x"}]}).summary is None


def test_undo_never_asks_for_confirmation(tmp_path):
    scope, engine = fresh(tmp_path, summary_config=SummaryConfig(group_above=2, confirm_above=3))
    engine.apply({"actions": mkdirs(4)}, confirmed=True)
    assert engine.undo().fully_restored


def test_the_default_engine_threshold_is_fifty(tmp_path):
    scope, engine = fresh(tmp_path)
    with pytest.raises(Rejected):
        engine.apply({"actions": mkdirs(51)})
    assert engine.apply({"actions": mkdirs(50)}).status == "applied"
