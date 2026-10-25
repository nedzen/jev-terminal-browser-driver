"""DriveAgent test harness: the model doubles and the one-tick runner.

The `clock` and `browsers` fixtures live in conftest.py so every module can use
them without an import that shadows the fixture argument.
"""

from conftest import DEFAULT_FAKE_ACTION

from jev_driver import drive_agent
from jev_driver import drive_agent as loop

URL = "https://example.test/widget"
GOAL = "Open the widget panel"

ACTION = dict(DEFAULT_FAKE_ACTION)


def _decision(action_id="e1"):
    return {
        "choice": action_id,
        "operation": "CLICK",
        "target": "1",
        "confidence": 0.9,
        "probabilities": {action_id: 0.9},
        "operation_probabilities": {"CLICK": 0.9},
        "target_probabilities": {"1": 0.9},
        "latency_ms": 12,
        "usage": {"input_tokens": 5, "output_tokens": 1, "cost": 0.0001},
    }


def _choose(clock, *, advance_s=0.0):
    """A model double that counts calls and can burn clock like a slow provider."""
    calls = []

    def choose(page, goal, history):
        calls.append({"goal": goal, "step": len(history)})
        if advance_s:
            clock.advance(advance_s)
        return _decision()

    choose.calls = calls
    return choose


def _drive(monkeypatch, clock, browsers, *, time_budget_s=None, advance_s=0.0):
    monkeypatch.setattr(loop, "choose", _choose(clock, advance_s=advance_s))
    agent = drive_agent.DriveAgent(URL, GOAL, time_budget_s=time_budget_s)
    return agent, browsers[0]
