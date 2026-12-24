"""Which tab a call works in: the one the user sees, and never a page of theirs navigated away."""

from contextlib import contextmanager

import pytest

from jev_driver import discover, session, tabs
from jev_driver.discover import Discovery


def _found(*urls, active=0, launched=False):
    listed = [{"targetId": f"T{i}", "url": url, "active": i == active} for i, url in enumerate(urls)]
    return Discovery("ws://x", "http://127.0.0.1:1", "terminal-browser", launched, "1-1", listed)


@pytest.fixture(autouse=True)
def new_tabs(monkeypatch):
    opened = []
    monkeypatch.setattr(tabs, "_new_tab", lambda found: opened.append(1) or f"NEW{len(opened)}")
    return opened


def test_no_url_means_the_tab_that_is_showing_even_if_the_user_opened_it():
    tab = tabs.choose_tab(_found("https://a.test/", "https://x.com/home", active=1), None)
    assert (tab.target_id, tab.navigate) == ("T1", False)


@pytest.mark.parametrize("showing", [(), ("about:blank",), ("chrome://settings",)])
def test_no_url_and_nothing_to_look_at_asks_for_a_url(showing):
    with pytest.raises(tabs.NoPage, match="Pass url"):
        tabs.choose_tab(_found(*showing), None)


def test_a_url_never_navigates_a_page_the_user_opened():
    tab = tabs.choose_tab(_found("https://mail.test/draft"), "https://x.com")
    assert (tab.target_id, tab.navigate) == ("NEW1", True)


def test_a_url_reuses_the_tab_the_driver_opened(new_tabs):
    first = tabs.choose_tab(_found("about:blank", launched=True), "https://a.test/")
    second = tabs.choose_tab(_found("https://a.test/"), "https://b.test/")
    assert (first.target_id, second.target_id, second.navigate, new_tabs) == ("T0", "T0", True, [])


def test_the_page_already_showing_is_not_reloaded():
    tab = tabs.choose_tab(_found("https://x.com/i/bookmarks/"), "https://x.com/i/bookmarks")
    assert (tab.target_id, tab.navigate) == ("T0", False)


@pytest.mark.parametrize(
    ("typed", "opened"),
    [("x.com", "https://x.com"), ("localhost:3000/a", "http://localhost:3000/a"), ("file:///a.html", "file:///a.html"),
     ("https://a.test", "https://a.test"), ("  ", None)],
)
def test_urls_written_the_way_people_write_them_work(typed, opened):
    assert tabs.with_scheme(typed) == opened


@pytest.mark.parametrize(
    ("goal", "site"),
    [("Go to wikipedia.org, then search", "wikipedia.org"), ("open x.com.", "x.com"),
     ('{"url":"https://a.test/b?c=1","goal":"look"}', "https://a.test/b?c=1"),
     ("Click Save. Then stop", None), ("mail me@example.com about it", None)],
)
def test_the_site_a_goal_names_is_found(goal, site):
    assert tabs.site_in(goal) == site


@pytest.mark.parametrize(
    ("showing", "opened"), [("about:blank", "https://x.com"), ("https://a.test/form", "https://a.test/form")]
)
def test_the_named_site_is_opened_only_when_nothing_is_showing(monkeypatch, showing, opened):
    monkeypatch.setattr(session, "discover", lambda cdp_url: _found(showing))
    monkeypatch.setattr(session, "connect", lambda ws_url: None)
    with session.page_session(None, fallback="x.com") as (_browser_found, tab):
        assert tab.url == opened


def test_after_waiting_for_another_agent_the_tabs_are_looked_at_again(monkeypatch):
    @contextmanager
    def held(name):
        yield name != "open"

    seen = [_found("https://a.test/before"), _found("https://a.test/after")]
    monkeypatch.setattr(session, "_turn", held)
    monkeypatch.setattr(session, "discover", lambda cdp_url: seen.pop(0))
    monkeypatch.setattr(session, "connect", lambda ws_url: None)
    with session.page_session() as (_browser_found, tab):
        assert tab.url == "https://a.test/after"


@pytest.fixture()
def terminal_with(monkeypatch):
    """discover() over a scripted list of browsers. Returns the hosts a browser was opened for."""

    def build(host, browsers, here=()):
        opened = []

        def open_browser(asked, url):
            opened.append(asked)
            browsers.append(_browser("new"))

        def listed(asked=None):
            return [{**b, "inCurrentTab": asked is not None and b["key"] in here} for b in browsers]

        monkeypatch.setattr(discover.terminal, "find_host", lambda: host)
        monkeypatch.setattr(discover.terminal, "open_browser", open_browser)
        monkeypatch.setattr(discover, "list_browsers", listed)
        monkeypatch.setattr(discover, "websocket_url", lambda origin: "ws://x")
        return opened

    return build


def _browser(key):
    return {"key": key, "cdpPort": 1, "tabs": [{"targetId": "T", "url": "about:blank", "active": True}]}


HOST = discover.Host({"CMUX_WORKSPACE_ID": "W1"})


def test_a_browser_in_another_workspace_is_left_alone(terminal_with):
    opened = terminal_with(HOST, [_browser("elsewhere")])
    assert discover.discover().key == "new"
    assert opened == [HOST]


def test_a_browser_the_user_opened_beside_the_agent_is_used(terminal_with):
    opened = terminal_with(HOST, [_browser("mine")], here={"mine"})
    assert discover.discover().key == "mine"
    assert opened == []


def test_the_browser_opened_last_time_is_found_again(terminal_with):
    opened = terminal_with(HOST, [])
    first, second = discover.discover(), discover.discover()
    assert (first.auto_launched, second.auto_launched, len(opened)) == (True, False, 1)


def test_a_browser_that_never_gets_ready_is_an_error(terminal_with, monkeypatch):
    terminal_with(HOST, [])
    monkeypatch.setattr(discover.terminal, "open_browser", lambda host, url: None)
    monkeypatch.setattr(discover, "READY_TIMEOUT_S", 0)
    with pytest.raises(discover.OpenFailed, match="not ready"):
        discover.discover()
