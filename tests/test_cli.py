"""`wwwdrive drive|read|check`: every ending is one JSON row an agent can act on."""

import json
from contextlib import contextmanager

import pytest

from jev_driver import browser as browser_module
from jev_driver import cli
from jev_driver.browser import Browser
from jev_driver.tabs import NoPage
from jev_driver.terminal import OpenFailed


@pytest.fixture()
def run(monkeypatch, capsys):
    def go(*argv, session):
        @contextmanager
        def page_session(url, **where):
            go.where = where
            raise session
            yield

        monkeypatch.setattr(cli, "page_session", page_session)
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
