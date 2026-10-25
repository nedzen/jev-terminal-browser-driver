"""Hydration, scaled scroll, DriveAgent guard, degenerate flag, HUD. No live browser."""

from pathlib import Path
from unittest.mock import Mock

from jev_driver.browser import Browser, browser_operation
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


