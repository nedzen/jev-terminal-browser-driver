"""In-loop per-run time budget: a deadline checked before the Jev decision call
and again before browser input, so an over-budget decision never mutates the page.

Mocked clock, mocked browser, mocked model. No network, no paid call. The
deadline-vs-input cases live in test_time_budget_input_guard.py.
"""

import json

from drive_harness import _drive

from jev_driver import drive_agent as loop


def test_expired_before_the_decision_spends_no_model_call(clock, browsers, monkeypatch, tmp_path):
    agent, browser = _drive(monkeypatch, clock, browsers, time_budget_s=10)

    agent.command("tick")  # one decision well inside the budget
    clock.advance(20)  # the run now sits past its 10s deadline
    snap = agent.command("tick")  # must stop before a second model call

    assert len(loop.choose.calls) == 1
    assert len(browser.acts) == 1  # only the first, in-budget action ran
    assert snap["status"] == "blocked"
    assert snap["stop_reason"] == "time_budget"
    assert snap["decision"] is None
    assert len(snap["history"]) == 1  # the one in-budget action, and nothing after it
    events = [json.loads(line) for line in (tmp_path / "run-log" / "drive.jsonl").read_text().splitlines()]
    assert events[-1]["reason"] == "time_budget"
    assert "time budget" in events[-1]["why"]


def test_decision_that_outlived_the_deadline_is_discarded(clock, browsers, monkeypatch):
    # A model call slower than the whole budget: it returns, and it is dropped.
    agent, browser = _drive(monkeypatch, clock, browsers, time_budget_s=10, advance_s=30)
    before = agent.state["page"]["fingerprint"]

    snap = agent.command("tick")

    assert len(loop.choose.calls) == 1  # the call was spent...
    assert browser.acts == []  # ...and never executed
    assert snap["status"] == "blocked"
    assert snap["stop_reason"] == "time_budget"
    assert snap["decision"] is None  # discarded, not left pending for the next tick
    assert snap["history"] == []  # nothing ran, so nothing was recorded as run
    assert len(snap["decisions"]) == 1  # the paid call stays in the audit trail
    assert agent.state["page"]["fingerprint"] == before  # the page was never mutated


def test_the_clock_starts_at_the_first_decision_not_at_tab_creation(clock, browsers, monkeypatch):
    agent, browser = _drive(monkeypatch, clock, browsers, time_budget_s=10)
    assert agent._budget_deadline is None  # opening the tab spends none of it

    clock.advance(600)  # slow navigation work before the first decision
    snap = agent.command("tick")

    assert agent._budget_deadline == clock.now + 10  # armed at the decision, in full
    assert agent._budget_deadline == 1610.0  # 1000 + 600 spent before it, + the full 10
    assert len(browser.acts) == 1
    assert snap["status"] == "ready"
    assert snap.get("stop_reason") is None


def test_without_a_budget_the_loop_is_unchanged(clock, browsers, monkeypatch):
    # Every model call is an hour; without a budget that must not matter.
    agent, browser = _drive(monkeypatch, clock, browsers, advance_s=3600)
    assert agent.time_budget_s is None

    snaps = [agent.command("tick") for _ in range(3)]

    assert len(loop.choose.calls) == 3
    assert len(browser.acts) == 3
    assert agent._budget_deadline is None  # the deadline was never armed
    assert snaps[-1]["status"] == "ready"
    assert snaps[-1].get("stop_reason") is None


def test_a_zero_budget_is_no_budget(clock, browsers, monkeypatch):
    """Only 1..900 is a budget; 0 and None both mean off (the CLI rejects 0)."""
    agent, browser = _drive(monkeypatch, clock, browsers, time_budget_s=0, advance_s=3600)
    agent.command("tick")
    assert agent._budget_deadline is None
    assert len(browser.acts) == 1
    assert agent.state["status"] == "ready"
