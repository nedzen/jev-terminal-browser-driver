"""P2: the end-state rescue on the BLOCKED path.

A model that answers BLOCKED is usually right. Sometimes it is not, in a way it
cannot see: the run already navigated to the end state the goal named, and the
model is looking at a page whose text no longer repeats the goal's words. That
reads as `model_blocked` forever and the caller re-asks a goal that is already
met. These tests pin the guard that converts that one case, and — far more
importantly — the much larger set of BLOCKED cases it must leave alone.

Score level only: a frozen page, a frozen goal, a fake history. No browser, no
model call, no live drive. The end-state evidence is a text match over data the
run already has, so nothing here needs a page that renders.

Every guard is one-sided. A false `done` is worse than an honest `blocked`: the
caller stops asking and the result never says the goal was missed. So most of
this file is about the guard *not* firing.
"""

import pytest
from conftest import blocked_agent
from frozen_pages import GATE_CLICK, GATE_GOAL, IANA_PAGE, IANA_TEXT, IANA_URL, clicks

from jev_driver.readiness import (
    REASON_WHY,
    end_state_reached,
    goal_end_state_tokens,
    goal_steps,
    page_is_shell,
)


def _reached(goal=GATE_GOAL, *, page=IANA_PAGE, history=None, moved_on=True):
    default = clicks(1, GATE_CLICK) if history is None else history
    return end_state_reached(page, goal=goal, history=default, moved_on=moved_on)


# --------------------------------------------------------------------------
# The guard fires: a correct end state reached through BLOCKED
# --------------------------------------------------------------------------


def test_a_blocked_on_an_end_state_this_run_reached_is_the_end_state():
    """The motivating case: arrived, text carries the goal, one click got there."""
    assert _reached() is True


def test_the_gate_goal_is_one_step_not_three():
    """Regression on the splitter: the "..." in "More information..." and the dot
    in "example.com" are part of a label and a host name. Counting either as a
    step boundary inflated one action into three and made the guard unsatisfiable
    for every real navigation goal."""
    steps, qualifier = goal_steps(GATE_GOAL)
    assert len(steps) == 1


def test_the_end_state_clause_is_evidence_but_not_an_extra_step():
    """"done when the IANA page shows" names what success looks like, not another
    action. It must be required as evidence without being charged as a step, or
    every "do X; done when Y" goal looks unfinished."""
    steps, qualifier = goal_steps("Click the Learn more link; done when the IANA page shows")
    assert len(steps) == 1
    assert "iana" in qualifier


def test_the_named_end_state_goal_is_also_rescued():
    """The P1 wording is the one the guard is meant to serve: the goal names its
    end state, so the page can be checked against it."""
    assert _reached("Click the Learn more link; done when the IANA example domains page shows") is True


# --------------------------------------------------------------------------
# The guard stays blocked: the model was right
# --------------------------------------------------------------------------


def test_a_multi_step_goal_with_one_step_done_stays_blocked():
    """Reviewer #14's hedge. Two steps named, one performed: firing here would
    report done on the first action of a three-action goal."""
    assert _reached("Open the article, then share it", history=clicks(1, "Open the article")) is False


def test_a_later_step_named_only_by_an_on_screen_button_is_not_done():
    """The count check earns its own test, because the token check cannot catch
    this one: the page carries every goal word because the page has a Bookmark
    button and a Share button on it. The run clicked one thing; the goal needs
    two. Only "did the run perform a step per step the goal names" refuses it."""
    page = {**IANA_PAGE, "text": IANA_TEXT + "\nShare\nBookmark"}
    history = clicks(1, "Open the article")
    assert end_state_reached(page, goal="Open the article, then bookmark it", history=history, moved_on=True) is False


def test_a_multi_step_goal_fully_performed_is_rescued():
    """The other side of the hedge, so the rule is a real completion test and
    not a blanket refusal on multi-step goals."""
    history = clicks(1, "Open the article") + clicks(1, "Share")
    assert _reached("Open the article, then share it", history=history) is True


def test_a_goal_whose_words_are_nowhere_on_the_page_stays_blocked():
    """The model is right about a page it cannot complete: nothing here shows
    the Husqvarna article, so the run has not arrived."""
    history = clicks(1, "Open") + clicks(1, "Bookmark")
    assert _reached("Open the Husqvarna article, then bookmark it", history=history) is False


def test_a_goal_token_inside_a_host_name_is_not_evidence():
    """Live S2a: goal word ``coin`` matched ``coinmarketcap.com`` via substring+URL,
    and a weak DONE on the wrong page cleared the nav bypass. Whole-word match and
    host exclusion must both refuse that.

    History labels deliberately avoid the word ``coin`` so only page/URL evidence
    is under test — the false positive was the host substring, not the click log.
    """
    page = {
        "url": "https://coinmarketcap.com/exchanges/picol",
        "title": "Top Cryptocurrency Exchanges | CoinMarketCap",
        "text": (
            "Rank Exchange Volume\n"
            "A number of exchanges such as this one are listed for comparison. "
            "Trading volume and liquidity metrics appear below the fold."
        ),
    }
    goal = "Click the coin-row link past row 50; done when that coin page is showing."
    history = clicks(7, "Row 51")
    assert end_state_reached(page, goal=goal, history=history, moved_on=True) is False


def test_a_run_that_never_navigated_stays_blocked():
    """It is still on the start page, so it has not arrived anywhere. This is the
    guard's answer to a model that blocks on a page it is already looking at."""
    assert _reached(moved_on=False) is False


def test_a_shell_page_stays_blocked_even_with_a_navigated_run():
    """Chrome-only text carries no evidence, and a shell is exactly the condition
    BLOCKED is usually right about."""
    shell = {"url": "https://iana.org/x", "title": "", "text": "Menu\nHome\nSearch\nAbout"}
    assert page_is_shell(shell["text"]) is True
    assert _reached(page=shell) is False


def test_a_run_that_only_scrolled_stays_blocked():
    """Scrolling is looking, not acting. BLOCKED after three scrolls is the model
    being right, and crediting the run for its own looking would fire here."""
    assert _reached(history=[{"kind": "scroll", "action": "Scroll down"}]) is False


def test_scrolling_past_the_content_is_not_performing_the_goal():
    """The acted-on filter earns its own test, because the token check cannot catch
    this one. A goal naming a thing that is visible down the page satisfies every
    token after a scroll; only "the run acted, it did not merely look" refuses to
    call that done."""
    page = {**IANA_PAGE, "text": IANA_TEXT + "\nLearn more"}
    history = [{"kind": "scroll", "action": "Scroll down"}]
    assert end_state_reached(page, goal="Click the Learn more link", history=history, moved_on=True) is False


def test_a_goal_with_no_content_words_stays_blocked():
    """"click it" names nothing, so no page can be shown to satisfy it."""
    assert goal_end_state_tokens("click it") == set()
    assert _reached("click it") is False


def test_an_empty_target_list_blocked_stays_blocked_with_no_actions():
    """The empty-targets case from the task: BLOCKED with nothing to click and
    nothing done. There is no evidence of an end state, so it must stay blocked."""
    assert _reached(history=[]) is False


# --------------------------------------------------------------------------
# Tokenisation
# --------------------------------------------------------------------------


def test_driver_vocabulary_and_scaffolding_are_not_end_state_tokens():
    """"click the Learn more link" is about Learn more. link/click/page are how
    any goal is phrased and discriminate nothing."""
    tokens = goal_end_state_tokens("Click the Learn more link")
    assert tokens == {"learn", "more"}


def test_a_host_name_is_not_split_into_content_tokens():
    """"example.com" must survive as one word: splitting it leaves a bare "com"
    that no page text will ever contain, failing every navigation goal."""
    assert "com" not in goal_end_state_tokens("Go to example.com and read the page")


def test_the_rescue_converts_to_done_with_its_own_stop_reason(monkeypatch):
    """Not a silent success: status done, and `end_state_reached` recorded, so the
    result says the model blocked and the driver overrode it."""
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = blocked_agent()
    snap = agent._finish_gate()
    assert snap["status"] == "done"
    assert agent.state["stop_reason"] == "end_state_reached"


def test_the_rescue_explains_itself_in_the_agents_words(monkeypatch):
    """A done whose why reads like a model's own DONE would be a lie. The agent
    must be able to say the model blocked and why the driver disagreed."""
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = blocked_agent()
    agent._finish_gate()
    why = REASON_WHY[agent.state["stop_reason"]]
    assert "BLOCKED" in why
    assert "end state" in why


def test_the_rescue_consumes_the_decision_it_overrode():
    """Leaving a BLOCKED in state after reporting done would let the next reader
    see a blocked choice under a done status."""
    agent = blocked_agent()
    agent._finish_gate()
    assert agent.state["decision"] is None


@pytest.mark.parametrize("choice", ["CLICK", "TYPE_TEXT", None])
def test_finish_gate_ignores_an_operation_decision(choice):
    """Recovery hangs off the BLOCKED path; DONE has its own gate."""
    agent = blocked_agent()
    agent.state["decision"] = {"choice": choice, "operation": choice}
    assert agent._finish_gate() is None
    assert agent.state["status"] == "predicted"


def test_a_blocked_the_guard_declines_is_left_exactly_as_it_was():
    """noop must not touch status, reason, or the decision."""
    agent = blocked_agent(history=[])
    before = dict(agent.state)
    assert agent._finish_gate() is None
    assert agent.state["status"] == before["status"]
    assert agent.state.get("stop_reason") == before.get("stop_reason")
    assert agent.state["decision"] == before["decision"]

# --------------------------------------------------------------------------
# It hangs off the exhausted-BLOCKED path, after scrolling has been tried
# --------------------------------------------------------------------------


def test_look_further_consults_the_guard_once_its_scroll_budget_is_spent(monkeypatch):
    """Ordering is the conservatism: scroll first on every BLOCKED, so the guard
    cannot pre-empt a rescue a scroll would have found anyway."""
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = blocked_agent()
    agent.state["browser"] = None  # no browser => _look_further would otherwise give up
    snap = agent._finish_gate()
    assert snap["status"] == "done"
    assert agent.state["stop_reason"] == "end_state_reached"


class _ScrollingBrowser:
    """Records that a scroll was dispatched, so the guard cannot be claiming the
    run gave up when it had not."""

    def __init__(self, page):
        self.scrolled = 0
        self._page = page

    def act(self, action, page, **kw):
        self.scrolled += 1

    def observe(self, screenshot=False):
        return {**IANA_PAGE, "actions": [], "scroll": {"y": 0}, "url": IANA_URL, "fingerprint": f"fp{self.scrolled}"}


def test_look_further_scrolls_before_the_guard_is_consulted():
    """With scrolls left and a scroll_down on offer, the run scrolls. The guard is
    the last chance, not the first — otherwise it would convert a BLOCKED that one
    more look would have resolved."""
    agent = blocked_agent()
    agent._looked = 0
    browser = _ScrollingBrowser(IANA_PAGE)
    agent.state["browser"] = browser
    agent.state["page"] = {**IANA_PAGE, "actions": [{"id": "scroll_down", "kind": "scroll"}], "scroll": {"y": 0}}
    agent._finish_gate()
    assert browser.scrolled == 1
    assert agent.state["status"] == "ready"
    assert agent.state.get("stop_reason") != "end_state_reached"


def test_look_further_waits_on_a_short_page_that_has_no_scroll_down(monkeypatch):
    """Regression vs main: snapshot.js omits scroll_down when the page is not
    taller than the viewport. A BLOCKED on a short loading page must wait/hydrate
    while look budget remains, not jump to rescue (Kalshi/Polymarket/X)."""
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)

    class Hydrating:
        HYDRATE_SLEEP_S = 0

        def sleep(self, _s):
            return None

        def _observe_once(self, screenshot=False):
            return {**IANA_PAGE, "actions": []}

    agent = blocked_agent(page={"url": IANA_URL, "title": "", "text": "Loading"})
    agent._looked = 0
    agent.state["browser"] = Hydrating()
    agent.state["page"] = {"url": IANA_URL, "title": "", "text": "Loading", "actions": []}
    snap = agent._finish_gate()
    assert snap["status"] == "ready"
    assert agent._looked == 1
    assert agent.state["decision"] is None
    assert agent.state.get("stop_reason") != "end_state_reached"


