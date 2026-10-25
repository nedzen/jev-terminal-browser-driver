"""Label recovery: which control a stale decision was about.

A retry needs a name to search the fresh page for. The request's own criteria are
the primary source; the observed page is the fallback for clicks only, because the
fill path spends a paid text-helper call on the label it recovers. These tests pin
that boundary. The probe telemetry lives in test_geometry_probe.py.
"""

from pathlib import Path

from frozen_pages import NO_CRITERIA, OBSERVED, WITH_CRITERIA

from jev_driver.drive_agent import DriveAgent

# --------------------------------------------------------------------------
# 5. The label fix
# --------------------------------------------------------------------------


def _agent():

    agent = DriveAgent.__new__(DriveAgent)
    agent.state = {"goal": "Click Learn more", "page": {"actions": []}, "history": []}
    return agent


def test_criteria_still_win_when_they_carry_an_entry():
    """The request's own criteria are the primary source and are unchanged."""
    assert _agent()._decision_label(WITH_CRITERIA, OBSERVED) == "Learn more"


def test_a_missing_criteria_entry_falls_back_to_the_observed_page():
    """The `label: "1"` in the log: criteria carried no entry, so the retry path
    had nothing to click by and fell through to the target key."""
    assert _agent()._decision_label(NO_CRITERIA, OBSERVED) == "Learn more"


def test_no_label_anywhere_is_an_empty_string_not_the_target_key():
    """A caller must be able to decline. Handing back `"1"` makes "I cannot name
    this control" indistinguishable from "this control is called 1"."""
    assert _agent()._decision_label(NO_CRITERIA, {"actions": []}) == ""
    assert _agent()._decision_label(NO_CRITERIA, None) == ""


def test_the_fallback_is_not_used_for_a_fill_retry():
    """That path spends a paid text-helper call on the label it recovers, so
    widening what counts as recoverable there would buy new calls, not new clicks.
    This is the scope boundary, and it is load-bearing."""

    agent = DriveAgent.__new__(DriveAgent)
    agent.state = {
        "goal": "Type husqvarna",
        "page": OBSERVED,
        "history": [],
        "browser": None,
    }
    assert agent._retry_fill(NO_CRITERIA) is None


def test_the_stale_log_line_writes_the_label_and_the_target_separately():
    """The `label: "1"` line in the run log. It read as a control called "1", so
    the target key now travels in its own field and the label is the label or
    nothing. Asserted against the source because the line is written inline in a
    branch that needs a live StalePage to reach."""

    import jev_driver.drive_agent as module

    source = Path(module.__file__).read_text()
    assert '"label": self._decision_label(decision, self.state.get("page")) or None,' in source
    # The bare target key must not be reachable as a label anywhere.
    assert "or decision.get(\"target\")," not in source
    assert '"target": decision.get("target"),' in source


def test_the_fill_retry_reads_criteria_without_the_observed_page():
    """The scope boundary, pinned at the call: `_retry_fill` asks for the label
    with no page, so the observed-page fallback cannot reach it."""

    import jev_driver.drive_agent as module

    source = Path(module.__file__).read_text()
    body = source.split("def _retry_fill")[1].split("def _retry_click")[0]
    assert "self._decision_label(decision)" in body
    assert 'self._decision_label(decision, state.get("page"))' not in body

