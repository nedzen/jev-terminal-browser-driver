"""Navigation must wait for the app to render, not just for a document to exist.

x.com's timeline hydrates about 1.8s after `Page.navigate` while `readyState` is
already complete: a read that fires then returns zero articles and zero trends, with
no error anywhere. Measured on x.com/explore, text length goes 71 -> 85 -> 128 -> 871
-> 1181 over ~2s, then stops.

The wait is bounded, and a settle that blows up is not a navigation failure.
"""

import json
from types import SimpleNamespace

import pytest

from jev_driver import cli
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


def test_a_failed_navigation_in_a_drive_reports_blocked_not_a_traceback(monkeypatch, capsys):
    """The drive entry path opens the tab too; an uncaught navigation error printed a
    traceback and the MCP handler saw "driver failed with no output"."""
    args = cli.parse_args(["--goal", "Read the page", "--url", "http://127.0.0.1:9/"])
    monkeypatch.setattr(
        cli, "_discover_browser", lambda *_a, **_k: SimpleNamespace(ws_url="ws://x", source="test", auto_launched=False)
    )
    monkeypatch.setattr(cli, "connect", lambda _url: None)
    monkeypatch.setattr(
        cli,
        "_plan_lease",
        lambda *_a, **_k: ({"tab": "new", "target_id": None, "navigate": True, "continuity": None,
                            "agent_url": "http://127.0.0.1:9/"}, None),
    )

    def open_agent_raises(*_a, **_k):
        raise RuntimeError("Navigation failed: net::ERR_CONNECTION_REFUSED")

    monkeypatch.setattr(cli, "_open_agent", open_agent_raises)
    monkeypatch.setattr(cli, "write_event", lambda *_a, **_k: None)

    code = cli._drive(args)

    assert code == 1
    result = json.loads(capsys.readouterr().err.strip())
    assert result["status"] == "blocked"
    assert "net::ERR_CONNECTION_REFUSED" in result["error"]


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


def test_an_empty_read_on_a_finished_page_does_not_settle_again():
    """A 404 with no body, or a PDF viewer, answers nothing and then holds still. The
    settle can only pay its full 10s cap to find the same nothing (three reads on a
    PDF took 67s). Pay once and return the answer."""
    page = FakePage([{"json": json.dumps({})}], text="", working=False)

    result = read_page(page, "return {};", 0)

    assert page.settles == 0
    assert len(page.extractions) == 1
    assert result["success"] is True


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
