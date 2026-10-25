"""In-loop per-run time budget: a deadline checked before the Jev decision call
and again before browser input, so an over-budget decision never mutates the page.

Mocked clock, mocked browser, mocked model. No network, no paid call. The
deadline-vs-input cases live in test_time_budget_input_guard.py.
"""

import json
import subprocess

import pytest
from conftest import FakeProc
from drive_harness import GOAL, URL, _choose, _drive

from jev_driver import cli
from jev_driver import drive_agent as loop
from jev_driver.discover import Discovery
from plugin import handler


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

    clock.advance(600)  # slow lease/navigation work before the first decision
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


class _LoopAgent:
    """Agent double that records constructor kwargs and stops after one tick."""

    def __init__(self, url, goal, screenshots=False, debug=False, **kwargs):
        self.kwargs = kwargs
        self.closed = False
        self.state = {
            "browser": None,
            "goal": goal,
            "page": {"url": URL, "title": "Widgets", "text": "the widget list", "fingerprint": "fp"},
            "decision": None,
            "history": [],
            "status": "ready",
            "decisions": [],
            "text_calls": [],
            "elapsed_ms": 3,
            "started_at": None,
        }

    def snapshot(self):
        return {key: value for key, value in self.state.items() if key != "browser"}

    def command(self, name, body=None):
        if name == "tick":
            self.state["status"] = "blocked"
        return self.snapshot()

    def close(self):
        self.closed = True


@pytest.fixture
def run_cli(monkeypatch, capsys):
    """cli.main with no browser and no model; returns (exit code, printed JSON rows)."""

    def run(argv, agent_cls=_LoopAgent):
        monkeypatch.setattr(
            cli,
            "discover",
            lambda **kw: Discovery("ws://127.0.0.1:1/x", "http://127.0.0.1:1", "explicit"),
        )
        monkeypatch.setattr(cli, "connect", lambda url: None)
        monkeypatch.setattr(cli, "set_lease", lambda **kw: None)
        monkeypatch.setattr(cli, "find_continuable_page", lambda: (None, None))
        monkeypatch.setattr(cli, "DriveAgent", agent_cls)
        code = cli.main(["--goal", GOAL, "--url", URL, *argv])
        rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        return code, rows

    return run


def test_the_flag_is_optional():
    assert cli.parse_args(["--goal", GOAL]).time_budget_s is None
    assert cli.parse_args(["--goal", GOAL, "--time-budget-s", "45"]).time_budget_s == 45


def test_the_flag_reaches_the_agent_only_when_passed(run_cli):
    built = []

    class Recorder(_LoopAgent):
        def __init__(self, *args, **kwargs):
            built.append(kwargs)
            super().__init__(*args, **{k: v for k, v in kwargs.items() if k != "time_budget_s"})

    run_cli(["--time-budget-s", "45"], Recorder)
    assert built[-1]["time_budget_s"] == 45

    run_cli([], Recorder)
    assert "time_budget_s" not in built[-1]  # off means the agent is built exactly as before


@pytest.mark.parametrize("value", ["0", "901", "-5"])
def test_out_of_range_flag_is_rejected_before_any_browser(value, monkeypatch, capsys):
    def boom(**kwargs):
        raise AssertionError("must not open or attach to a browser")

    monkeypatch.setattr(cli, "discover", boom)
    code = cli.main(["--goal", GOAL, "--time-budget-s", value])
    assert code == 1
    assert json.loads(capsys.readouterr().err.strip()) == {
        "status": "blocked",
        "error": "--time-budget-s must be 1..900",
    }


def test_inner_budget_stop_reports_stopped_reason_time_budget(clock, browsers, monkeypatch, capsys):
    """End to end: the deadline stop travels the existing plumbing untouched."""
    monkeypatch.setattr(loop, "choose", _choose(clock, advance_s=30))
    monkeypatch.setattr(
        cli,
        "discover",
        lambda **kw: Discovery("ws://127.0.0.1:1/x", "http://127.0.0.1:1", "explicit"),
    )
    monkeypatch.setattr(cli, "connect", lambda url: None)
    monkeypatch.setattr(cli, "set_lease", lambda **kw: None)
    monkeypatch.setattr(cli, "find_continuable_page", lambda: (None, None))

    code = cli.main(["--goal", GOAL, "--url", URL, "--time-budget-s", "5"])
    rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
    tick = rows[-1]

    assert code == 1
    assert tick["status"] == "blocked"
    assert tick["reason"] == "time_budget"
    assert tick["error"] == "timeout"  # what the existing taxonomy reads as time_budget
    assert "time budget" in tick["why"]
    assert browsers[0].acts == []

    result = handler.compact_result(rows, code)
    assert result["stopped_reason"] == "time_budget"
    assert result["status"] == "blocked"
    assert result["success"] is False
    assert result["reason"] == "time_budget"
    assert browsers[0].acts == []


@pytest.fixture
def spawn(home):
    """A fake driver home plus a popen that records argv instead of spawning."""
    calls = []

    def popen(argv, **kwargs):
        calls.append(argv)
        return FakeProc(stdout=json.dumps({"status": "done", "url": "x"}))

    return calls, popen


def test_the_budget_is_forwarded_to_the_cli(spawn):
    calls, popen = spawn

    handler.run_drive({"goal": GOAL}, popen=popen)
    assert "--time-budget-s" not in calls[-1]  # absent means no inner deadline

    handler.run_drive({"goal": GOAL, "time_budget_s": 45}, popen=popen)
    argv = calls[-1]
    assert argv[argv.index("--time-budget-s") + 1] == "45"
    # The outer kill stays a separate knob.
    assert "--timeout-s" not in argv

    # Integral floats accepted, same as max_steps (cross-adapter JSON parity).
    handler.run_drive({"goal": GOAL, "time_budget_s": 45.0}, popen=popen)
    argv = calls[-1]
    assert argv[argv.index("--time-budget-s") + 1] == "45"


@pytest.mark.parametrize("bad", [0, 901, -3, 1.5, True, "45"])
def test_a_bad_budget_is_rejected_before_the_spawn(spawn, bad):
    calls, popen = spawn
    out = handler.run_drive({"goal": GOAL, "time_budget_s": bad}, popen=popen)
    assert calls == []
    assert out["error"] == "time_budget_s must be an integer 1..900; no action executed."
    assert out["stopped_reason"] == "error"
    assert out["success"] is False


def test_the_caps_are_the_same_in_python_and_across_layers():
    assert handler.TIME_BUDGET_CAP == cli.TIME_BUDGET_CAP == handler.TIMEOUT_CAP == 900


def test_timeout_s_still_kills_the_subprocess(spawn):
    """The inner deadline is additive: the outer kill is unchanged."""
    calls, popen = spawn
    kills = []

    class TimingOut(FakeProc):
        def communicate(self, timeout=None):
            raise subprocess.TimeoutExpired(cmd="drive", timeout=timeout)

    out = handler.run_drive(
        {"goal": GOAL, "timeout_s": 1, "time_budget_s": 300},
        popen=lambda argv, **kw: TimingOut(),
        kill_group=lambda proc: kills.append(proc),
    )
    assert out["error"] == "timeout"
    assert out["stopped_reason"] == "time_budget"
    assert len(kills) == 1

