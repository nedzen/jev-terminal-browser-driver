"""The log on disk: no secrets, bounded, and never the reason a run fails."""

import json

import pytest

from jev_driver import runlog


def logged(event):
    runlog.write_event(event)
    return json.loads(runlog.JSONL_PATH.read_text().splitlines()[-1])


@pytest.mark.parametrize("event", [
    {"api_key": "S3CRET99"}, {"x": {"Authorization": "S3CRET99"}}, {"cookies": ["S3CRET99"]},
    {"why": "Authorization: Bearer S3CRET99"}, {"why": "password=S3CRET99 rest"}, {"why": '"api_key": "S3CRET99"'},
    {"why": "MY_ACCESS_TOKEN=S3CRET99"}, {"openrouter_api_key": "S3CRET99"},
])
def test_secrets_are_redacted(event):
    assert "S3CRET99" not in json.dumps(logged(event))
    assert "S3CRET99" not in json.dumps(runlog.redact_for_wire(event))


def test_ordinary_words_and_token_counts_survive():
    event = {"why": "The password field is empty; enter the token count", "usage": {"input_tokens": 12}}
    assert logged(event)["usage"] == {"input_tokens": 12} and logged(event)["why"] == event["why"]


def test_long_values_are_cut_in_the_log_but_not_on_the_wire():
    event = {"text": "x" * 5000, "rows": list(range(500))}
    row = logged(event)
    assert len(row["text"]) == 200 and len(row["rows"]) == 20
    assert runlog.redact_for_wire(event) == event


def test_a_log_that_cannot_be_written_does_not_fail_the_run(monkeypatch, tmp_path):
    loop = {}
    loop["self"] = loop
    logged({"why": "lone surrogate \ud800", "odd": object(), "loop": loop})
    monkeypatch.setattr(runlog, "JSONL_PATH", tmp_path / "file" / "x.jsonl")
    (tmp_path / "file").write_text("not a folder")
    runlog.write_event({"event": "e"})
