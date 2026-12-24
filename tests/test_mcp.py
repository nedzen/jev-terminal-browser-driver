"""The MCP server and the result an agent gets back."""

import io
import json
import threading

import pytest

from jev_driver import mcp, runner
from jev_driver.result import NEXT, drive_result


class FakeCall:
    """A tool call that runs until released or cancelled."""

    made = []

    def __init__(self, debug):
        self.cancelled, self.release, self.started = False, threading.Event(), threading.Event()
        FakeCall.made.append(self)

    def cancel(self):
        self.cancelled = True
        self.release.set()

    def drive(self, args):
        self.started.set()
        self.release.wait(5)
        return {"status": "done"}

    def read(self, args):
        if args.get("boom"):
            raise KeyError("secret")
        return {"status": "error", "error": "nope"}


def _request(msg_id, method, **params):
    return json.dumps({"jsonrpc": "2.0", "id": msg_id, "method": method, "params": params})


def _serve(*lines):
    out = io.StringIO()
    FakeCall.made = []
    server = mcp.Server(iter(lines), out, FakeCall)
    assert server.serve() == 0
    return [json.loads(line) for line in out.getvalue().splitlines()]


def _finish_reads(lines):
    """Serve, but hold end-of-input until the queued calls have answered."""

    def feed():
        yield from lines
        deadline = threading.Event()
        while server._calls and not deadline.wait(0.005):
            pass

    out = io.StringIO()
    server = mcp.Server(feed(), out, FakeCall)
    server.serve()
    return [json.loads(line) for line in out.getvalue().splitlines()]


def test_the_agent_is_told_the_browser_opens_by_itself():
    reply = _serve(_request(1, "initialize", protocolVersion="2025-06-18"))[0]["result"]
    assert reply["protocolVersion"] == "2025-06-18"
    assert "do not check whether the terminal is supported" in reply["instructions"]


def test_the_tools_stay_cheap_to_carry():
    """Every agent pays for this list on every turn."""
    assert [tool["name"] for tool in mcp.TOOLS] == ["drive", "read"]
    assert len(json.dumps(mcp.TOOLS)) + len(mcp.INSTRUCTIONS) < 4000


@pytest.mark.parametrize(
    ("line", "code"),
    [("{not json", mcp.PARSE_ERROR), ("[]", mcp.INVALID_REQUEST), (_request(1, "nope"), mcp.METHOD_NOT_FOUND),
     (_request(1, "tools/call", name="click"), mcp.INVALID_PARAMS),
     (_request(1, "tools/call", name="read", arguments=[1]), mcp.INVALID_PARAMS)],
)
def test_bad_input_is_answered_and_the_server_keeps_serving(line, code):
    first, second = _serve(line, _request(2, "ping"))
    assert first["error"]["code"] == code and second["result"] == {}


def test_a_crashing_tool_reports_an_error_without_its_message():
    reply = _finish_reads([_request(1, "tools/call", name="read", arguments={"boom": 1})])[0]
    assert reply["error"]["code"] == mcp.INTERNAL_ERROR and "secret" not in json.dumps(reply)


def test_a_failed_call_is_marked_as_an_error():
    assert _finish_reads([_request(1, "tools/call", name="read")])[0]["result"]["isError"] is True


def test_a_ping_is_answered_while_the_browser_works():
    replies = _serve(_request(1, "tools/call", name="drive", arguments={"goal": "g"}), _request(2, "ping"))
    assert replies[0]["id"] == 2


def test_cancel_stops_the_call_and_sends_no_result():
    cancel = json.dumps({"jsonrpc": "2.0", "method": "notifications/cancelled", "params": {"requestId": 1}})
    drive = _request(1, "tools/call", name="drive", arguments={"goal": "g"})

    def feed():
        yield drive
        assert FakeCall.made[-1].started.wait(5)  # cancel a call that is already working
        yield cancel
        yield _request(2, "ping")

    replies = _finish_reads(feed())
    assert [reply["id"] for reply in replies] == [2]


def test_a_client_that_goes_away_takes_its_running_call_with_it():
    _serve(_request(1, "tools/call", name="drive", arguments={"goal": "g"}))
    assert FakeCall.made[0].cancelled


@pytest.mark.parametrize(("value", "expected"), [(None, 20), ("5.0", 5), (5.0, 5), (500, 40), (0, 1), ("many", 20)])
def test_numbers_are_clamped_not_rejected(value, expected):
    assert runner.number(value, 1, 40, 20) == expected


def _child(monkeypatch, code):
    monkeypatch.setattr(runner.sys, "executable", "/bin/sh")
    real = runner.subprocess.Popen
    monkeypatch.setattr(runner.subprocess, "Popen", lambda argv, **kw: real(["/bin/sh", "-c", code], **kw))


def test_a_crashed_driver_is_an_error_with_its_last_words(monkeypatch):
    _child(monkeypatch, "echo Boom >&2; exit 3")
    result = runner.Call().drive({"goal": "g"})
    assert result["status"] == "error" and "Boom" in result["error"]


def test_a_hung_driver_is_killed_and_keeps_what_it_did(monkeypatch):
    _child(monkeypatch, """echo '{"status": "ready", "last_action": "Go", "url": "u"}'; sleep 30""")
    monkeypatch.setattr(runner, "KILL_AFTER_S", 0.3)
    result = runner.Call().drive({"goal": "g"})
    assert (result["error"], result["actions"], result["next"]) == ("timeout", ["Go"], NEXT["time_budget"])


def test_an_opening_failure_tells_the_agent_not_to_guess_about_the_terminal(monkeypatch):
    _child(monkeypatch, """echo '{"status": "error", "reason": "no_browser", "error": "split: denied"}'; exit 1""")
    for tool in (runner.Call().read, runner.Call().drive):
        result = tool({"goal": "g"})
        assert result["error"] == "split: denied" and "Do not guess" in result["next"]


@pytest.mark.parametrize("reason", ["model_blocked", "max_steps", "stale_page", "weak_done"])
def test_every_stop_says_what_to_do_next(reason):
    result = drive_result([{"status": "blocked", "reason": reason, "last_action": "BLOCKED", "page_text": "Log in"}])
    assert (result["status"], result["next"], result["page_text"]) == ("blocked", NEXT[reason], "Log in")


def test_a_done_run_carries_no_failure_words():
    finished = {"status": "done", "last_action": "DONE", "url": "u"}
    result = drive_result([{"status": "ready", "last_action": "Go"}, finished])
    assert result == {"status": "done", "url": "u", "actions": ["Go"], "next": NEXT["done"]}


def test_a_drive_that_only_scrolled_points_to_read():
    """Haiku scrolled CoinMarketCap with twelve drives for what one read collects."""
    scrolls = [{"status": "ready", "last_action": "Scroll down"}] * 3
    done = {"status": "done", "last_action": "DONE"}
    assert drive_result([*scrolls, done])["next"] == NEXT["scroll_only"]
    assert drive_result([*scrolls, {"status": "ready", "last_action": "Next page"}, done])["next"] == NEXT["done"]
