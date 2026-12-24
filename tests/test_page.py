"""Between a decision and the page: is the target still the one chosen, and what input is sent.

The page side is JavaScript; `verify/` runs it in a real browser. Here CDP is the seam.
"""

import json

import pytest

from jev_driver import browser as browser_module
from jev_driver import cdp as cdp_module
from jev_driver import ops
from jev_driver.browser import Browser
from jev_driver.probe import PROBE_RETRIES, StalePage, probe_reason
from jev_driver.readiness import page_is_shell
from jev_driver.tabs import Tab

KEY = [1.0, "https://x.com/home", 0, 0, 1200, 800, []]
LIKE = [7, "button", "8933 Likes. Like", None, "@a · 2m 8933"]
FIELD = [4, "textbox", "Search", "jev", "12 replies"]
EMPTY = [5, "textbox", "Search", "", "12 replies"]
PAGE = {"page_key": KEY, "guards": {"7": LIKE, "4": FIELD, "5": EMPTY}, "url": KEY[1], "marker": "m"}
CLICK = {"id": "e1", "kind": "click", "node": 7, "label": "Like"}
NEW_DOCUMENT = [2.0, *KEY[1:]]
ELSEWHERE = [1.0, "https://x.com/explore", *KEY[2:]]


def probe(key=KEY, guard=LIKE, *, attached=True, enabled=True, visible=True, hit=True, writable=True):
    return [key, guard, dict(attached=attached, enabled=enabled, visible=visible, hit=hit, writable=writable)]


def changed(guard, index, value):
    return [*guard[:index], value, *guard[index + 1:]]


@pytest.mark.parametrize(("kind", "node", "answer", "reason"), [
    ("click", 7, probe(), "ok"),
    ("click", 7, probe(visible=False), "ok"),  # mid-fade: tested again when it is clicked
    ("click", 7, probe([*KEY[:3], 400, *KEY[4:]], [7, "button", "8934 Likes. Like", None, "@a · 3m 8934"]), "ok"),
    ("click", 7, probe(guard=changed(LIKE, 2, "8934 Likes. Liked")), "target_changed"),
    ("click", 7, probe(NEW_DOCUMENT), "target_changed"),
    ("click", 7, probe(ELSEWHERE), "target_changed"),
    ("click", 7, None, "target_changed"),
    ("click", 7, probe(attached=False, enabled=False), "target_detached"),
    ("click", 7, probe(hit=False), "not_actionable"),
    ("select", 7, probe(enabled=False), "not_actionable"),
    ("fill", 4, probe(guard=changed(FIELD, 4, "14 replies")), "ok"),
    ("fill", 5, probe(guard=EMPTY), "ok"),
    ("fill", 4, probe(guard=FIELD, hit=False), "ok"),  # under its own label: focused, not clicked
    ("fill", 4, probe(guard=changed(FIELD, 3, "typed by the user")), "target_changed"),
    ("fill", 4, probe(guard=FIELD, visible=False), "not_actionable"),
    ("fill", 4, probe(guard=FIELD, writable=False), "not_writable"),
    ("fill", 4, probe(NEW_DOCUMENT, FIELD), "ok"),  # same address, same text in it
    ("fill", 5, probe(NEW_DOCUMENT, EMPTY), "target_changed"),  # any empty field looks like this one
])
def test_whether_a_target_is_still_the_one_that_was_chosen(kind, node, answer, reason):
    assert probe_reason(kind, PAGE, node, answer) == reason


class Page(Browser):
    """A Browser whose in-page answers come from a list."""

    def __init__(self, *answers):
        self.session, self.target = "s", "T"
        self.answers, self.asked, self.slept = list(answers), [], []

    def evaluate(self, expression):
        self.asked.append(expression)
        return self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]

    def sleep(self, seconds):
        self.slept.append(seconds)


@pytest.fixture()
def cdp(monkeypatch):
    """Every CDP command sent. `answers` maps a method to its result."""
    def send(method, session_id=None, **params):
        send.sent.append((method, params))
        answer = send.answers.get(method, {})
        return answer(params) if callable(answer) else answer

    send.sent, send.answers = [], {}
    for module in (ops, browser_module):
        monkeypatch.setattr(module, "cdp", send)
    return send


def inputs(cdp):
    return [(method.removeprefix("Input."), params) for method, params in cdp.sent if method.startswith("Input.")]


def test_a_control_being_redrawn_is_given_a_moment(cdp):
    cdp.answers["Runtime.evaluate"] = {"result": {"value": {"x": 5, "y": 6, "dispatch": {}}}}
    page = Page(probe(enabled=False), probe(hit=False), probe())
    page.act(CLICK, PAGE)
    assert [params["type"] for _name, params in inputs(cdp)] == ["mousePressed", "mouseReleased"]
    assert page.slept == [0.1, 0.2]


@pytest.mark.parametrize(("answer", "looks", "covered"), [
    (probe(hit=False), 1 + len(PROBE_RETRIES), True),
    (probe(attached=False, enabled=False), 1, False),  # it cannot come back
])
def test_nothing_is_sent_to_a_target_that_is_gone_or_covered(cdp, answer, looks, covered):
    page = Page(answer)
    with pytest.raises(StalePage) as stale:
        page.act(CLICK, PAGE)
    assert (len(page.asked), stale.value.covered, inputs(cdp)) == (looks, covered, [])


def test_only_a_retry_may_scroll_the_page_to_uncover_a_target(cdp):
    page = Page(probe(hit=False), probe())
    assert page.fresh(PAGE, CLICK)
    assert ["scrollIntoView" in expression for expression in page.asked] == [False, True]


@pytest.mark.parametrize(("here", "ok"), [([1.0, KEY[1]], True), ([1.0, "https://x.com/explore"], False)])
def test_scrolling_and_finishing_need_only_the_same_document(here, ok):
    assert Page(here).fresh(PAGE, {"kind": "scroll"}) is ok


# ---------------------------------------------------------------- input


@pytest.mark.parametrize(("pane", "step"), [(None, 800), (640, 512), (4000, 800)])
def test_a_scroll_never_jumps_past_content_not_yet_seen(cdp, pane, step):
    """The wheel moves a popup's own pane; a window-sized step skipped the fields in between."""
    cdp.answers["Runtime.evaluate"] = {"result": {"value": {"h": 1000, "w": 1200, "pane": pane}}}
    ops.perform("s", {"kind": "scroll", "delta": -560})
    [(_name, wheel)] = inputs(cdp)
    assert (wheel["x"], wheel["y"], wheel["deltaY"]) == (600, 500, -step)


def test_typing_replaces_what_the_field_held(cdp):
    cdp.answers["Runtime.evaluate"] = {"result": {"value": {"x": 5, "y": 6, "dispatch": {}}}}
    ops.perform("s", {"kind": "fill", "node": 4}, "jev")
    names = [name for name, _params in inputs(cdp)]
    assert names == ["dispatchMouseEvent"] * 2 + ["dispatchKeyEvent"] * 2 + ["insertText"]
    assert inputs(cdp)[2][1]["commands"] == ["selectAll"] and inputs(cdp)[-1][1] == {"text": "jev"}


def test_a_dropdown_that_may_have_changed_is_never_retried(cdp):
    cdp.answers["Runtime.evaluate"] = {"exceptionDetails": {"text": "Execution context destroyed"}}
    with pytest.raises(RuntimeError, match="inspect before retrying"):
        ops.perform("s", {"kind": "select", "node": 1, "value": "L"})


@pytest.mark.parametrize(("role", "value", "offered"), [
    ("searchbox", "", True), ("textbox", "jev", True), ("textbox", "", False), ("combobox", "", False),
])
def test_enter_is_offered_only_where_it_cannot_submit_an_empty_form(cdp, role, value, offered):
    page = {"url": "u", "text": "", "scroll": {}, "actions": [{"kind": "fill", "role": role, "value": value}]}
    cdp.answers["Runtime.evaluate"] = {"result": {"value": page}}
    assert any(action["kind"] == "enter" for action in ops.read_page("s")["actions"]) is offered


# ---------------------------------------------------------------- loading


@pytest.mark.parametrize(("showing", "loads"), [("chrome-error://chromewebdata/", 1), ("https://a.test/", 0)])
def test_a_page_that_failed_to_load_is_loaded_again(monkeypatch, showing, loads):
    """The tab list still names the address, so the empty error page was read as the page."""
    seen = []
    monkeypatch.setattr(Browser, "_attach", lambda self, target: None)
    monkeypatch.setattr(Browser, "_navigate", lambda self, url: seen.append(url))
    monkeypatch.setattr(Browser, "call", lambda self, *a, **k: {})
    monkeypatch.setattr(Browser, "evaluate", lambda self, js: showing if "href" in js else "complete")
    Browser(Tab("T", "https://a.test/", navigate=False))
    assert len(seen) == loads


def test_a_dead_address_is_an_error(cdp):
    cdp.answers["Page.navigate"] = {"errorText": "net::ERR_CONNECTION_REFUSED"}
    with pytest.raises(RuntimeError, match="ERR_CONNECTION_REFUSED"):
        Page([1, "https://a.test/old"])._navigate("http://127.0.0.1:9/")


SHELL = "Menu\nHome\nSearch\nAbout\nHelp"
FEED = "Search timeline\n" + "Jev drives the browser for the agent. " * 6


@pytest.mark.parametrize(("texts", "reads"), [([FEED], 1), ([SHELL, SHELL, FEED], 4), ([SHELL], 8)])
def test_a_page_that_is_still_a_shell_is_waited_for(monkeypatch, texts, reads):
    seen = []

    def look(self):
        seen.append(texts[min(len(seen), len(texts) - 1)])
        return {"actions": [{}] * 10, "text": seen[-1], "url": "https://a.test/"}

    monkeypatch.setattr(Browser, "_observe_once", look)
    page = Page()
    page.observe()
    assert len(seen) == reads
    # Labels that were not a loading screen after all cost the wait only once.
    page._needs_hydrate = True
    page.observe()
    assert len(seen) == reads + 1


JSON_PAGE = json.dumps({"args": {}, "form": {"name": "Jev Diag"}, "url": "https://a.test/p"}, indent=1)


@pytest.mark.parametrize(("text", "shell"), [
    ("", True), (SHELL, True),
    ("To view shortcuts, press question mark\nView shortcuts\nExplore", True),
    (FEED, False), ("ready", False), (JSON_PAGE, False), (JSON_PAGE[:-20], False),
    ("Explore\nNews\nGoogle Launches First AI Satellite with Tensor Chips Next Week\n8 hours ago\n"
     "Masterpiece Classic returns with a new season this fall", False),
])
def test_what_counts_as_a_loading_screen(text, shell):
    assert page_is_shell(text) is shell


# ---------------------------------------------------------------- the connection


def test_a_browser_that_was_killed_is_a_plain_error(monkeypatch):
    import websocket

    class Socket:
        def __init__(self, on_send=None, on_recv=None):
            self.on_send, self.on_recv = on_send, on_recv

        def send(self, _payload):
            if self.on_send:
                raise self.on_send

        def recv(self):
            raise self.on_recv

    closed = websocket.WebSocketConnectionClosedException("closed")
    for dead in (Socket(on_send=closed), Socket(on_send=BrokenPipeError()), Socket(on_recv=closed)):
        monkeypatch.setattr(cdp_module, "_ws", dead)
        with pytest.raises(RuntimeError, match="CDP connection lost"):
            cdp_module.cdp("Runtime.evaluate", session_id="s", expression="1")


def test_target_commands_go_to_the_browser_and_page_commands_to_the_tab(monkeypatch):
    sent = []

    class Socket:
        def send(self, payload):
            sent.append(json.loads(payload))

        def recv(self):
            return json.dumps({"id": sent[-1]["id"], "result": {}})

    monkeypatch.setattr(cdp_module, "_ws", Socket())
    cdp_module.cdp("Target.getTargets", session_id="s")
    cdp_module.cdp("Runtime.evaluate", session_id="s")
    assert [message.get("sessionId") for message in sent] == [None, "s"]
