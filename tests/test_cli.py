"""`wwwdrive drive|read|check`: every ending is one JSON row an agent can act on."""

import json
from contextlib import contextmanager

import pytest

from jev_driver import browser as browser_module
from jev_driver import cli
from jev_driver.browser import Browser
from jev_driver.discover import Discovery
from jev_driver.model_wire import MissingValue
from jev_driver.tabs import NoPage, Tab
from jev_driver.terminal import OpenFailed


class ScriptedAgent:
    """Answers each tick with the next status."""

    statuses: list = []

    def __init__(self, tab, goal, **_options):
        self.left, self.ticks, self.browser = list(self.statuses), 0, self

    def observe(self, screenshot=False):
        return {"url": "https://a.test/after", "text": "Saved"}

    def snapshot(self, status="ready"):
        return {"status": status, "page": {"url": "https://a.test/", "text": "Home"}, "history": [], "decisions": []}

    def command(self, _name):
        self.ticks += 1
        status = self.left.pop(0) if self.left else "ready"
        if isinstance(status, Exception):
            raise status
        return self.snapshot(status)

    def close(self):
        pass


@pytest.fixture()
def run(monkeypatch, capsys):
    def go(*argv, session=None, statuses=()):
        @contextmanager
        def page_session(url, **where):
            go.where = where
            if session:
                raise session
            yield Discovery("ws://x", "http://x", "explicit"), Tab("T", url or "https://a.test/", False)

        monkeypatch.setattr(cli, "page_session", page_session)
        monkeypatch.setattr(ScriptedAgent, "statuses", list(statuses))
        monkeypatch.setattr(cli, "DriveAgent", ScriptedAgent)
        code = cli.main(list(argv))
        return code, [json.loads(line) for line in capsys.readouterr().out.splitlines()]

    return go


@pytest.mark.parametrize(
    ("fault", "reason"),
    [(OpenFailed("split: denied"), "no_browser"), (NoPage("No page is open yet."), "no_page"),
     (RuntimeError("socket closed"), None)],
)
@pytest.mark.parametrize("command", [("drive", "--goal", "g"), ("read",)])
def test_a_fault_is_a_row_with_its_own_message(run, command, fault, reason):
    code, rows = run(*command, session=fault)
    assert code == 1
    assert (rows[0]["status"], rows[0]["error"], rows[0].get("reason")) == ("error", str(fault), reason)


def test_a_site_named_only_in_the_goal_is_still_opened(run):
    run("drive", "--goal", "On kalshi.com find the Fed market", session=NoPage("No page is open yet."))
    assert run.where["fallback"] == "kalshi.com"


def test_a_value_the_goal_does_not_contain_is_named_as_missing(run):
    _code, rows = run("drive", "--goal", "g", statuses=[MissingValue("No value for Email")])
    assert rows[-1]["reason"] == "missing_value"


def test_done_reports_the_page_as_it_ended_up(run):
    code, rows = run("drive", "--goal", "g", statuses=["ready", "done"])
    assert code == 0
    assert (rows[-1]["url"], rows[-1]["page_text"]) == ("https://a.test/after", "Saved")


def test_running_out_of_steps_ends_as_blocked_with_the_page(run):
    code, rows = run("drive", "--goal", "g", "--max-steps", "2")
    assert code == 1
    last = rows[-1]
    assert (len(rows), last["status"], last["reason"], last["page_text"]) == (3, "blocked", "max_steps", "Home")


@pytest.mark.parametrize("bad", [("--max-steps", "0"), ("--max-steps", "9999"), ("--time-budget-s", "901")])
def test_out_of_range_numbers_are_refused_before_a_browser_opens(run, bad):
    with pytest.raises(SystemExit):
        run("drive", "--goal", "g", *bad, session=AssertionError("must not open a browser"))


def test_check_says_what_is_missing_without_showing_keys(monkeypatch, capsys):
    monkeypatch.setattr(cli.terminal, "find_host", lambda: None)
    monkeypatch.setattr(cli.model_mod, "load_decision_key", lambda: "sk-secret")
    monkeypatch.setattr(cli.model_mod, "load_text_key", lambda: "")
    assert cli.main(["check"]) == 0
    out = capsys.readouterr().out
    assert "sk-secret" not in out and "OPENROUTER_API_KEY" in out


@pytest.fixture()
def clicked(monkeypatch):
    """A browser on tab T whose click may have opened others. Returns the tab it ends on."""

    def follow(open_now, listed, expected=True):
        browser = Browser.__new__(Browser)
        browser.target = browser.session = "T"
        browser._attach = lambda target: setattr(browser, "target", target)
        browser._settle = browser.call = lambda *a, **k: None
        monkeypatch.setattr(browser_module, "_page_targets", lambda: set(open_now))
        monkeypatch.setattr(browser_module, "_detach", lambda session: None)
        monkeypatch.setattr(browser_module, "NEW_TAB_WAIT_S", 0)
        monkeypatch.setattr(
            browser_module, "list_browsers", lambda: [{"tabs": [{"targetId": t} for t in tabs]} for tabs in listed]
        )
        browser._follow_new_tab({"T", "OLD"}, expected)
        return browser.target

    return follow


def test_a_click_that_opens_a_tab_moves_to_it(clicked):
    """The driver used to stay on the old tab, see nothing change, and click again."""
    assert clicked({"T", "OLD", "NEW"}, [["T", "OLD", "NEW"]]) == "NEW"
    assert clicked({"T", "OLD"}, [["T", "OLD"]]) == "T"


def test_a_tab_another_agent_opened_in_its_own_pane_is_not_followed(clicked):
    assert clicked({"T", "OLD", "THEIRS"}, [["T", "OLD"], ["THEIRS"]]) == "T"
