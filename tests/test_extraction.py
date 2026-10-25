"""Hydration, scaled scroll, DriveAgent guard, degenerate flag, HUD. No live browser."""

from pathlib import Path
from unittest.mock import Mock

from jev_driver.browser import Browser, StalePage, _offer_enter, browser_operation
from jev_driver.cli import degenerate, tick_record
from jev_driver.drive_agent import DriveAgent
from plugin import handler


def test_hydrate_stops_when_text_stops_growing(monkeypatch):
    pages = [
        {"actions": [{}] * 3, "text": "a" * 10},
        {"actions": [{}] * 9, "text": "a" * 40},
        {"actions": [{}] * 9, "text": "a" * 40},
    ]
    calls = {"n": 0}

    def once(self, screenshot=True):
        page = pages[min(calls["n"], len(pages) - 1)]
        calls["n"] += 1
        return page

    monkeypatch.setattr(Browser, "_observe_once", once)
    monkeypatch.setattr(Browser, "HYDRATE_MAX_ROUNDS", 3)
    monkeypatch.setattr(Browser, "HYDRATE_MIN_ACTIONS", 8)
    monkeypatch.setattr(Browser, "HYDRATE_SLEEP_S", 0)
    b = Browser.__new__(Browser)
    b._needs_hydrate = True
    out = b.observe(screenshot=False)
    assert calls["n"] == 3
    assert out["text"] == "a" * 40
    assert b._needs_hydrate is False


def test_hydrate_single_observe_when_already_rich(monkeypatch):
    calls = {"n": 0}

    def once(self, screenshot=True):
        calls["n"] += 1
        return {"actions": [{}] * 20, "text": "ready"}

    monkeypatch.setattr(Browser, "_observe_once", once)
    monkeypatch.setattr(Browser, "HYDRATE_MAX_ROUNDS", 3)
    monkeypatch.setattr(Browser, "HYDRATE_MIN_ACTIONS", 8)
    monkeypatch.setattr(Browser, "HYDRATE_SLEEP_S", 0)
    b = Browser.__new__(Browser)
    b._needs_hydrate = True
    b.observe(screenshot=False)
    assert calls["n"] == 1


def test_scroll_delta_scales_to_inner_height(monkeypatch):
    sent = []

    def fake_cdp(method, session_id=None, **params):
        sent.append((method, params))
        if method == "Runtime.evaluate":
            return {"result": {"value": {"h": 1000, "w": 1200}}}
        return {}

    monkeypatch.setattr("jev_driver.ops.cdp", fake_cdp)
    action = {"kind": "scroll", "delta": 560, "id": "scroll_down"}
    browser_operation({"operation": "act", "session": "s", "action": action})
    wheel = [p for m, p in sent if m == "Input.dispatchMouseEvent"][0]
    assert wheel["deltaY"] == 800
    assert wheel["x"] == 600
    assert wheel["y"] == 500


def test_drive_agent_unblocks_advancing_scrolls():
    agent = DriveAgent.__new__(DriveAgent)
    agent.debug = False
    agent.screenshots = False
    agent.state = {
        "status": "blocked",
        "history": [{"kind": "scroll"}, {"kind": "scroll"}, {"kind": "scroll"}],
        "page": {"scroll": {"y": 200}, "url": "https://example.test/", "text": "", "actions": []},
        "browser": Mock(),
        "goal": "x",
        "decision": None,
        "decisions": [],
        "started_at": None,
        "record": False,
        "text_calls": [],
        "elapsed_ms": 0,
    }
    snap = agent._maybe_unblock_scroll({"status": "blocked"}, before_y=0)
    assert agent.state["status"] == "ready"
    assert snap["status"] == "ready"


def test_drive_agent_keeps_repeat_guard_for_clicks():
    agent = DriveAgent.__new__(DriveAgent)
    agent.debug = False
    agent.state = {
        "status": "blocked",
        "history": [{"kind": "click"}, {"kind": "click"}, {"kind": "click"}],
        "page": {"scroll": {"y": 0}, "url": "https://example.test/", "text": "", "actions": []},
        "browser": Mock(),
        "goal": "x",
        "decision": None,
        "decisions": [],
        "started_at": None,
        "record": False,
        "text_calls": [],
        "elapsed_ms": 0,
    }
    agent._maybe_unblock_scroll({"status": "blocked"}, before_y=0)
    assert agent.state["status"] == "blocked"


def test_degenerate_helper():
    assert degenerate({"operation_probabilities": {"SCROLL_DOWN": 0.49, "BLOCKED": 0.44}})
    assert not degenerate({"operation_probabilities": {"CLICK": 0.9, "BLOCKED": 0.1}})
    rec = tick_record(
        {
            "status": "ready",
            "page": {"url": "https://example.test/"},
            "history": [],
            "decisions": [{"operation_probabilities": {"SCROLL_DOWN": 0.49, "BLOCKED": 0.44}}],
        }
    )
    assert rec.get("degenerate") is True


def test_hud_js_is_hidden_from_snapshot_and_collapsible():
    src = Path("jev_driver/hud.js").read_text()
    assert 'aria-hidden", "true"' in src or "aria-hidden" in src
    assert "payload.marks" in src
    assert "style.outline" not in src
    assert "backdrop-filter:blur" in src
    assert "right:14px;bottom:14px" in src
    assert "data-jev-hud-toggle" in src
    assert "__jevHudOpen" in src
    assert "payload.open" in src
    assert "inert" not in src
    assert "<pre" not in src
    assert "<button" not in src
    assert "a[href]" not in src and "<a " not in src


def test_handler_passes_debug_flag():
    argv = handler.build_argv({"goal": "g", "debug": True})
    assert "--debug" in argv
    assert "--no-debug" not in argv
    argv = handler.build_argv({"goal": "g"})
    assert "--no-debug" in argv
    assert "--debug" not in argv
    assert "--background" not in argv
    argv = handler.build_argv({"goal": "g", "debug": False, "cdp_url": "http://127.0.0.1:9"})
    assert "--cdp" not in argv
    argv = handler.build_argv({"goal": "g", "background": True, "cdp_url": "http://127.0.0.1:9"})
    assert "--background" in argv
    assert "--cdp" in argv


def test_hud_payload_names_candidates():
    agent = DriveAgent.__new__(DriveAgent)
    agent.state = {
        "goal": "Click Widget",
        "status": "predicted",
        "page": {
            "url": "file:///click.html",
            "fingerprint": "same",
            "actions": [
                {"id": "e1", "kind": "click", "node": 4, "role": "link", "label": "Widget", "value": ""},
                {"id": "e2", "kind": "click", "node": 5, "role": "link", "label": "Unrelated", "value": ""},
            ],
        },
        "decision": {
            "choice": "e1",
            "operation": "CLICK",
            "target": "1",
            "confidence": 0.93,
            "fingerprint": "same",
            "operation_probabilities": {"CLICK": 0.93, "DONE": 0.07},
            "target_probabilities": {"1": 0.9, "2": 0.1},
            "request": {
                "questions": {
                    "click_target": {"criteria": {"1": "[1] Widget; link", "2": "[2] Unrelated; link"}}
                }
            },
        },
        "decisions": [],
        "history": [],
    }
    payload = agent._hud_payload()
    assert payload["target_label"] == "Widget"
    assert payload["targets"][0] == ["Widget", 0.9]
    chosen = [mark for mark in payload["marks"] if mark["chosen"]]
    assert chosen[0]["node"] == 4
    assert chosen[0]["label"] == "Widget"
    assert payload["goal"] == "Click Widget"
    assert payload["ops"][0] == ["CLICK", 0.93]


def test_done_tick_names_done_and_keeps_its_own_usage():
    rec = tick_record(
        {
            "status": "done",
            "page": {"url": "file:///x#widget", "text": "Widget"},
            "history": [
                {
                    "action": "Widget",
                    "operation": "CLICK",
                    "page_changed": True,
                    "usage": {"input_tokens": 10, "output_tokens": 1, "cost": 0.1},
                }
            ],
            "decisions": [
                {
                    "choice": "DONE",
                    "operation": "DONE",
                    "confidence": 0.8,
                    "usage": {"input_tokens": 3, "output_tokens": 1, "cost": 0.01},
                    "operation_probabilities": {"DONE": 0.8, "CLICK": 0.2},
                    "target_probabilities": {},
                }
            ],
        },
        debug=True,
    )
    assert rec["last_action"] == "DONE"
    assert rec["usage"]["input_tokens"] == 3
    assert "not proof" in rec["why"]
    assert rec["insight"]["top_ops"][0] == {"name": "DONE", "p": 0.8}
    assert rec["insight"]["target"] is None


def test_a_trimmed_action_list_is_reported_on_the_tick_row():
    """snapshot.js caps the list at 250; a blocked run must not read as an empty page."""
    snap = {"status": "ready", "page": {"url": "https://example.test/", "omitted_actions": 37}, "history": []}
    assert tick_record(snap).get("omitted_actions") == 37
    snap["page"]["omitted_actions"] = 0
    assert "omitted_actions" not in tick_record(snap)
    snap["page"].pop("omitted_actions")
    assert "omitted_actions" not in tick_record(snap)


def test_compact_result_copies_degenerate():
    out = handler.compact_result(
        [
            {"event": "browser", "source": "x"},
            {"status": "ready", "url": "https://example.test/", "degenerate": True},
        ],
        0,
    )
    assert out["degenerate"] is True


SHELL = "Menu\nHome\nSearch\nAbout\nHelp"


def test_shell_page_is_not_treated_as_content():
    from jev_driver.readiness import done_acceptable, page_is_shell, unsupported_goal

    assert page_is_shell(SHELL)
    assert page_is_shell("")
    assert not page_is_shell("Home\nOpen the Widget page.\nWidget\nUnrelated")
    assert not page_is_shell("ready")
    assert not done_acceptable({"operation_probabilities": {"DONE": 0.34}}, {"text": "A real post. " * 20})
    assert done_acceptable({"operation_probabilities": {"DONE": 0.9}}, {"text": "A real post about Jev. " * 8})
    assert unsupported_goal("Take a screenshot of the results") == "unsupported"
    assert unsupported_goal("Extract tweets and return as JSON") == "extract"
    assert unsupported_goal("Click Latest") is None


def test_hydrate_waits_out_search_chrome(monkeypatch):
    pages = [
        {"actions": [{}] * 10, "text": SHELL},
        {"actions": [{}] * 10, "text": SHELL},
        {"actions": [{}] * 12, "text": "Search timeline\n" + ("Jev drives the browser for the agent. " * 6)},
    ]
    calls = {"n": 0}

    def once(self, screenshot=True):
        page = pages[min(calls["n"], len(pages) - 1)]
        calls["n"] += 1
        return page

    monkeypatch.setattr(Browser, "_observe_once", once)
    monkeypatch.setattr(Browser, "HYDRATE_SLEEP_S", 0)
    b = Browser.__new__(Browser)
    b._needs_hydrate = True
    out = b.observe(screenshot=False)
    assert calls["n"] == 4
    assert "Jev drives" in out["text"]


def test_covered_fill_focuses_and_types(monkeypatch):
    sent = []
    answers = [None, True]

    def fake_cdp(method, session_id=None, **params):
        sent.append((method, params))
        if method == "Runtime.evaluate":
            return {"result": {"value": answers.pop(0)}}
        return {}

    monkeypatch.setattr("jev_driver.ops.cdp", fake_cdp)
    action = {"kind": "fill", "node": 4, "id": "e1", "label": "Search query"}
    result = browser_operation({"operation": "act", "session": "s", "action": action, "text": "jev"})
    assert result["executed"] == "e1"
    assert result["via"] == "focus"
    typed = [params["text"] for method, params in sent if method == "Input.insertText"]
    assert typed == ["jev"]


def test_weak_done_on_shell_waits_for_posts(monkeypatch):
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = DriveAgent.__new__(DriveAgent)
    agent.screenshots = False
    agent.debug = False
    browser = Mock()
    browser.sleep = Mock()
    browser._observe_once = Mock(
        return_value={"text": "Jev is the decision layer for browser agents. " * 4, "actions": [], "url": "https://x.com/search"}
    )
    agent.state = {
        "decision": {"choice": "DONE", "operation": "DONE", "operation_probabilities": {"DONE": 0.34}},
        "page": {"text": SHELL, "actions": [], "url": "https://x.com/search"},
        "browser": browser,
        "status": "predicted",
        "history": [],
        "decisions": [],
        "goal": "see posts",
    }
    snap = agent._finish_gate()
    assert snap["status"] == "ready"
    assert agent.state["decision"] is None
    assert "decision layer" in snap["page"]["text"]
    browser._observe_once.assert_called()


def test_second_weak_done_is_not_success(monkeypatch):
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = DriveAgent.__new__(DriveAgent)
    agent.screenshots = False
    agent._weak_done = 1
    text = "A long visible post about browsing with an agent and Jev. " * 4
    agent.state = {
        "decision": {
            "choice": "DONE",
            "operation": "DONE",
            "operation_probabilities": {"DONE": 0.42, "SCROLL_DOWN": 0.3},
        },
        "page": {"text": text, "actions": [{"id": "scroll_down", "kind": "scroll"}], "url": "https://x.com/search"},
        "browser": Mock(),
        "status": "predicted",
        "history": [],
        "decisions": [],
        "goal": "find posts",
    }
    snap = agent._finish_gate()
    assert snap["status"] == "blocked"
    assert snap["stop_reason"] == "weak_done"
    rec = tick_record(snap)
    assert rec["reason"] == "weak_done"
    assert "not confirmed" in rec["why"]
    assert "visible post" in rec["page_text"]
    out = handler.compact_result([rec], 1)
    assert out["success"] is False
    assert out["reason"] == "weak_done"
    assert "visible post" in out["page_text"]


def test_two_unexecuted_types_stop(monkeypatch):
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = DriveAgent.__new__(DriveAgent)
    agent.state = {
        "decisions": [{"operation": "TYPE_TEXT", "target": "1", "choice": "e1"}],
        "decision": {"operation": "TYPE_TEXT"},
        "status": "predicted",
        "page": {"text": "x", "actions": [], "url": "u"},
        "history": [],
    }
    assert agent._note_unexecuted(StalePage("Page changed since this decision. Observe again.")) is False
    assert agent._note_unexecuted(StalePage("Page changed since this decision. Observe again.")) is True
    assert agent.state["stop_reason"] == "stale_page"
    assert agent.state["status"] == "blocked"


def test_stale_click_retries_the_same_like(monkeypatch):
    from jev_driver.drive_agent import _click_named

    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = DriveAgent.__new__(DriveAgent)
    agent.screenshots = False
    clicked = {}

    def act(action, page, text=None, **kw):
        clicked["label"] = action["label"]

    browser = Mock()
    browser.act = act
    page = {
        "url": "https://x.com/home",
        "title": "Home",
        "text": "govi",
        "actions": [{"id": "e1", "kind": "click", "node": 3, "label": "13 comments", "role": "button"}],
        "fingerprint": "f",
    }
    browser._observe_once = Mock(return_value=page)
    browser.observe = Mock(return_value=page)
    agent.state = {
        "goal": "Click Like",
        "page": {"url": "https://x.com/home", "title": "Home", "text": "govi", "actions": []},
        "browser": browser,
        "history": [],
        "decisions": [
            {
                "operation": "CLICK",
                "target": "1",
                "request": {"questions": {"click_target": {"criteria": {"1": "[1] 12 comments; button"}}}},
            }
        ],
        "decision": None,
        "status": "predicted",
    }
    assert _click_named(page["actions"], "12 comments")["label"] == "13 comments"
    snap = agent._retry_click(agent.state["decisions"][-1])
    assert snap["status"] == "ready"
    assert clicked["label"] == "13 comments"
    assert agent.state["history"][-1]["kind"] == "click"


def test_stale_fill_retries_on_the_same_label(monkeypatch):
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    monkeypatch.setattr(
        "jev_driver.drive_agent.field_text",
        lambda context: ("jev browser agent", {"model": "m", "latency_ms": 1}),
    )
    agent = DriveAgent.__new__(DriveAgent)
    agent.screenshots = False
    typed = {}

    def act(action, page, text=None, **kw):
        typed["label"] = action["label"]
        typed["text"] = text

    browser = Mock()
    browser.act = act
    page = {
        "url": "https://x.com/explore",
        "title": "Explore",
        "text": "Explore",
        "actions": [{"id": "e9", "kind": "fill", "node": 9, "label": "Search query", "role": "searchbox", "value": ""}],
        "fingerprint": "f",
    }
    browser._observe_once = Mock(return_value=page)
    browser.observe = Mock(return_value=page)
    agent.state = {
        "goal": "Type jev browser agent",
        "page": {"url": "https://x.com/explore", "title": "Explore", "text": "Explore", "actions": []},
        "browser": browser,
        "history": [],
        "text_calls": [],
        "decisions": [
            {
                "operation": "TYPE_TEXT",
                "target": "1",
                "request": {"questions": {"type_text_target": {"criteria": {"1": "[1] Search query; searchbox"}}}},
            }
        ],
        "decision": None,
        "status": "predicted",
    }
    snap = agent._retry_fill(agent.state["decisions"][-1])
    assert snap["status"] == "ready"
    assert typed == {"label": "Search query", "text": "jev browser agent"}
    assert agent.state["history"][-1]["kind"] == "fill"


def test_fill_freshness_ignores_feed_text(monkeypatch):
    stored_key = ["origin", "https://x.com/explore", 0, 0, 1200, 800, [[4, ""]]]
    now_key = ["origin", "https://x.com/explore", 0, 40, 1200, 800, [[4, ""]]]
    stored_guard = [4, "textbox", "Search query", "", None, None, False, "old feed text"]
    now_guard = [4, "textbox", "Search query", "", None, None, False, "new feed text"]

    def evaluate(self, expression):
        # [pageKey, guard, [attached, live, inView, hit, writable]] - what browser._probe_expression asks for.
        return [now_key, now_guard, [True, True, True, True, True]]

    monkeypatch.setattr(Browser, "evaluate", evaluate)
    browser = Browser.__new__(Browser)
    page = {"page_key": stored_key, "guards": {"4": stored_guard}, "marker": "feed-changed"}
    assert browser.fresh(page, {"kind": "fill", "node": 4}) is True
    now_guard[3] = "typed"
    assert browser.fresh(page, {"kind": "fill", "node": 4}) is False


def test_enter_is_offered_only_after_a_field_has_text():
    from jev_driver.model import action_space

    empty = {"actions": [{"id": "e1", "kind": "fill", "node": 1, "label": "Query", "value": ""}]}
    _offer_enter(empty)
    assert [item["id"] for item in empty["actions"]] == ["e1"]
    filled = {"actions": [{"id": "e1", "kind": "fill", "node": 1, "label": "Query", "value": "jev"}]}
    _offer_enter(filled)
    _offer_enter(filled)
    assert [item["id"] for item in filled["actions"]] == ["e1", "press_enter"]
    _elements, _targets, controls = action_space(filled["actions"])
    assert controls["PRESS_ENTER"]["label"] == "Press Enter"


def test_enter_key_is_dispatched(monkeypatch):
    sent = []

    def fake_cdp(method, session_id=None, **params):
        sent.append((method, params))
        return {}

    monkeypatch.setattr("jev_driver.ops.cdp", fake_cdp)
    action = {"kind": "enter", "id": "press_enter", "label": "Press Enter"}
    result = browser_operation({"operation": "act", "session": "s", "action": action})
    assert result["via"] == "enter"
    keys = [params for method, params in sent if method == "Input.dispatchKeyEvent"]
    assert [item["type"] for item in keys] == ["keyDown", "keyUp"]
    assert keys[0]["key"] == "Enter"


def _bare_agent():
    from jev_driver.drive_agent import DriveAgent

    agent = DriveAgent.__new__(DriveAgent)
    agent.state = {"goal": "Like the first post", "status": "ready"}
    agent._clicked = []
    return agent


def test_toggle_that_flipped_is_not_clicked_back(monkeypatch):
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = _bare_agent()
    page = {"url": "https://x.com/search", "scroll": {"x": 0, "y": 0}}
    like = {"kind": "click", "node": 7, "label": "95082 Likes. Like", "rect": {"x": 10, "y": 400}}
    agent._remember_click(like, page)
    liked = {**like, "label": "95083 Likes. Liked"}
    assert agent._would_undo(liked, page) is True
    assert agent.state["stop_reason"] == "toggle_undo"


def test_repeat_click_on_an_unchanged_control_is_allowed(monkeypatch):
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = _bare_agent()
    page = {"url": "https://shop.test/cart", "scroll": {"x": 0, "y": 0}}
    plus = {"kind": "click", "node": 3, "label": "Add one", "rect": {"x": 50, "y": 50}}
    agent._remember_click(plus, page)
    assert agent._would_undo(plus, page) is False
    other = {"kind": "click", "node": 9, "label": "Liked", "rect": {"x": 50, "y": 900}}
    assert agent._would_undo(other, page) is False


def test_new_tab_marker_is_a_fragment():
    from jev_driver.browser import _unique_url

    assert _unique_url("https://x.com/search?q=a").startswith("https://x.com/search?q=a#jev=")
    assert "&jev=" in _unique_url("https://x.com/#top")


def test_click_survives_ticking_counts_but_not_a_new_document():
    from jev_driver.browser import _same_target

    key = [1.0, "https://x.com/home", 0, 0, 1, 1, []]
    guard = [7, "button", "8933 Likes. Like", *[None] * 4, False, *[None] * 5, "@a · 2m 8933"]
    page = {"page_key": key, "guards": {"7": guard}}
    ticked = [*guard[:2], "8934 Likes. Like", *guard[3:13], "@a · 3m 8934"]
    scrolled = [1.0, "https://x.com/home", 0, 400, 1, 1, []]
    assert _same_target(page, 7, [scrolled, ticked]) is True
    assert _same_target(page, 7, [[2.0, *key[1:]], ticked]) is False
    liked = [*guard[:2], "8934 Likes. Liked", *guard[3:]]
    assert _same_target(page, 7, [key, liked]) is False


def test_scroll_only_needs_the_same_document():
    from jev_driver.browser import _same_document

    page = {"page_key": [1.0, "https://x.com/home"], "url": "https://x.com/home"}
    assert _same_document(page, [1.0, "https://x.com/home"]) is True
    assert _same_document(page, [1.0, "https://x.com/explore"]) is False


def test_menu_that_opened_is_not_a_toggle_undo(monkeypatch):
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = _bare_agent()
    page = {"url": "https://x.com/home", "scroll": {"x": 0, "y": 0}}
    menu = {"kind": "click", "node": 4, "label": "More menu items", "expanded": "false", "rect": {"x": 5, "y": 5}}
    agent._remember_click(menu, page)
    assert agent._would_undo({**menu, "expanded": "true"}, page) is False


def test_panel_is_expanded_until_a_human_collapses_it():
    """The panel is a thing a human asked to watch: it starts open, and only an
    explicit collapse is remembered. A missing state file used to mean collapsed,
    so a fresh machine drew a panel nobody could read."""
    from jev_driver import browser

    assert browser.hud_open() is True, "no saved state must default to visible"
    browser.save_hud_open(False)
    assert browser.hud_open() is False
    browser.save_hud_open(True)
    assert browser.hud_open() is True


def test_headline_feed_is_not_a_loading_shell():
    from jev_driver.readiness import page_is_shell

    feed = (
        "Explore\nTrending\nNews\nGoogle Launches First AI Satellite with Tensor Chips Next Week\n"
        "8 hours ago · News\nMasterpiece Classic returns with a new season this fall"
    )
    assert page_is_shell(feed) is False
    assert page_is_shell("Home\nExplore\nNotifications\nMessages") is True
    loading = "To view keyboard shortcuts, press question mark\nView keyboard shortcuts\nExplore"
    assert page_is_shell(loading) is True


def test_top_done_is_refused_when_the_run_navigated_somewhere_unrelated(monkeypatch):
    """The navigation bypass used to read "the run reached a new page" as "the run
    reached the right page". Those are different claims, and this fixture is the
    difference: the run navigated from String_trimmer to Husqvarna_Group, which is
    not what "Like the first post" asked for, so the DONE is not corroborated by
    the navigation and must not end the run. M7 was this shape at scale -- one
    click onto an event page, DONE at 0.56, accepted because the path differed.
    """
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = _bare_agent()
    agent._start_url = "https://en.wikipedia.org/wiki/String_trimmer"
    agent._weak_done = 0
    text = "Husqvarna Group\nHusqvarna AB is a Swedish manufacturer of outdoor power products."
    agent.state["page"] = {"url": "https://en.wikipedia.org/wiki/Husqvarna_Group", "text": text, "actions": []}
    decision = {"choice": "DONE", "operation_probabilities": {"DONE": 0.36, "CLICK": 0.29, "WAIT": 0.26}}
    agent.state["decision"] = decision

    snap = agent._finish_gate()

    assert snap is not None
    assert agent.state["decision"] is None


def test_same_link_is_not_followed_twice_but_next_is(monkeypatch):
    monkeypatch.setattr("jev_driver.drive_agent.write_event", lambda event: None)
    agent = _bare_agent()
    agent.state["goal"] = 'Click the "Husqvarna" link'
    first = {"url": "https://w.test/wiki/String_trimmer", "scroll": {"x": 0, "y": 0}}
    second = {"url": "https://w.test/wiki/Husqvarna_Group", "scroll": {"x": 0, "y": 0}}
    link = {"kind": "click", "node": 1, "label": "Husqvarna", "rect": {"x": 1, "y": 1}}
    agent._remember_click(link, first, second["url"])
    assert agent._would_undo({**link, "node": 9}, second) is True
    assert agent.state["stop_reason"] == "already_followed"

    agent = _bare_agent()
    agent.state["goal"] = "Open the results"
    nxt = {"kind": "click", "node": 1, "label": "Next", "rect": {"x": 1, "y": 1}}
    agent._remember_click(nxt, first, second["url"])
    assert agent._would_undo({**nxt, "node": 9}, second) is False


def test_target_labels_clip_to_cli_width():
    from jev_driver.drive_agent import label_of
    from plugin.core.trace import target_labels as _target_labels

    long = "[3] " + "L" * 100 + "; role=button"
    out = _target_labels({"operation": "CLICK", "request": {"questions": {"click_target": {"criteria": {"3": long}}}}})
    assert out == {"3": "L" * 80}
    # HUD width stays narrower; both widths are deliberate, not interchangeable.
    assert label_of(long, "3", 60) == "L" * 60
    assert label_of(long, "3", 80) == "L" * 80
