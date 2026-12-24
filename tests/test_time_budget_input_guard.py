"""A spent clock may discard input, never a decision that performs none.

The deadline mechanics and the flag plumbing live in test_time_budget.py. These are
the cases where the clock runs out mid-tick: a DONE or BLOCKED that performs no
input still finishes, and a click or type never lands after the deadline.
"""

import json

from conftest import FakeBrowser
from drive_harness import ACTION, GOAL, URL, _drive

from jev_driver import drive_agent
from jev_driver import drive_agent as loop
from jev_driver.browser import StalePage
from jev_driver.probe import fingerprint

# --------------------------------------------------------------------------------------
# A spent clock may discard input, never a decision that performs none.


def _events(tmp_path):
    """Every record this test's run log holds."""
    path = tmp_path / "run-log" / "drive.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def _stops(tmp_path):
    """Only the records that report the inner deadline, whatever else was logged."""
    return [row for row in _events(tmp_path) if row.get("reason") == "time_budget"]


def _terminal(choice, operation):
    """A decision that settles the run instead of touching the page."""
    return {
        "choice": choice,
        "operation": operation,
        "target": None,
        "confidence": 0.9,
        "probabilities": {choice: 0.9},
        "operation_probabilities": {operation: 0.9},
        "target_probabilities": {},
        "latency_ms": 12,
        "usage": {"input_tokens": 5, "output_tokens": 1, "cost": 0.0001},
    }


def _labelled(action_id, operation, label, target="1"):
    """A decision whose target criteria name the label, so the retry paths can find it."""
    criteria = {target: f"[0.9] {label}"}
    return {
        "choice": action_id,
        "operation": operation,
        "target": target,
        "confidence": 0.9,
        "probabilities": {action_id: 0.9},
        "operation_probabilities": {operation: 0.9},
        "target_probabilities": {target: 0.9},
        "latency_ms": 12,
        "usage": {"input_tokens": 5, "output_tokens": 1, "cost": 0.0001},
        "request": {"questions": {operation.lower() + "_target": {"criteria": criteria}}},
    }


def _answering(clock, decision, *, advance_s=0.0):
    """A model double that hands back one fixed decision and can burn clock doing it."""
    calls = []

    def choose(page, goal, history):
        calls.append({"goal": goal, "step": len(history)})
        if advance_s:
            clock.advance(advance_s)
        return dict(decision)

    choose.calls = calls
    return choose


def _install(monkeypatch, browser):
    """Point the loop's Browser at exactly this double, and hand it back."""
    monkeypatch.setattr(loop, "Browser", lambda url: browser)
    return browser


class _ProseBrowser(FakeBrowser):
    """Enough visible prose that _look_further reads the page as loaded, not still drawing."""

    def _page(self):
        page = super()._page()
        page["text"] = "The widget list is here with the panel control at the top of the page. " * 3
        page["fingerprint"] = fingerprint(page)
        return page


class _StaleOnActBrowser(FakeBrowser):
    """The first act finds the page moved under it, and burns the rest of the clock finding out.

    `attempts` counts every act call, `acts` only the ones that landed. A stale raise never
    appends to `acts`, so `acts == []` proves nothing was clicked or typed.
    """

    ACTIONS = [ACTION]

    def __init__(self, url, clock, spend_s):
        super().__init__(url)
        self.clock = clock
        self.spend_s = spend_s
        self.attempts = []
        self.stale_left = 1

    def _page(self):
        page = super()._page()
        page["actions"] = [dict(item) for item in self.ACTIONS]
        page["fingerprint"] = fingerprint(page)
        return page

    def act(self, action, page, text=None, **kw):
        self.attempts.append({"id": action.get("id"), "kind": action.get("kind")})
        if self.stale_left:
            self.stale_left -= 1
            self.clock.advance(self.spend_s)
            raise StalePage("Page changed since the decision. Choose again.")
        super().act(action, page, text=text)


FILL_ACTION = {"id": "f1", "kind": "fill", "label": "Your name", "role": "textbox", "value": "", "node": 9}


class _StaleFillBrowser(_StaleOnActBrowser):
    ACTIONS = [FILL_ACTION]


def test_a_done_that_crossed_the_deadline_still_finishes(clock, browsers, monkeypatch):
    """DONE performs no input, so a spent clock may not turn a free finish into a failure."""
    done = _answering(clock, _terminal("DONE", "DONE"), advance_s=30)
    monkeypatch.setattr(loop, "choose", done)
    agent = drive_agent.DriveAgent(URL, GOAL, time_budget_s=10)
    browser = browsers[0]

    snap = agent.command("tick")

    assert len(done.calls) == 1  # the model call was spent...
    assert browser.acts == []  # ...and DONE clicked and typed nothing, deadline or not
    assert snap["status"] == "done"  # honoured, not discarded into a blocked stop
    assert snap.get("stop_reason") is None
    assert snap["plan_index"] == 1  # the run really finished rather than stalling


def test_a_blocked_that_crossed_the_deadline_is_the_models_stop_not_the_budgets(clock, monkeypatch, tmp_path):
    blocked = _answering(clock, _terminal("BLOCKED", "BLOCKED"), advance_s=30)
    monkeypatch.setattr(loop, "choose", blocked)
    browser = _install(monkeypatch, _ProseBrowser(URL))
    agent = drive_agent.DriveAgent(URL, GOAL, time_budget_s=10)

    snap = agent.command("tick")

    assert len(blocked.calls) == 1
    assert browser.acts == []
    assert snap["status"] == "blocked"
    # The state carries the reason; the snapshot does not, because the base loop snapshots
    # before this subclass annotates the stop.
    assert agent.state["stop_reason"] == "model_blocked"  # the model's own stop, not the clock's
    assert _stops(tmp_path) == []  # and the deadline was never reported as the reason


def test_a_decision_whose_fields_disagree_is_read_as_input(clock, browsers, monkeypatch):
    """`choice` is what the base loop acts on, so it alone decides which reading is safe."""
    conflicting = _labelled("e1", "CLICK", "Open Widget")
    conflicting["operation"] = "DONE"  # claims to settle the run, but names an element
    monkeypatch.setattr(loop, "choose", _answering(clock, conflicting, advance_s=30))
    agent = drive_agent.DriveAgent(URL, GOAL, time_budget_s=10)
    browser = browsers[0]

    snap = agent.command("tick")

    assert browser.acts == []  # discarded, because discarding cannot click
    assert snap["status"] == "blocked"
    assert snap["stop_reason"] == "time_budget"


def test_one_tick_reports_the_budget_stop_exactly_once(clock, browsers, monkeypatch, tmp_path):
    """predict refuses the model call, then the tick's act finds the same clock spent."""
    agent, _browser = _drive(monkeypatch, clock, browsers, time_budget_s=10)
    agent.command("tick")  # one decision well inside the budget
    clock.advance(20)

    snap = agent.command("tick")  # the tick that runs out

    assert len(_stops(tmp_path)) == 1  # one event, not one per branch that noticed
    assert snap["status"] == "blocked"
    assert snap["stop_reason"] == "time_budget"
    assert len(loop.choose.calls) == 1  # and still no second model call


def test_a_retry_click_does_not_land_after_the_deadline(clock, monkeypatch):
    """The stale-retry loop checks the clock before its click, not only at act entry."""
    browser = _install(monkeypatch, _StaleOnActBrowser(URL, clock, spend_s=30))
    click = _answering(clock, _labelled("e1", "CLICK", "Open Widget"))
    monkeypatch.setattr(loop, "choose", click)
    agent = drive_agent.DriveAgent(URL, GOAL, time_budget_s=10)

    snap = agent.command("tick")

    assert len(click.calls) == 1
    assert len(browser.attempts) == 1  # only the stale one; the retry never reached act
    assert browser.acts == []  # so the label was never clicked
    assert snap["status"] == "blocked"
    assert snap["stop_reason"] == "time_budget"
    assert snap["decision"] is None  # the retry was discarded, not left pending
    assert snap["history"] == []  # nothing landed, so nothing is recorded as run


def test_a_retry_fill_does_not_type_after_the_deadline(clock, monkeypatch):
    """Same guard on the fill path: no keystrokes after the deadline either."""
    helper = {"model": "test", "latency_ms": 1}
    monkeypatch.setattr(loop, "field_text", lambda context: ("hello", helper))
    monkeypatch.setattr(drive_agent, "field_text", lambda context: ("hello", helper))
    browser = _install(monkeypatch, _StaleFillBrowser(URL, clock, spend_s=30))
    fill = _answering(clock, _labelled("f1", "TYPE_TEXT", "Your name"))
    monkeypatch.setattr(loop, "choose", fill)
    agent = drive_agent.DriveAgent(URL, GOAL, time_budget_s=10)

    snap = agent.command("tick")

    assert len(fill.calls) == 1
    assert len(browser.attempts) == 1
    assert browser.acts == []  # the field was never typed into
    assert snap["status"] == "blocked"
    assert snap["stop_reason"] == "time_budget"
    assert snap["history"] == []


def test_a_retry_inside_the_budget_still_clicks(clock, monkeypatch):
    """The guard costs nothing while there is budget left: the retry lands as before."""
    browser = _install(monkeypatch, _StaleOnActBrowser(URL, clock, spend_s=2))
    click = _answering(clock, _labelled("e1", "CLICK", "Open Widget"))
    monkeypatch.setattr(loop, "choose", click)
    agent = drive_agent.DriveAgent(URL, GOAL, time_budget_s=10)

    snap = agent.command("tick")

    assert len(browser.attempts) == 2  # the stale one and the retry that answered it
    assert [row["label"] for row in browser.acts] == ["Open Widget"]
    assert snap["status"] == "ready"
    assert snap.get("stop_reason") is None
    assert [row["kind"] for row in snap["history"]] == ["click"]


def test_the_stop_is_logged_once_across_ticks_not_reset_by_a_later_one(clock, browsers, monkeypatch, tmp_path):
    """A driver that keeps ticking a stopped run still reports the deadline once."""
    agent, _browser = _drive(monkeypatch, clock, browsers, time_budget_s=10)
    agent.command("tick")
    clock.advance(20)

    agent.command("tick")
    agent.command("tick")  # a driver that ignores the stop and asks again
    agent.command("tick")

    assert len(_stops(tmp_path)) == 1
