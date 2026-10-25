"""A script result past the read cap is "too big", not "broken JSON".

The page-side envelope cuts the JSON text at MAX_RESULT and labels it truncated; the
prefix cannot be parsed, so the old code reported `script result was not JSON` — a
message about the caller's script being malformed when the value was simply large.
Measured on a 6,000-item object: `success: false, error: "script result was not JSON"`,
no `truncated` field, nothing to act on.
"""

import json

from jev_driver.page_read import MAX_RESULT, _read_once, read_expression


class CappedBrowser:
    """One extraction answer, shaped as read_expression's envelope returns it."""

    def __init__(self, value):
        self.value = value
        self.expressions = []

    def call(self, method, **params):
        self.expressions.append(str(params.get("expression") or ""))
        return {"result": {"value": self.value}}

    def evaluate(self, expression):
        return "https://example.test/"


def test_a_result_over_the_read_cap_is_reported_as_truncated_not_broken_json():
    browser = CappedBrowser({"truncated": True, "length": 120_000, "limit": MAX_RESULT, "json": '{"items": ['})

    result = _read_once(browser, "return bigObject;", 0)

    assert result["success"] is False
    assert result["truncated"] is True
    assert "120,000 characters" in result["error"]
    assert "80,000-character" in result["error"]
    assert "not JSON" not in result["error"]


def test_the_page_envelope_reports_the_size_that_was_cut():
    """Without the size in the envelope the error can only say "too big"."""
    expression = read_expression("return bigObject;", 0)
    assert "truncated: true" in expression
    assert "length: text.length" in expression
    assert f"limit: {MAX_RESULT}" in expression


def test_a_normal_result_is_unchanged():
    browser = CappedBrowser({"json": json.dumps({"rows": 3})})

    result = _read_once(browser, "return {rows: 3};", 0)

    assert result == {"success": True, "url": "https://example.test/", "data": {"rows": 3}}
