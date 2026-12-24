"""Whole `wwwdrive drive` runs: what the caller gets back, and what was done to the page.

Only the two outside worlds are faked: the website (`Site`) and the model provider's HTTP
answer (`model`). Nothing here names an internal of the loop, so the loop can be rewritten
under it. Scores and page texts marked "live" are from real runs that went wrong.
"""

import copy
import json
from contextlib import contextmanager

import pytest

from jev_driver import cli, drive_agent, model
from jev_driver.browser import StalePage
from jev_driver.discover import Discovery
from jev_driver.probe import fingerprint
from jev_driver.tabs import Tab

HOME = "https://site.test/"
PROSE = "This page has a real sentence on it, long enough that nobody takes it for a loading screen. " * 3
SHELL = "Menu\nHome\nSearch\nAbout"
DOWN = {"id": "scroll_down", "kind": "scroll", "label": "Scroll down", "delta": 560}
WAIT = {"id": "wait", "kind": "wait", "label": "Wait for the page to update"}


def button(label, **extra):
    return {"kind": "click", "role": "button", "label": label, "value": "", **extra}


def field(label, **extra):
    return {"kind": "fill", "role": "textbox", "label": label, "value": "", **extra}


class Site:
    """Pages by url. `on` maps an action's label to the url it leads to, or to a function of the site."""

    HYDRATE_SLEEP_S = 0

    def __init__(self, pages, on=None):
        self.pages = {url: {"text": PROSE, "actions": [], **page} for url, page in pages.items()}
        self.url, self.on, self.done, self.reads, self.stale = next(iter(pages)), on or {}, [], 0, 0
        self.ticking, self.on_read, self.moving = False, None, False

    @property
    def here(self):
        return self.pages[self.url]

    def observe(self):
        self.reads += 1
        if self.on_read:
            self.on_read(self)
        actions = copy.deepcopy(self.here["actions"])
        for n, action in enumerate(actions, 1):
            action.setdefault("id", f"e{n}")
            action.setdefault("node", n)
            action.setdefault("rect", {"x": 10, "y": 40 * n})
        text = self.here["text"] + (f" {self.reads}" if self.ticking else "")
        page = {"url": self.url, "title": self.here.get("title", ""), "text": text, "actions": actions,
                "scroll": {"x": 0, "y": self.here.get("y", 0), "height": 900}}
        return {**page, "fingerprint": fingerprint(page)}

    def fresh(self, page, action=None, **_kw):
        return not self.moving

    def act(self, action, page, text=None, **_kw):
        label = action["label"]
        if self.stale:
            self.stale -= 1
            self.on.get("stale", lambda site: None)(self)
            raise StalePage("The page moved.")
        self.done.append(f"{label}={text}" if action["kind"] == "fill" else label)
        effect = self.on.get(label)
        if callable(effect):
            effect(self)
        elif effect:
            self.url = effect
        elif action["kind"] == "scroll":
            self.here["y"] = self.here.get("y", 0) + 500

    def sleep(self, _seconds):
        pass

    def show(self, _text):
        pass

    def close(self):
        self.closed = True


def say(operation, target=None, p=0.95, then="BLOCKED"):
    """One model answer: the operation and its score, the runner-up, and the label it picks."""
    return operation, target, p, then


@pytest.fixture()
def drive(monkeypatch, capsys):
    monkeypatch.setenv("TYPESAFE_API_KEY", "test-key")
    monkeypatch.setenv("TEXT_MODEL_API_KEY", "test-key")

    def go(site, goal, *script, typed=(), flags=(), think=lambda: None):
        go.asked, answers, texts = [], list(script), list(typed)

        def post_json(url, _key, body):
            if "messages" in body:
                return {"choices": [{"message": {"content": json.dumps({"text": texts.pop(0)})}}]}
            go.asked.append(body)
            think()
            operation, target, p, then = answers.pop(0) if len(answers) > 1 else answers[0]

            def head(ids, chosen, score, second=None):
                second = second if second in ids and second != chosen else next(i for i in ids if i != chosen)
                spread = {i: 0.0 for i in ids} | {second: round(1 - score, 4), chosen: score}
                return {"choice": max(spread, key=spread.get), "confidence": score, "probabilities": spread}

            heads = {"operation": head(body["questions"]["operation"]["criteria"], operation, p, then)}
            for name, question in body["questions"].items():
                if name != "operation":
                    ids = question["criteria"]
                    want = next((i for i, text in ids.items() if target and target in text), next(iter(ids)))
                    heads[name] = head(ids, want, 0.9)
            return {"answers": heads, "model": "jev-test", "usage": {}}

        @contextmanager
        def page_session(*_a, **_kw):
            yield Discovery("ws://x", "http://x", "explicit"), Tab("T", site.url, False)

        monkeypatch.setattr(model, "post_json", post_json)
        monkeypatch.setattr(cli, "page_session", page_session)
        monkeypatch.setattr(drive_agent, "Browser", lambda tab: site)
        go.code = cli.main(["drive", "--goal", goal, *flags])
        go.rows = [json.loads(line) for line in capsys.readouterr().out.splitlines()]
        last = go.rows[-1]
        assert site.closed
        return last["status"], last.get("reason")

    return go


# ------------------------------------------------------------------ the ordinary run


def test_a_run_clicks_types_and_reports_the_page_it_ended_on(drive):
    results = HOME + "results"
    site = Site({HOME: {"actions": [field("Search"), button("Go")]}, results: {"text": PROSE + "Results here."}},
                on={"Go": results})
    assert drive(site, "Search for 'jev'; done when results show", say("TYPE_TEXT"), say("CLICK", "Go"), say("DONE"),
                 typed=["jev"]) == ("done", None)
    assert site.done == ["Search=jev", "Go"]
    assert [row["last_action"] for row in drive.rows] == ["Search", "Go", "DONE"]
    assert drive.rows[-1]["url"] == results and "Results here." in drive.rows[-1]["page_text"]
    [typed] = drive.asked[1]["state"]["recent_actions"]
    assert (typed["action"], typed["text"], typed["page_changed"]) == ("Search", "jev", False)
    assert drive.code == 0


def test_a_finished_run_reports_the_page_as_it_is_by_then(drive):
    site = Site({HOME: {"actions": [button("Go")]}})
    site.on_read = lambda s: s.here.update(text=PROSE + ("Saved." if s.done and s.reads > 4 else ""))
    assert drive(site, "Press Go", say("CLICK"), say("DONE", p=1.0)) == ("done", None)
    assert "Saved." in drive.rows[-1]["page_text"]


def test_a_done_about_a_page_that_has_since_changed_is_not_believed(drive):
    site = Site({HOME: {"actions": [button("Go")]}})
    site.moving = True
    assert drive(site, "Press Go", say("DONE", p=1.0), flags=["--max-steps", "3"]) == ("blocked", "max_steps")


def test_the_steps_run_out(drive):
    site = Site({HOME: {"actions": [button("More")]}})
    site.ticking = True
    assert drive(site, "Open the last item", say("CLICK"), flags=["--max-steps", "3"]) == ("blocked", "max_steps")
    assert len(site.done) == 3 and drive.code == 1


def test_three_actions_that_change_nothing_stop_the_run_but_waiting_does_not(drive):
    site = Site({HOME: {"actions": [button("Dead"), WAIT]}})
    assert drive(site, "Press it", say("CLICK"), flags=["--max-steps", "9"])[0] == "blocked"
    assert site.done == ["Dead"] * 3
    site = Site({HOME: {"actions": [button("Dead"), WAIT]}})
    drive(site, "Press it", say("WAIT"), flags=["--max-steps", "5"])
    assert len(site.done) == 5


@pytest.mark.parametrize(("goal", "reason"), [("Take a screenshot", "unsupported"), ("scrape the table", "extract")])
def test_a_goal_drive_cannot_do_is_refused_without_a_model_call(drive, goal, reason):
    assert drive(Site({HOME: {}}), goal, say("DONE")) == ("blocked", reason)
    assert drive.asked == []


def test_a_denied_control_is_never_offered(drive):
    site = Site({HOME: {"actions": [button("Buy now"), button("Details")]}})
    drive(site, "Open it", say("DONE", p=1.0), flags=["--deny-name", "(?i)buy"])
    assert "Details" in json.dumps(drive.asked) and "Buy now" not in json.dumps(drive.asked)


# ------------------------------------------------------------------ may a DONE end the run?

IANA = "https://www.iana.org/help/example-domains"
IANA_TEXT = (
    "Domains\nProtocols\nNumbers\nAbout\nInstructions and Guides\nExample Domains\n"
    "A number of domains such as\nexample.com\nand\nexample.org\nare maintained\n"
    "for documentation purposes. These domains may be used as…"
)
MARKET = "https://polymarket.com/event/btc-updown-5m-1791012900"
MARKET_TEXT = (
    "This market resolves to Yes if the price of Bitcoin is higher at the end of the five minute window. "
    "Traders are betting on whether the price will be above or below the opening value.\nOverview\nOrder Book"
)
ORDER_BOOK = "Open an event's detail page and scroll to its order book; stop when the bids and asks widget is visible."
COIN_ROW = "Click the coin-row link past row 50; done when that coin page is showing."
EXCHANGE = "https://coinmarketcap.com/exchanges/picol"
EXCHANGE_TEXT = "Rank Exchange Volume\nA number of exchanges such as this one are listed for comparison. " * 2


@pytest.mark.parametrize("p", [0.6, 0.69, 0.81])
def test_a_done_that_did_nothing_needs_near_certainty(drive, p):
    """Live S5b, S7b, M15: false successes with no action at 0.60 to 0.81. The driver's own
    look-around scroll must not count as an action either (live S7c)."""
    site = Site({HOME: {"actions": [button("Open"), DOWN]}})
    assert drive(site, "Open the widget", say("DONE", p=p)) == ("blocked", "weak_done")
    assert site.done == ["Scroll down"]


def test_a_goal_already_met_finishes_at_once(drive):
    site = Site({HOME: {"actions": [button("Open")]}})
    assert drive(site, "Open the widget", say("DONE", p=0.99)) == ("done", None)
    assert site.done == []


@pytest.mark.parametrize(("goal", "clicks", "url", "text", "p", "then", "ends"), [
    # Confident after acting: enough.
    ("Open the widget", 1, HOME + "x", PROSE, 0.8, "CLICK", "done"),
    # Middling: the page or the run's own history must carry every step of the goal.
    ("Open the widget", 1, HOME + "x", PROSE, 0.7, "CLICK", "blocked"),
    ("Open the widget", 1, HOME + "x", PROSE + "The widget.", 0.7, "CLICK", "done"),
    # Live S2a: "coin" is in the host name coinmarketcap.com, not on the page.
    (COIN_ROW, 5, EXCHANGE, EXCHANGE_TEXT, 0.68, "CLICK", "blocked"),
    # Under the floor, but the run got where the goal says (live S1a).
    ("Open the Tether page on CoinMarketCap; done when the Tether page is showing", 1, "https://coinmarketcap.com/currencies/tether/",
     "Tether is a coin pegged to the dollar. " * 5, 0.56, "CLICK", "done"),
    # Live M7: one click for a two-step goal, words on the page or not.
    (ORDER_BOOK, 1, MARKET, MARKET_TEXT, 0.56, "CLICK", "blocked"),
    (ORDER_BOOK, 1, MARKET, MARKET_TEXT + "\nBids\nAsks\nwidget", 0.56, "CLICK", "blocked"),
    (ORDER_BOOK, 2, MARKET, MARKET_TEXT + "\nBids\nAsks\nwidget", 0.56, "CLICK", "done"),
    # The run never left its first page.
    ("Open the Tether page", 1, None, "Tether is a coin pegged to the dollar. " * 5, 0.56, "CLICK", "blocked"),
])
def test_a_done_after_acting(drive, goal, clicks, url, text, p, then, ends):
    start = {"text": text if url is None else PROSE, "actions": [button("First row"), WAIT]}
    pages = {HOME: start, **({url: {"text": text, "actions": [button("Other row"), WAIT]}} if url else {})}
    site = Site(pages, on={"First row": url})
    site.ticking = True
    steps = [say("CLICK")] * clicks
    assert drive(site, goal, *steps, say("DONE", p=p, then=then))[0] == ends


def test_a_done_on_a_page_that_is_still_loading_waits_for_it(drive):
    site = Site({HOME: {"text": SHELL}})
    site.on_read = lambda s: s.here.update(text=PROSE if s.reads > 4 else SHELL)
    assert drive(site, "See the posts", say("DONE", p=1.0)) == ("done", None)
    site = Site({HOME: {"text": SHELL}})
    assert drive(site, "See the posts", say("DONE", p=1.0)) == ("blocked", "shell")


# ------------------------------------------------------------------ the model gives up


def test_a_give_up_is_believed_only_after_looking_down_the_page(drive):
    site = Site({HOME: {"actions": [button("Other"), DOWN]}})
    assert drive(site, "Open the widget", say("BLOCKED")) == ("blocked", "model_blocked")
    assert site.done == ["Scroll down"] * 3


def test_a_give_up_on_a_short_page_waits_for_it_to_load(drive):
    """Kalshi, Polymarket and X all start as a short page with nothing to scroll."""
    site = Site({HOME: {"text": "Loading"}})
    site.on_read = lambda s: s.reads > 3 and s.here.update(text=PROSE)
    assert drive(site, "See the posts", say("BLOCKED"), say("DONE", p=1.0)) == ("done", None)


LEARN_MORE = "Go to example.com and click the 'More information...' / 'Learn more' link, then stop."


@pytest.mark.parametrize(("goal", "clicked", "ends"), [
    (LEARN_MORE, ["More information..."], ("done", "end_state_reached")),
    ("Click the Learn more link; done when the IANA example domains page shows", ["Learn more iana"],
     ("done", "end_state_reached")),
    ("Open the article, then share it", ["Open the article"], ("blocked", "model_blocked")),
    ("Open the article, then share it", ["Open the article", "Share"], ("done", "end_state_reached")),
    ("Open the Husqvarna article, then bookmark it", ["Open", "Bookmark"], ("blocked", "model_blocked")),
    ("click it", ["More information..."], ("blocked", "model_blocked")),
])
def test_a_give_up_where_the_goal_was_reached_is_a_success(drive, goal, clicked, ends):
    pages = {HOME: {"actions": [button(clicked[0]), WAIT]},
             IANA: {"text": IANA_TEXT, "actions": [button(clicked[-1]), WAIT]}}
    site = Site(pages, on={clicked[0]: IANA})
    assert drive(site, goal, *[say("CLICK")] * len(clicked), say("BLOCKED")) == ends


def test_a_give_up_on_the_first_page_or_after_only_scrolling_stays_one(drive):
    site = Site({IANA: {"text": IANA_TEXT, "actions": [button("More information...")]}})
    assert drive(site, LEARN_MORE, say("CLICK"), say("BLOCKED")) == ("blocked", "model_blocked")
    site = Site({HOME: {"actions": [DOWN]}, IANA: {"text": IANA_TEXT + "\nLearn more"}}, on={"Scroll down": IANA})
    assert drive(site, "Click the Learn more link", say("BLOCKED")) == ("blocked", "model_blocked")


def test_two_coin_flips_in_a_row_stop_before_the_second_is_acted_on(drive):
    site = Site({HOME: {"actions": [button("Maybe"), WAIT]}})
    site.ticking = True
    flip, sure = say("CLICK", p=0.51), say("CLICK")
    assert drive(site, "Do it", flip, flip) == ("blocked", "low_confidence")
    assert site.done == ["Maybe"]
    site = Site({HOME: {"actions": [button("Maybe"), WAIT]}})
    site.ticking = True
    assert drive(site, "Do it", flip, sure, flip, sure, flags=["--max-steps", "4"]) == ("blocked", "max_steps")


# ------------------------------------------------------------------ the page moves


def test_a_control_whose_count_ticked_is_found_again(drive):
    """Live feeds change "12 comments" to "13 comments" between the decision and the click."""
    site = Site({HOME: {"actions": [button("12 comments"), button("Share")]}, HOME + "c": {}},
                on={"13 comments": HOME + "c"})
    site.on["stale"] = lambda s: s.here["actions"][0].update(label="13 comments")
    site.stale = 1
    assert drive(site, "Open the comments", say("CLICK", "comments"), say("DONE", p=1.0)) == ("done", None)
    assert site.done == ["13 comments"]


@pytest.mark.parametrize("change", [
    lambda s: s.here.update(actions=[button("13 comments"), button("14 comments")]),  # which one was it?
    lambda s: s.here.update(actions=[button("12 comments", checked="true")]),  # the first click landed after all
    lambda s: setattr(s, "url", HOME + "elsewhere"),
])
def test_a_target_that_may_be_another_one_is_left_to_the_model(drive, change):
    actions = {"actions": [button("12 comments")]}
    site = Site({HOME: actions, HOME + "elsewhere": actions}, on={"stale": change})
    site.stale = 1
    drive(site, "Open the comments", say("CLICK"), say("DONE", p=1.0))
    assert site.done == [] and len(drive.asked) == 2


def test_one_missed_click_does_not_count_against_a_later_one(drive):
    def miss_again(s):
        s.stale = 3
    site = Site({HOME: {"actions": [button("Next"), button("Other")]}}, on={"Other": miss_again})
    site.stale, site.ticking = 3, True
    drive(site, "Page on until the end", say("CLICK", "Next"), say("CLICK", "Other"), say("CLICK", "Next"))
    assert site.done[:2] == ["Other", "Next"]


def test_a_field_that_was_redrawn_is_typed_into_again(drive):
    site = Site({HOME: {"actions": [field("Name"), field("Search query")]}})
    site.stale = 1
    drive(site, "Search for 'jev'", say("TYPE_TEXT", "Search query"), say("DONE", p=1.0), typed=["jev", "jev"])
    assert site.done == ["Search query=jev"]


@pytest.mark.parametrize("action", [button("Go"), field("Search")])
def test_a_target_that_never_holds_still_stops_the_run(drive, action):
    site = Site({HOME: {"actions": [action]}})
    site.stale = 99
    operation = "CLICK" if action["kind"] == "click" else "TYPE_TEXT"
    status, reason = drive(site, "Do 'it'", say(operation), typed=["it"] * 9)
    assert status == "blocked" and reason in {"click_not_sent", "stale_page"}
    assert site.done == [] and len(drive.asked) == 2


def test_a_click_is_not_undone(drive):
    like = button("95082 Likes. Like", node=7)
    site = Site({HOME: {"actions": [like]}},
                on={"95082 Likes. Like": lambda s: s.here["actions"][0].update(label="95083 Likes. Liked")})
    assert drive(site, "Like the first post", say("CLICK")) == ("blocked", "toggle_undo")
    assert site.done == ["95082 Likes. Like"]


def test_a_menu_that_opened_may_be_clicked_again(drive):
    site = Site({HOME: {"actions": [button("Menu", expanded="false"), WAIT]}},
                on={"Menu": lambda s: s.here["actions"][0].update(expanded="true")})
    drive(site, "Use the menu", say("CLICK"), flags=["--max-steps", "2"])
    assert site.done == ["Menu", "Menu"]


def test_a_link_is_not_followed_twice_but_paging_is(drive):
    def two_pages(label):
        return Site({HOME: {"actions": [button(label)]}, HOME + "2": {"actions": [button(label)]}},
                    on={label: HOME + "2"})

    site = two_pages("Husqvarna")
    assert drive(site, "Click the Husqvarna link", say("CLICK")) == ("done", "already_followed")
    assert site.done == ["Husqvarna"]
    # Two rows of a list are two links, even when only a number tells them apart.
    site = Site({HOME: {"actions": [button("Chapter 1")]}, HOME + "2": {"actions": [button("Chapter 2")]}},
                on={"Chapter 1": HOME + "2"})
    drive(site, "Read on", say("CLICK"), flags=["--max-steps", "2"])
    assert site.done == ["Chapter 1", "Chapter 2"]
    site = two_pages("Next")
    drive(site, "Open the results", say("CLICK"), flags=["--max-steps", "2"])
    assert site.done == ["Next", "Next"]


# ------------------------------------------------------------------ typing


def test_a_field_the_goal_leaves_empty_is_skipped_and_not_offered_again(drive):
    """X's advanced search has six text fields; the goal fills one."""
    site = Site({HOME: {"actions": [field("None of these words"), field("Account")]}})
    drive(site, "Search posts from 'karpathy'", say("TYPE_TEXT", "None of"), say("TYPE_TEXT", "Account"),
          say("DONE", p=1.0), typed=["", "karpathy"])
    assert site.done == ["Account=karpathy"]
    assert "None of these words" not in json.dumps(drive.asked[1])


def test_a_value_only_the_user_knows_is_asked_for(drive):
    site = Site({HOME: {"actions": [field("Card number")]}})
    assert drive(site, "Fill in the form", say("TYPE_TEXT"), typed=[None]) == ("error", "missing_value")
    assert "Card number" in drive.rows[-1]["error"] and site.done == []


# ------------------------------------------------------------------ the time budget


def test_nothing_is_done_to_the_page_after_the_deadline(drive, clock):
    site = Site({HOME: {"actions": [button("Go")]}})
    assert drive(site, "Go", say("CLICK"), flags=["--time-budget-s", "10"], think=lambda: clock.advance(11)) == (
        "blocked", "time_budget")
    assert site.done == [] and len(drive.asked) == 1
    site.on["Go"] = lambda _site: clock.advance(11)
    assert drive(site, "Go", say("CLICK"), flags=["--time-budget-s", "10"]) == ("blocked", "time_budget")
    assert site.done == ["Go"] and len(drive.asked) == 1


def test_opening_the_browser_spends_none_of_the_budget_and_a_late_done_counts(drive, clock):
    clock.advance(500)
    site = Site({HOME: {"actions": [button("Go")]}})
    assert drive(site, "Go", say("DONE", p=1.0), flags=["--time-budget-s", "10"],
                 think=lambda: clock.advance(11)) == ("done", None)


# ------------------------------------------------------------------ the log


def test_the_log_says_what_was_decided_and_holds_no_secrets(drive, tmp_path):
    site = Site({HOME: {"text": PROSE + "password: hunter2secret", "actions": [button("Go")]}})
    drive(site, "Go with token=abcdef123456", say("CLICK"), say("DONE", p=1.0))
    raw = (tmp_path / "run-log" / "drive.jsonl").read_text()
    ticks = [row for row in map(json.loads, raw.splitlines()) if row.get("ranked_ops")]
    assert [tick["ranked_ops"][0]["name"] for tick in ticks] == ["CLICK", "DONE"]
    assert ticks[0]["last_action"] == "Go"
    assert "hunter2secret" not in raw + json.dumps(drive.asked) and "abcdef123456" not in raw + json.dumps(drive.asked)
