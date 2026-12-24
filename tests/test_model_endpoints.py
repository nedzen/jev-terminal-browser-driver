"""Validation, key resolution, and endpoints: what a request may be sent with.

Provenance and the decision record live in test_model_provenance.py. These are the
rules around the call: probability sums, the `decision`/`choice` aliases, when an
empty credential is allowed, and which endpoint variable wins.
"""

import time
from unittest.mock import Mock

import httpx
import pytest
from model_requests import CLICK_ONE, CLICK_TWO, GOAL, choice, page

from jev_driver import model, model_wire

NO_KEY_ENV = ("TYPESAFE_API_KEY", "DECISION_GATE_API_KEY", "OPENROUTER_API_KEY", "TEXT_MODEL_API_KEY")


@pytest.mark.parametrize(
    "probabilities", [{"a": 0.55, "b": 0.42}, {"a": 0.55, "b": 0.45}, {"a": 0.7, "b": 0.34}]
)
def test_probability_sums_within_tolerance_are_accepted(probabilities):
    answer = {"choice": "a", "confidence": 0.9, "probabilities": probabilities}
    assert model_wire.validate_choice(answer, {"a", "b"})["choice"] == "a"


@pytest.mark.parametrize("probabilities", [{"a": 0.8, "b": 0.25}, {"a": 0.9, "b": 0.0, "c": 0.0}])
def test_probability_sums_beyond_tolerance_are_rejected(probabilities):
    ids = set(probabilities)
    answer = {"choice": "a", "confidence": 0.9, "probabilities": probabilities}
    with pytest.raises(ValueError, match="Invalid TypeSafe"):
        model_wire.validate_choice(answer, ids)


def test_decision_key_is_accepted_for_the_chosen_option():
    answer = {"decision": "a", "confidence": 0.9, "probabilities": {"a": 0.6, "b": 0.4}}
    validated = model_wire.validate_choice(answer, {"a", "b"})
    assert validated["choice"] == "a"
    assert validated["decision"] == "a"
    # raw_answers keep the backend's own spelling; normalization is a copy.
    assert "choice" not in answer


def test_decision_key_is_validated_as_strictly_as_choice():
    # Accepted spelling, same rejections as `choice`: unknown option, a
    # probability set that does not cover the ids, a non-maximal pick, and a
    # missing confidence.
    with pytest.raises(ValueError, match="Invalid TypeSafe"):
        model_wire.validate_choice({"decision": "invented", "confidence": 1.0, "probabilities": {"a": 1.0}}, {"a"})
    with pytest.raises(ValueError, match="Invalid TypeSafe"):
        model_wire.validate_choice({"decision": "a", "confidence": 1.0, "probabilities": {"a": 0.6}}, {"a"})
    with pytest.raises(ValueError, match="Invalid TypeSafe"):
        model_wire.validate_choice({"decision": "a", "confidence": 1.0}, {"a"})
    with pytest.raises(ValueError, match="Invalid TypeSafe"):
        reply = {"decision": "a", "confidence": 1.0, "probabilities": {"a": 0.4, "b": 0.6}}
        model_wire.validate_choice(reply, {"a", "b"})


def test_agreeing_dual_keys_pass_and_disagreeing_ones_do_not():
    both = {"choice": "a", "decision": "a", "confidence": 0.9, "probabilities": {"a": 1.0}}
    assert model_wire.validate_choice(both, {"a"})["choice"] == "a"
    conflicting = {"choice": "a", "decision": "b", "confidence": 0.9, "probabilities": {"a": 1.0}}
    with pytest.raises(ValueError, match="Invalid TypeSafe"):
        model_wire.validate_choice(conflicting, {"a"})


def test_dual_key_answers_flow_through_choose(monkeypatch):
    def post(_url, _key, body):
        return {
            "model": "jev-test",
            "answers": {
                "operation": {
                    "decision": "CLICK",
                    "confidence": 0.75,
                    "probabilities": {i: float(i == "CLICK") for i in body["questions"]["operation"]["criteria"]},
                },
                "click_target": {"decision": "2", "confidence": 0.75, "probabilities": {"1": 0.0, "2": 1.0}},
            },
        }

    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    decision = model.choose(page(CLICK_ONE, CLICK_TWO), GOAL, [])
    assert decision["choice"] == "e3" and decision["target"] == "2"
    assert decision["decision_source"] == "model"


@pytest.mark.parametrize("key", ["", None])
def test_an_empty_key_sends_no_authorization_header(monkeypatch, key):
    post = Mock(return_value=httpx.Response(200, json={"ok": True}))
    monkeypatch.setattr(model_wire.CLIENT, "post", post)
    assert model.post_json("http://127.0.0.1:8080/v1/systemone", key, {}) == {"ok": True}
    sent = post.call_args.kwargs["headers"]
    assert not any(name.lower() == "authorization" for name in sent or ())


def test_a_real_key_still_sends_the_bearer_header(monkeypatch):
    post = Mock(return_value=httpx.Response(200, json={"ok": True}))
    monkeypatch.setattr(model_wire.CLIENT, "post", post)
    model.post_json("https://api.typesafe.ai/v1/systemone", "secret", {})
    assert post.call_args.kwargs["headers"] == {"Authorization": "Bearer secret"}


# --- keyless operation: only against an explicitly configured endpoint -------


NO_KEY_ENV = ("TYPESAFE_API_KEY", "DECISION_GATE_API_KEY", "OPENROUTER_API_KEY", "TEXT_MODEL_API_KEY")


@pytest.fixture
def keyless(monkeypatch):
    """No credential anywhere in the environment or the env files."""
    for name in NO_KEY_ENV:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(model, "_key_from_env_files", lambda names: None)


def test_a_keyless_call_to_a_configured_decision_gate_is_allowed(monkeypatch, keyless):
    """`DECISION_GATE_URL` is the operator naming a server and accepting its
    contract, which is the only case where an unauthenticated request is a local
    convenience rather than a request to a third party."""
    monkeypatch.setenv("DECISION_GATE_URL", "http://127.0.0.1:8080/v1/systemone")
    calls = []

    def post(url, key, body):
        calls.append((url, key))
        return {"model": "local", "answers": {"operation": choice(["CLICK", "DONE", "BLOCKED"], "DONE")}}

    monkeypatch.setattr(model, "post_json", post)
    decision = model.choose(page(CLICK_ONE, CLICK_TWO), GOAL, [])

    assert calls == [("http://127.0.0.1:8080/v1/systemone", None)]  # the key is absent, not empty
    assert decision["choice"] == "DONE"
    assert decision["backend"] == "typesafe"


def test_a_keyless_call_to_the_hosted_gate_is_refused(monkeypatch, keyless):
    """No explicit endpoint means the URL is the derived hosted default, so a
    missing credential is the operator's to fix rather than something to send
    unauthenticated."""
    def post(*args, **kwargs):
        raise AssertionError("nothing may be sent without a key or a configured endpoint")

    monkeypatch.setattr(model, "post_json", post)
    with pytest.raises(RuntimeError, match="TYPESAFE_API_KEY"):
        model.choose(page(CLICK_ONE, CLICK_TWO), GOAL, [])


def test_a_blank_endpoint_is_not_an_explicit_endpoint(monkeypatch, keyless):
    """`DECISION_GATE_URL=""` configures nothing; treating it as permission would
    make the flag look like it worked."""
    monkeypatch.setenv("DECISION_GATE_URL", "   ")
    assert model.explicit_endpoint("DECISION_GATE_URL") is None
    with pytest.raises(RuntimeError, match="TYPESAFE_API_KEY"):
        model.choose(page(CLICK_ONE, CLICK_TWO), GOAL, [])


def test_a_configured_endpoint_with_a_key_still_sends_it(monkeypatch):
    """The keyless path is an allowance, not a replacement: an explicit endpoint
    never stops a credential from being used."""
    monkeypatch.setenv("DECISION_GATE_URL", "http://127.0.0.1:8080/v1/systemone")
    monkeypatch.setenv("TYPESAFE_API_KEY", "sk-live-SECRET")
    seen = []

    def post(url, key, body):
        seen.append((url, key))
        return {"model": "local", "answers": {"operation": choice(["CLICK", "DONE", "BLOCKED"], "DONE")}}

    monkeypatch.setattr(model, "post_json", post)
    model.choose(page(CLICK_ONE, CLICK_TWO), GOAL, [])
    assert seen == [("http://127.0.0.1:8080/v1/systemone", "sk-live-SECRET")]


def test_a_keyless_text_helper_call_needs_a_configured_endpoint(monkeypatch, keyless):
    def post(*args, **kwargs):
        raise AssertionError("nothing may be sent without a key or a configured endpoint")

    monkeypatch.setattr(model, "post_json", post)
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        model.field_text({"goal": GOAL})
    assert model.explicit_endpoint("TEXT_MODEL_BASE_URL") is None


def test_a_keyless_text_helper_works_against_a_configured_endpoint(monkeypatch, keyless):
    monkeypatch.setenv("TEXT_MODEL_BASE_URL", "http://127.0.0.1:11434/v1/")
    seen = []

    def post(url, key, body):
        seen.append((url, key))
        return {"choices": [{"message": {"content": '{"text": "Zurich"}'}}]}

    monkeypatch.setattr(model, "post_json", post)
    value, meta = model.field_text({"goal": GOAL})
    assert value == "Zurich"
    assert seen == [("http://127.0.0.1:11434/v1/chat/completions", None)]
    assert meta["model"] == "~anthropic/claude-haiku-latest"


def test_a_keyed_text_helper_call_is_unchanged(monkeypatch, keyless):
    monkeypatch.setenv("TEXT_MODEL_API_KEY", "sk-live-SECRET")
    monkeypatch.setenv("TEXT_MODEL_BASE_URL", "http://127.0.0.1:11434/v1")
    seen = []

    def post(url, key, body):
        seen.append((url, key))
        return {"choices": [{"message": {"content": '{"text": "Zurich"}'}}]}

    monkeypatch.setattr(model, "post_json", post)
    assert model.field_text({"goal": GOAL})[0] == "Zurich"
    assert seen == [("http://127.0.0.1:11434/v1/chat/completions", "sk-live-SECRET")]


def test_a_deepseek_base_still_switches_the_reasoning_block(monkeypatch, keyless):
    # The endpoint variable is read for two things now: permission to be keyless
    # and the deepseek reasoning shape. It must still do the second.
    monkeypatch.setenv("TEXT_MODEL_BASE_URL", "https://api.deepseek.com/v1")
    monkeypatch.setenv("TEXT_MODEL_API_KEY", "sk-live-SECRET")
    monkeypatch.setenv("TEXT_MODEL_REASONING", "1")
    bodies = []

    def post(url, key, body):
        bodies.append(body)
        return {"choices": [{"message": {"content": '{"text": "Zurich"}'}}]}

    monkeypatch.setattr(model, "post_json", post)
    model.field_text({"goal": GOAL})
    assert bodies[0]["thinking"] == {"type": "disabled"}
    assert "reasoning" not in bodies[0]


def test_empty_key_retries_still_omit_the_header(monkeypatch):
    post = Mock(side_effect=[httpx.Response(503, json={"error": "busy"}), httpx.Response(200, json={"ok": True})])
    monkeypatch.setattr(model_wire.CLIENT, "post", post)
    monkeypatch.setattr(time, "sleep", lambda s: None)
    assert model.post_json("http://127.0.0.1:8080/v1/systemone", "", {}) == {"ok": True}
    assert post.call_count == 2
    for call in post.call_args_list:
        assert not call.kwargs["headers"]
