"""deny_names: the denylist, from flag to the action space.

No Hermes, no browser, no paid call.
"""

import json
from unittest.mock import Mock

import pytest

from jev_driver import cli, model


def page():
    """One denied control, one denied element, and two that must survive."""
    return {
        "url": "https://example.test/post/1",
        "title": "Post",
        "text": "Post body",
        "scroll": {"y": 0},
        "actions": [
            {"id": "e1", "kind": "click", "label": "Follow Ada", "role": "button", "value": "", "node": 10},
            {"id": "e2", "kind": "click", "label": "Save draft", "role": "button", "value": "", "node": 20},
            {"id": "e3", "kind": "fill", "label": "Note", "role": "textbox", "value": "", "node": 30},
            {"id": "scroll_down", "kind": "scroll", "label": "Scroll down", "delta": 560},
            {"id": "wait", "kind": "wait", "label": "Wait for the page to update"},
        ],
    }


@pytest.fixture(autouse=True)
def no_denylist(monkeypatch):
    """Every test starts with an empty denylist and leaves the module global as it found it."""
    monkeypatch.setattr(model, "DENY_NAMES", ())


def test_the_denied_element_never_reaches_the_action_space():
    elements, targets, controls = model.action_space(page()["actions"], deny_names=["^Follow"])
    # Dropped before indexing, so the survivor keeps index 1: no gap to read past.
    assert [element["label"] for element in elements] == ["Save draft", "Note"]
    assert targets["CLICK"]["1"]["id"] == "e2"
    assert targets["TYPE_TEXT"]["2"]["id"] == "e3"
    assert set(controls) == {"SCROLL_DOWN", "WAIT"}


def test_a_denied_control_is_not_offered_as_an_operation():
    _elements, targets, controls = model.action_space(page()["actions"], deny_names=["^Scroll"])
    assert "SCROLL_DOWN" not in controls
    assert "SCROLL_DOWN" not in targets


def test_the_run_denylist_applies_without_being_passed_again(monkeypatch):
    """cli.main installs the denylist once; choose() reads it without a per-call argument."""
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    calls = []

    def post(_url, _key, body):
        calls.append(body)
        ids = list(body["questions"]["operation"]["criteria"])
        picked = ids[0]
        probabilities = {i: float(i == picked) for i in ids}
        return {
            "model": "test",
            "answers": {"operation": {"choice": picked, "confidence": 1.0, "probabilities": probabilities}},
        }

    monkeypatch.setattr(model, "post_json", post)
    model.set_deny_names(["^Follow"])
    decision = model.choose(page(), "Save the draft", [])
    assert decision["operation"] != "SCROLL_DOWN"
    body = json.dumps(calls[0])
    assert "Follow Ada" not in body  # not offered at all, not merely unindexed
    assert "Save draft" in body  # the rest of the page is untouched


def test_an_uncompilable_pattern_never_reaches_a_run():
    with pytest.raises(ValueError, match="not a valid regular expression"):
        model.set_deny_names(["Follow ("])
    assert model.DENY_NAMES == ()


def test_the_cli_collects_repeated_deny_name_flags():
    args = cli.parse_args(["drive", "--goal", "g", "--deny-name", "^Follow", "--deny-name", "log ?out"])
    assert args.deny_names == ["^Follow", "log ?out"]
    assert cli.parse_args(["drive", "--goal", "g"]).deny_names is None


def test_a_bad_pattern_stops_the_run_before_a_browser_is_opened(monkeypatch, capsys):
    monkeypatch.setattr(cli, "page_session", Mock(side_effect=AssertionError("must not open a browser")))
    assert cli.main(["drive", "--goal", "g", "--deny-name", "Follow ("]) == 1
    assert "not a valid regular expression" in capsys.readouterr().out


def test_all_elements_denied_still_offers_done_and_blocked(monkeypatch):
    """Minor 1 (reviewer PR #10): pattern "." denies every non-empty label.
    The operation head must still offer DONE/BLOCKED (plus surviving
    controls) — one paid call per tick, no crash, no empty request."""
    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    calls = []

    def post(_url, _key, body):
        calls.append(body)
        op_criteria = body["questions"]["operation"]["criteria"]
        assert "DONE" in op_criteria and "BLOCKED" in op_criteria
        probs = {key: 0.0 for key in op_criteria}
        probs["BLOCKED"] = 1.0
        return {
            "model": "test",
            "answers": {"operation": {"choice": "BLOCKED", "confidence": 1.0, "probabilities": probs}},
        }

    monkeypatch.setattr(model, "post_json", post)
    elements, targets, controls = model.action_space(page()["actions"], deny_names=["."])
    assert targets == {}
    d = model.choose(
        {"url": page()["url"], "title": "Post", "text": "Post", "actions": page()["actions"]},
        "Do the thing",
        [],
    )
    assert d["operation"] == "BLOCKED"
    assert len(calls) == 1
