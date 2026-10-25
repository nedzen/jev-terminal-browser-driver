"""Navigation must wait for the app to render, not just for a document to exist.

x.com's timeline hydrates about 1.8s after `Page.navigate` while `readyState` is
already complete: a read that fires then returns zero articles and zero trends, with
no error anywhere. Measured on x.com/explore, text length goes 71 -> 85 -> 128 -> 871
-> 1181 over ~2s, then stops.

The wait is bounded, and a settle that blows up is not a navigation failure.
"""

import json

from jev_driver.browser import SETTLE_JS, Browser, StalePage
from jev_driver.page_read import read_page


def _browser(*, settle_raises=None):
    browser = Browser.__new__(Browser)
    browser.session = "session"
    calls = []

    def fake_call(method, **params):
        calls.append((method, params))
        expression = str(params.get("expression") or "")
        if settle_raises is not None and "jev-settle" in expression:
            raise settle_raises
        return {}

    def fake_evaluate(expression):
        if "timeOrigin, location.href" in expression:
            return [1, "https://example.test/old"]
        return 2  # a new document, so the navigation loop breaks immediately

    browser.call = fake_call
    browser.evaluate = fake_evaluate
    return browser, calls


def _settle_calls(calls):
    return [params for method, params in calls if "jev-settle" in str(params.get("expression") or "")]


def test_navigation_settles_before_it_returns():
    """Without this the read runs against the shell and reports success with no data."""
    browser, calls = _browser()

    browser._navigate("https://example.test/new")

    settles = _settle_calls(calls)
    assert settles, "navigation returned without waiting for the page to render"
    assert settles[0]["awaitPromise"] is True, "a sync eval would return the Promise object, not the wait"
    methods = [method for method, _params in calls]
    assert methods.index("Page.navigate") < methods.index("Runtime.evaluate")


def test_a_settle_failure_does_not_fail_the_navigation():
    """A document that changes under the wait is normal; navigating still worked."""
    browser, _calls = _browser(settle_raises=StalePage("document changed during evaluation"))

    browser._navigate("https://example.test/new")  # must not raise


def test_the_settle_wait_is_bounded_and_needs_text_on_the_page():
    """An empty page must not be declared settled, and nothing may wait forever."""
    assert "jev-settle" in SETTLE_JS
    assert "innerText" in SETTLE_JS
    assert "len > 0" in SETTLE_JS
    assert "getEntriesByType" in SETTLE_JS, "a cold shell holds still while it is still loading"
    assert "10000" in SETTLE_JS, "the cap is what keeps a hung page from hanging the call"


class FakePage:
    """A page whose extractions return canned values, and that renders when settled."""

    def __init__(self, values, text="https://example.test/"):
        self.values = list(values)
        self.text = text
        self.extractions = []
        self.settles = 0

    def call(self, method, **params):
        self.extractions.append(str(params.get("expression") or ""))
        value = self.values.pop(0) if self.values else {}
        return {"result": {"value": value}}

    def evaluate(self, expression):
        if "innerText" in expression:
            return self.text
        return "https://example.test/"

    def _settle(self):
        self.settles += 1
        self.text = "The timeline is here with posts and a sentence that reads like content."


def test_an_empty_read_settles_and_looks_again():
    """A click-driven route change renders after the read: one retry catches it."""
    page = FakePage([{"json": json.dumps({"trends": 0})}, {"json": json.dumps({"trends": 30})}])

    result = read_page(page, "return {trends: 1};", 0)

    assert page.settles == 1, "the empty pass did not wait for the page to render"
    assert len(page.extractions) == 2
    assert result["data"] == {"trends": 30}


def test_a_read_with_data_never_pays_for_a_settle():
    """The retry must cost nothing when the page was ready the first time."""
    page = FakePage([{"json": json.dumps({"trends": 30})}])

    result = read_page(page, "return {trends: 1};", 0)

    assert page.settles == 0
    assert result["data"] == {"trends": 30}


def test_an_error_is_an_answer_and_is_not_retried():
    """A broken script is not a slow page; retrying it would hide the real fault."""
    page = FakePage([{"error": "SyntaxError: Unexpected token"}] * 2)

    result = read_page(page, "return {", 0)

    assert page.settles == 0
    assert result["success"] is False


def test_a_page_that_is_still_a_shell_is_not_accepted_as_the_answer():
    """Cold launch: the shell holds still, the read returns, and the app renders later."""
    # The real failure carried truthy fields ({"title": "X", "posts": 0}), so the
    # empty-result test alone would have accepted it.
    page = FakePage(
        [{"json": json.dumps({"posts": 0, "title": "X"})}, {"json": json.dumps({"posts": 9, "title": "Home / X"})}],
        text="Log in\nSign up\nExplore",
    )

    result = read_page(page, "return {posts: 1};", 0)

    assert page.settles == 1, "a shell was accepted as the answer"
    assert result["data"]["posts"] == 9
