"""Navigation must wait for the app to render, not just for a document to exist.

x.com's timeline hydrates about 1.8s after `Page.navigate` while `readyState` is
already complete: a read that fires then returns zero articles and zero trends, with
no error anywhere. Measured on x.com/explore, text length goes 71 -> 85 -> 128 -> 871
-> 1181 over ~2s, then stops.

The wait is bounded, and a settle that blows up is not a navigation failure.
"""


import pytest

from jev_driver.browser import Browser, StalePage
from jev_driver.settle import SETTLE_JS
from jev_driver.tabs import Tab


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


def test_a_navigation_that_fails_to_load_is_an_error_not_a_page():
    """A dead host lands on chrome-error://chromewebdata/, which reads as a
    successful empty page: `success: true`, `error: null`, 30s of settles. The load
    failure is in the navigation result, so report it and stop."""
    browser, calls = _browser()
    real_call = browser.call

    def failing_call(method, **params):
        if method == "Page.navigate":
            calls.append((method, params))
            return {"errorText": "net::ERR_CONNECTION_REFUSED"}
        return real_call(method, **params)

    browser.call = failing_call

    with pytest.raises(RuntimeError, match="net::ERR_CONNECTION_REFUSED"):
        browser._navigate("http://127.0.0.1:9/")

    assert _settle_calls(calls) == [], "a page that never loaded must not be waited on"


def test_the_settle_wait_is_bounded_and_needs_text_on_the_page():
    """An empty page must not be declared settled, and nothing may wait forever."""
    assert "jev-settle" in SETTLE_JS
    assert "innerText" in SETTLE_JS
    assert "len > 0" in SETTLE_JS
    assert "getEntriesByType" in SETTLE_JS, "a cold shell holds still while it is still loading"
    assert "10000" in SETTLE_JS, "the cap is what keeps a hung page from hanging the call"


class FakePage:
    """A page whose extractions return canned values, and that renders when settled."""

    def __init__(self, values, text="https://example.test/", *, working=True):
        self.values = list(values)
        self.text = text
        self.working = working
        self.extractions = []
        self.settles = 0

    def call(self, method, **params):
        expression = str(params.get("expression") or "")
        if "jev-working" in expression:
            return {"result": {"value": self.working}}
        self.extractions.append(expression)
        value = self.values.pop(0) if self.values else {}
        return {"result": {"value": value}}

    def evaluate(self, expression):
        if "innerText" in expression:
            return self.text
        return "https://example.test/"

    def _settle(self):
        self.settles += 1
        self.text = "The timeline is here with posts and a sentence that reads like content."


@pytest.mark.parametrize(
    ("showing", "loaded"), [("chrome-error://chromewebdata/", ["https://a.test/"]), ("https://a.test/", [])]
)
def test_a_page_that_failed_to_load_is_loaded_again(monkeypatch, showing, loaded):
    """The tab list still names the address, so the empty error page was read as the page."""
    navigated = []
    monkeypatch.setattr(Browser, "_attach", lambda self, target: None)
    monkeypatch.setattr(Browser, "_keep_hud_toggle", lambda self: None)
    monkeypatch.setattr(Browser, "_navigate", lambda self, url: navigated.append(url))
    monkeypatch.setattr(Browser, "call", lambda self, *a, **k: {})
    monkeypatch.setattr(Browser, "evaluate", lambda self, js: showing if "href" in js else "complete")
    Browser(Tab("T", "https://a.test/", navigate=False))
    assert navigated == loaded
