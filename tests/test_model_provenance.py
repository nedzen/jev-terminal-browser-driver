"""Provenance for every decision: which prompts, which model, which stage decided.

Mocked transport, no paid calls, no browser. Probability validation, the `decision`
key alias, and keyless endpoints live in test_model_endpoints.py.
"""

import hashlib

import pytest
from model_requests import CLICK_ONE, CLICK_TWO, FILL, GOAL, MIXED_PAGE, SOLE_PAGE, choice, page

from jev_driver import model, model_wire
from jev_driver.questions import NEXT_ACTION, TARGET, TEXT_VALUE


def backend(answers, usage=None):
    """A model double that never answers a question the driver did not ask."""

    def post(_url, _key, body):
        asked = body["questions"]
        for name in answers:
            assert name in asked, f"question {name!r} was dropped from the request"
        result = {"model": "jev-test", "answers": dict(answers)}
        if usage is not None:
            result["usage"] = usage
        return result

    return post


def decide(monkeypatch, state, answers, usage=None):
    calls = []

    def post(url, key, body):
        calls.append((url, key, body))
        return backend(answers, usage)(url, key, body)

    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    decision = model.choose(state, GOAL, [])
    return decision, calls


def test_hash_pins_the_named_prompt_encoding():
    # A golden digest: the hash is a contract between records and this spec
    # revision, so the encoding (names included, order fixed) is pinned here and
    # cannot drift silently. Recomputed independently, not read from model.py.
    names = ("NEXT_ACTION", "TARGET", "TEXT_VALUE")
    prompts = (NEXT_ACTION, TARGET, TEXT_VALUE)
    blob = "".join(f"{name}\x1f{prompt}\x1e" for name, prompt in zip(names, prompts))
    expected = hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]
    assert model_wire.QUESTION_SPEC_HASH == expected
    # Names are part of the digest: two questions cannot be swapped into one
    # another's slot without the hash noticing.
    swapped = "".join(f"{name}\x1f{prompt}\x1e" for name, prompt in zip(names, ("TARGET", "NEXT_ACTION", "TEXT_VALUE")))
    assert hashlib.sha256(swapped.encode("utf-8")).hexdigest()[:16] != expected


def test_hash_is_stable_and_tracks_each_prompt():
    baseline = model_wire.question_spec_hash([NEXT_ACTION, TARGET, TEXT_VALUE])
    assert baseline == model_wire.QUESTION_SPEC_HASH
    for changed in (
        [NEXT_ACTION + " Extra rule.", TARGET, TEXT_VALUE],
        [NEXT_ACTION, TARGET + " Extra rule.", TEXT_VALUE],
        [NEXT_ACTION, TARGET, TEXT_VALUE + " Extra rule."],
        # A swap must not hash like the original: names are part of the digest.
        [TARGET, NEXT_ACTION, TEXT_VALUE],
    ):
        assert model_wire.question_spec_hash(changed) != baseline


def test_hash_rejects_a_wrong_number_of_prompts():
    with pytest.raises(ValueError, match="3 prompts"):
        model_wire.question_spec_hash([NEXT_ACTION, TARGET])


def test_every_decision_carries_model_backend_and_prompt_provenance(monkeypatch):
    decision, _calls = decide(
        monkeypatch,
        MIXED_PAGE,
        {"operation": choice(["TYPE_TEXT", "CLICK", "WAIT", "DONE", "BLOCKED"], "CLICK"),
         "click_target": choice(["1", "2"], "1")},
    )
    assert decision["backend"] == "typesafe"
    assert decision["decision_source"] == "mixed"
    assert decision["calibration_surface"] == "typesafe_cloud"
    assert decision["question_spec_hash"] == model_wire.QUESTION_SPEC_HASH
    assert decision["model"] == "jev-test"
    # No version reported means unknown, never inferred from the model name.
    assert decision["model_version"] is None
    assert decision["stages"]["operation"] == {"backend": "typesafe", "source": "model"}
    assert decision["stages"]["CLICK"] == {"backend": "typesafe", "source": "model"}


def test_reported_model_version_is_recorded_verbatim(monkeypatch):
    def post(_url, _key, body):
        return {
            "model": "jev-1.13.0",
            "model_version": "2026-09-30",
            "answers": {"operation": choice(["TYPE_TEXT", "CLICK", "WAIT", "DONE", "BLOCKED"], "WAIT")},
        }

    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    assert model.choose(MIXED_PAGE, GOAL, [])["model_version"] == "2026-09-30"


def test_a_one_candidate_head_is_never_asked(monkeypatch):
    decision, calls = decide(
        monkeypatch,
        MIXED_PAGE,
        {"operation": choice(["TYPE_TEXT", "CLICK", "WAIT", "DONE", "BLOCKED"], "CLICK"),
         "click_target": choice(["1", "2"], "1")},
    )
    assert set(calls[0][2]["questions"]) == {"operation", "click_target"}
    # The operation choice still advertises the bypassed operation.
    assert "TYPE_TEXT" in calls[0][2]["questions"]["operation"]["criteria"]


def test_bypassed_head_is_tagged_deterministic_and_mixed(monkeypatch):
    decision, _calls = decide(
        monkeypatch,
        MIXED_PAGE,
        {"operation": choice(["TYPE_TEXT", "CLICK", "WAIT", "DONE", "BLOCKED"], "TYPE_TEXT")},
    )
    assert decision["operation"] == "TYPE_TEXT"
    assert decision["target"] == "1" and decision["choice"] == "e1"
    assert decision["probabilities"] == {"e1": 1.0}
    assert decision["target_probabilities"] == {"1": 1.0}
    assert decision["target_confidence"] == 1.0
    # The operation confidence is still the model's, never a synthetic 1.0.
    assert decision["confidence"] == 0.9
    assert decision["backend"] == "deterministic"
    assert decision["decision_source"] == "mixed"
    assert decision["bypassed_heads"] == ["TYPE_TEXT"]
    assert decision["stages"]["TYPE_TEXT"] == {
        "backend": "deterministic",
        "source": "bypass",
        "target": "1",
        "confidence": 1.0,
        "probabilities": {"1": 1.0},
    }
    # Calibration discipline: the one head that produced numbers is identified.
    assert [head for head, stage in decision["stages"].items() if stage["backend"] == "deterministic"] == ["TYPE_TEXT"]


def test_a_bypassed_head_cannot_be_overridden_by_a_hedged_model_answer(monkeypatch):
    # Even if a backend volunteers an answer for the unasked head, the bypassed
    # target stands: it is the only legal candidate anyway.
    def post(_url, _key, body):
        return {
            "model": "jev-test",
            "answers": {
                "operation": choice(["TYPE_TEXT", "CLICK", "WAIT", "DONE", "BLOCKED"], "TYPE_TEXT"),
                "type_text_target": {"choice": "1", "confidence": 0.5, "probabilities": {"1": 0.4, "9": 0.6}},
            },
        }

    monkeypatch.setenv("TYPESAFE_API_KEY", "test")
    monkeypatch.setattr(model, "post_json", post)
    decision = model.choose(MIXED_PAGE, GOAL, [])
    assert decision["target"] == "1"
    assert decision["target_confidence"] == 1.0
    assert decision["stages"]["TYPE_TEXT"]["backend"] == "deterministic"


def test_bypassed_heads_are_sorted_and_complete(monkeypatch):
    # Two one-candidate heads (TYPE_TEXT, SELECT) plus a two-candidate CLICK.
    select_actions = [
        {"id": "s1", "kind": "select", "label": "Design → Layout", "role": "combobox", "value": "Layout", "node": 30}
    ]
    decision, calls = decide(
        monkeypatch,
        page(FILL, CLICK_ONE, CLICK_TWO, *select_actions),
        {"operation": choice(["TYPE_TEXT", "SELECT", "CLICK", "DONE", "BLOCKED"], "CLICK"),
         "click_target": choice(["1", "2"], "1")},
    )
    assert set(calls[0][2]["questions"]) == {"operation", "click_target"}
    # Sorted, not set order: a recorded decision must read the same twice.
    assert decision["bypassed_heads"] == ["SELECT", "TYPE_TEXT"]
    assert decision["decision_source"] == "mixed"
    # Both are named as skipped, so "mixed" can be checked without replaying the
    # request: the head this decision used is `model`, the two it did not are
    # `not-executed`, and both are ours.
    assert decision["stages"]["CLICK"] == {"backend": "typesafe", "source": "model"}
    assert decision["stages"]["SELECT"] == {"backend": "deterministic", "source": "not-executed"}
    assert decision["stages"]["TYPE_TEXT"] == {"backend": "deterministic", "source": "not-executed"}
    # Insertion order, not just membership: the run log serialises the dict as it
    # stands, so a set-order walk would make the same decision log differently on a
    # different interpreter run.
    assert list(decision["stages"]) == ["operation", "CLICK", "SELECT", "TYPE_TEXT"]


def test_an_unexecuted_bypass_carries_no_numbers_at_all(monkeypatch):
    """A head nobody asked has no target, no confidence and no probabilities: a
    synthetic 1.0 there would be the one thing a calibrator could not tell from a
    model's answer."""
    decision, _calls = decide(
        monkeypatch,
        page(FILL, CLICK_ONE, CLICK_TWO),
        {"operation": choice(["TYPE_TEXT", "CLICK", "DONE", "BLOCKED"], "CLICK"),
         "click_target": choice(["1", "2"], "1")},
    )
    stage = decision["stages"]["TYPE_TEXT"]
    assert set(stage) == {"backend", "source"}
    assert "target" not in stage and "confidence" not in stage and "probabilities" not in stage
    # The executed head is still fully described, so the map is not uniform noise.
    assert decision["stages"]["CLICK"]["backend"] == "typesafe"


def test_the_executed_bypass_is_not_overwritten_by_a_not_executed_marker(monkeypatch):
    decision, _calls = decide(
        monkeypatch,
        MIXED_PAGE,
        {"operation": choice(["TYPE_TEXT", "CLICK", "WAIT", "DONE", "BLOCKED"], "TYPE_TEXT")},
    )
    assert decision["stages"]["TYPE_TEXT"]["source"] == "bypass"  # not "not-executed"
    assert decision["stages"]["TYPE_TEXT"]["target"] == "1"


def test_a_control_operation_still_reports_every_bypassed_head(monkeypatch):
    # SCROLL has no target head at all, and DONE/BLOCKED are never bypassed, so
    # this is the case where nothing but the record says a bypass existed.
    scroll = {"id": "scroll_down", "kind": "scroll", "label": "Scroll down", "node": None}
    decision, _calls = decide(
        monkeypatch,
        page(FILL, scroll),
        {"operation": choice(["TYPE_TEXT", "SCROLL_DOWN", "DONE", "BLOCKED"], "SCROLL_DOWN")},
    )
    assert decision["operation"] == "SCROLL_DOWN"
    assert decision["decision_source"] == "mixed"
    assert decision["bypassed_heads"] == ["TYPE_TEXT"]
    assert decision["stages"]["TYPE_TEXT"] == {"backend": "deterministic", "source": "not-executed"}
    assert set(decision["stages"]) == {"TYPE_TEXT", "operation"}  # no invented SCROLL stage


def test_no_bypass_anywhere_means_no_stages_but_the_ones_asked(monkeypatch):
    decision, _calls = decide(
        monkeypatch,
        page(CLICK_ONE, CLICK_TWO),
        {"operation": choice(["CLICK", "DONE", "BLOCKED"], "CLICK"),
         "click_target": choice(["1", "2"], "1")},
    )
    assert decision["decision_source"] == "model"
    assert decision["bypassed_heads"] == []
    assert sorted(decision["stages"]) == ["CLICK", "operation"]
    assert all(stage["backend"] == "typesafe" for stage in decision["stages"].values())


def test_a_multi_candidate_head_stays_a_model_decision(monkeypatch):
    decision, calls = decide(
        monkeypatch,
        MIXED_PAGE,
        {"operation": choice(["TYPE_TEXT", "CLICK", "WAIT", "DONE", "BLOCKED"], "CLICK"),
         "click_target": choice(["1", "2"], "2", confidence=0.8)},
    )
    assert "click_target" in calls[0][2]["questions"]
    assert decision["target"] == "2" and decision["choice"] == "e3"
    assert decision["target_confidence"] == 0.8
    assert decision["target_probabilities"] == {"1": 0.0, "2": 1.0}
    assert decision["stages"]["CLICK"] == {"backend": "typesafe", "source": "model"}
    # A bypass on another head does not relabel this decision's target.
    assert decision["backend"] == "typesafe"
    assert decision["decision_source"] == "mixed"
    assert decision["bypassed_heads"] == ["TYPE_TEXT"]


def test_no_bypass_anywhere_is_a_pure_model_decision(monkeypatch):
    two_fields = page(FILL, {**FILL, "id": "e4", "node": 11})
    decision, calls = decide(
        monkeypatch,
        two_fields,
        {"operation": choice(["TYPE_TEXT", "DONE", "BLOCKED"], "TYPE_TEXT"),
         "type_text_target": choice(["1", "2"], "2", confidence=0.7)},
    )
    assert set(calls[0][2]["questions"]) == {"operation", "type_text_target"}
    assert decision["backend"] == "typesafe"
    assert decision["decision_source"] == "model"
    assert decision["bypassed_heads"] == []
    assert all(stage["backend"] == "typesafe" for stage in decision["stages"].values())


def test_every_head_bypassed_still_costs_one_typed_model_call(monkeypatch):
    decision, calls = decide(
        monkeypatch,
        SOLE_PAGE,
        {"operation": choice(["TYPE_TEXT", "DONE", "BLOCKED"], "TYPE_TEXT", confidence=0.6)},
        usage={"input_tokens": 11, "output_tokens": 2, "cost": 0.0004},
    )
    # Nothing is fully deterministic: DONE and BLOCKED keep the operation open.
    assert len(calls) == 1
    assert set(calls[0][2]["questions"]) == {"operation"}
    assert decision["decision_source"] == "mixed"
    assert decision["bypassed_heads"] == ["TYPE_TEXT"]
    assert decision["usage"] == {"input_tokens": 11, "output_tokens": 2, "cost": 0.0004}


def test_usage_is_recorded_for_a_pure_model_decision(monkeypatch):
    decision, _calls = decide(
        monkeypatch,
        page(CLICK_ONE, CLICK_TWO),
        {"operation": choice(["CLICK", "DONE", "BLOCKED"], "CLICK"),
         "click_target": choice(["1", "2"], "1")},
        usage={"input_tokens": 5, "output_tokens": 1, "cost": 0.0002},
    )
    assert decision["decision_source"] == "model"
    assert decision["usage"] == {"input_tokens": 5, "output_tokens": 1, "cost": 0.0002}

