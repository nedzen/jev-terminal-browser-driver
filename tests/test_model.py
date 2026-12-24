"""What goes to the model providers, and which answers are believed."""

import json

import httpx
import pytest

from jev_driver import model, model_wire
from jev_driver.model_wire import LeaveBlank, MissingValue

SEARCH = {"id": "e1", "kind": "fill", "label": "Search", "role": "textbox", "value": "", "node": 10}
OPEN = {"id": "e2", "kind": "click", "label": "Open Search", "role": "textbox", "value": "", "node": 10}
GO = {"id": "e3", "kind": "click", "label": "Go", "role": "button", "value": "", "node": 20}
SIZES = [{"id": f"e{n}", "kind": "select", "label": f"Size → {size}", "role": "combobox", "value": size,
          "current_value": "M", "node": 30} for n, size in ((4, "S"), (5, "L"))]


def page(*actions, text="Search"):
    return {"url": "https://a.test/", "title": "Search", "text": text, "actions": list(actions)}


def head(ids, chosen, p=0.9):
    rest = [i for i in ids if i != chosen]
    return {"choice": chosen, "confidence": p, "probabilities": {chosen: p, **{i: (1 - p) / len(rest) for i in rest}}}


@pytest.fixture()
def provider(monkeypatch):
    """The HTTP client. `answers` are served in order, the last one again and again."""
    for name in ("TYPESAFE_BASE_URL", "DECISION_GATE_URL", "TEXT_MODEL_BASE_URL", "OPENROUTER_API_KEY",
                 "DECISION_GATE_API_KEY", "TEXT_MODEL", "DECISION_GATE_MODEL", "TYPESAFE_DEFAULT_MODEL"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setenv("TYPESAFE_API_KEY", "key-1")
    monkeypatch.setenv("TEXT_MODEL_API_KEY", "key-2")
    monkeypatch.setattr(model, "_env_files", list)
    monkeypatch.setattr(model_wire.time, "sleep", lambda _s: None)

    class Provider:
        answers, sent = [], []

        def post(self, url, json=None, headers=None):
            self.sent.append((url, json, headers))
            answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
            if isinstance(answer, Exception):
                raise answer
            return answer if isinstance(answer, httpx.Response) else httpx.Response(200, json=answer)

    served = Provider()
    served.sent = []
    monkeypatch.setattr(model_wire, "CLIENT", served)
    return served


def decide(provider, operation, target=None, *actions, **over):
    ids = [*{"TYPE_TEXT": 0, "CLICK": 0}, "DONE", "BLOCKED"]
    provider.answers = [{"model": "jev-1", "answers": {
        "operation": head(ids, operation), "click_target": head(["1", "2"], target or "1")}, **over}]
    return model.choose(page(*(actions or (SEARCH, OPEN, GO))), "Find a book", [])


# ---------------------------------------------------------------- the decision


def test_only_the_target_of_the_chosen_operation_counts(provider):
    assert decide(provider, "CLICK", "2")["choice"] == "e3"
    assert decide(provider, "TYPE_TEXT", "2")["choice"] == "e1"
    assert decide(provider, "DONE", "2")["choice"] == "DONE"


def test_one_request_asks_everything_and_skips_a_question_with_one_answer(provider):
    decide(provider, "CLICK")
    [(url, body, headers)] = provider.sent
    assert url == "https://api.typesafe.ai/v1/systemone" and headers == {"Authorization": "Bearer key-1"}
    assert set(body["questions"]) == {"operation", "click_target"}
    assert body["questions"]["click_target"]["criteria"] == {"1": "[1] Open Search; textbox", "2": "[2] Go; button"}


def test_a_dropdown_offers_its_values(provider):
    provider.answers = [{"model": "jev-1", "answers": {
        "operation": head(["SELECT", "DONE", "BLOCKED"], "SELECT"), "select_target": head(["1:1", "1:2"], "1:2")}}]
    assert model.choose(page(*SIZES), "Pick L", [])["choice"] == "e5"


GOOD = head(["CLICK", "TYPE_TEXT", "DONE", "BLOCKED"], "CLICK")


@pytest.mark.parametrize("answer", [
    {},
    {**GOOD, "choice": "FLY"},
    {**GOOD, "choice": "DONE"},  # not the most likely one
    {**GOOD, "probabilities": {"CLICK": 1.0}},
    {**GOOD, "probabilities": {**GOOD["probabilities"], "DONE": 0.5}},  # adds up to more than one
    {**GOOD, "confidence": 1.4},
    {**GOOD, "decision": "DONE"},  # two names for the pick that disagree
])
def test_a_malformed_decision_is_refused(provider, answer):
    provider.answers = [{"model": "jev-1", "answers": {"operation": answer, "click_target": head(["1", "2"], "1")}}]
    with pytest.raises(ValueError, match="Invalid"):
        model.choose(page(SEARCH, OPEN, GO), "Find a book", [])


def test_backends_may_name_the_pick_decision_and_round_their_numbers(provider):
    rounded = {"decision": "CLICK", "confidence": 0.9,
               "probabilities": {"CLICK": 0.9, "TYPE_TEXT": 0.04, "DONE": 0.04, "BLOCKED": 0.04}}
    provider.answers = [{"model": "jev-1", "answers": {"operation": rounded, "click_target": head(["1", "2"], "2")}}]
    assert model.choose(page(SEARCH, OPEN, GO), "Find a book", [])["choice"] == "e3"


@pytest.mark.parametrize("name", [None, "", "bad name\n", "x" * 200])
def test_a_strange_model_name_is_refused_and_not_repeated(provider, name):
    with pytest.raises(RuntimeError) as failure:
        decide(provider, "CLICK", model=name)
    assert not name or name not in str(failure.value)


def test_no_key_means_no_request_unless_the_endpoint_is_your_own(provider, monkeypatch):
    monkeypatch.delenv("TYPESAFE_API_KEY")
    with pytest.raises(RuntimeError, match="TYPESAFE_API_KEY"):
        decide(provider, "CLICK")
    assert provider.sent == []
    monkeypatch.setenv("DECISION_GATE_URL", "http://127.0.0.1:9/decide")
    decide(provider, "CLICK")
    assert provider.sent[0][0] == "http://127.0.0.1:9/decide" and provider.sent[0][2] is None


def test_a_secret_on_the_page_is_not_sent_and_the_rest_is_whole(provider):
    text = "password: hunter2secret " + "word " * 900
    provider.answers = [{"model": "jev-1", "answers": {"operation": GOOD, "click_target": head(["1", "2"], "1")}}]
    model.choose(page(SEARCH, OPEN, {**GO, "label": "token=abcdef123456"}, text=text), "Bearer abcdef987654", [])
    sent = json.dumps(provider.sent[0][1])
    assert not any(secret in sent for secret in ("hunter2secret", "abcdef123456", "abcdef987654"))
    assert sent.count("word ") == 900


# ---------------------------------------------------------------- the value to type


def typed(*contents):
    return [{"choices": [{"message": {"content": c if isinstance(c, str) else json.dumps(c)}}]} for c in contents]


CONTEXT = {"goal": "Find a flight", "field": {"label": "From"}}


@pytest.mark.parametrize("contents", [[{"text": "Zürich"}], ['```json\n{"text": "Zürich"}\n```'],
                                      ["not json", {"text": "Zürich"}]])
def test_the_value_is_read_from_the_answer(provider, contents):
    provider.answers = typed(*contents)
    assert model.field_text(CONTEXT) == "Zürich"


@pytest.mark.parametrize(("content", "error"), [({"text": None}, MissingValue), ({"text": ""}, LeaveBlank),
                                                ({"text": "  "}, ValueError), ({"text": "x", "why": "y"}, ValueError)])
def test_an_answer_without_a_value_is_not_asked_for_again(provider, content, error):
    provider.answers = typed(content)
    with pytest.raises(error):
        model.field_text(CONTEXT)
    assert len(provider.sent) == 1


def test_a_secret_in_the_form_is_not_sent(provider):
    provider.answers = typed({"text": "Zürich"})
    model.field_text({**CONTEXT, "page": {"text": "password: hunter2secret"}})
    assert "hunter2secret" not in json.dumps(provider.sent[0][1])


def test_typing_without_a_key_says_which_one(provider, monkeypatch):
    monkeypatch.delenv("TEXT_MODEL_API_KEY")
    with pytest.raises(ValueError, match="OPENROUTER_API_KEY"):
        model.field_text(CONTEXT)
    assert provider.sent == []


# ---------------------------------------------------------------- a provider having a bad day


BUSY = [httpx.ConnectError("reset"), httpx.Response(503), httpx.Response(504), httpx.Response(200, text="<html>"),
        httpx.Response(200, json={"error": {"message": "busy", "code": "503"}})]


@pytest.mark.parametrize("trouble", BUSY)
def test_a_passing_failure_is_tried_again(provider, trouble):
    provider.answers = [trouble, {"ok": True}]
    assert model.post_json("https://x.test", "key", {}) == {"ok": True}


@pytest.mark.parametrize(("trouble", "says", "requests"), [
    (httpx.Response(401), "401", 1),
    (httpx.Response(200, json={"error": {"message": "no credit", "code": 402}}), "no credit", 1),
    (httpx.ConnectError("refused"), "could not be reached", 3),
    (httpx.Response(503), "503", 3),
])
def test_a_lasting_failure_is_an_error(provider, trouble, says, requests):
    provider.answers = [trouble]
    with pytest.raises(RuntimeError, match=says):
        model.post_json("https://x.test", "key", {})
    assert len(provider.sent) == requests
