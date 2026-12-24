"""Dispatch-time trace: where a pointer input went, and what the page had there.

A click reported as "page unchanged" is unattributable from the result alone: the
label says what was chosen, not which point was clicked or what sat under it. The
executor now returns the coordinates and the hit-test answer it used, and the act
event carries them into the run log.
"""

from unittest.mock import Mock

from jev_driver import browser as browser_module
from jev_driver.browser import Browser
from jev_driver.ops import browser_operation

TRACE = {
    "x": 853,
    "y": 983,
    "dispatch": {
        "x": 853,
        "y": 983,
        "scroll": {"x": 0, "y": 2340},
        "top": {"tag": "A", "label": "next", "href": "https://books.toscrape.test/page-2.html"},
    },
}


def test_the_executor_returns_where_the_pointer_went(monkeypatch):
    def fake_cdp(method, session_id=None, **params):
        if method == "Runtime.evaluate":
            expression = str(params.get("expression") or "")
            if "jev-debug-hud" in expression:
                return {"result": {"value": True}}
            return {"result": {"value": TRACE}}
        return {}

    monkeypatch.setattr("jev_driver.ops.cdp", fake_cdp)

    result = browser_operation(
        {"operation": "act", "session": "s", "action": {"id": "e8", "kind": "click", "node": 4, "label": "next"}}
    )

    assert result["dispatch"]["x"] == 853
    assert result["dispatch"]["top"]["tag"] == "A"
    assert result["dispatch"]["top"]["href"].endswith("/page-2.html")
    assert result["dispatch"]["scroll"]["y"] == 2340


def test_the_act_event_carries_the_dispatch_trace(monkeypatch):
    """The run log is where a failed click is investigated; the trace has to be there."""
    events = []
    monkeypatch.setattr(browser_module, "write_event", events.append)
    monkeypatch.setattr(
        browser_module,
        "browser_operation",
        Mock(return_value={"executed": "e8", "via": "pointer", "dispatch": TRACE["dispatch"]}),
    )
    monkeypatch.setattr(browser_module, "_page_targets", set)
    browser = Browser.__new__(Browser)
    browser.session = "session"
    browser.after_input = None
    browser._needs_hydrate = True
    browser.fresh = lambda page, action=None, **kwargs: True

    browser.act({"id": "e8", "kind": "click", "node": 4, "label": "next"}, {"url": "https://books.toscrape.test/"})

    act_events = [event for event in events if event.get("event") == "act"]
    assert act_events and act_events[0]["dispatch"]["top"]["label"] == "next"
