"""Plugin handler subprocess contract. No Hermes, no live browser."""

import json
import subprocess
import sys
import types
from pathlib import Path
from unittest.mock import Mock

import pytest

import plugin
from jev_driver.cli import tick_record
from plugin import handler
from plugin.core import env as core_env


class FakeProc:
    def __init__(self, stdout="", returncode=0, timeout=False, stderr=""):
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.timeout = timeout
        self.pid = 4242
        self.killed = False

    def communicate(self, timeout=None):
        if self.timeout:
            self.timeout = False
            raise subprocess.TimeoutExpired(cmd="drive", timeout=timeout)
        return self.stdout, self.stderr

    def poll(self):
        return self.returncode

    def terminate(self):
        self.killed = True

    def kill(self):
        self.killed = True


@pytest.fixture(autouse=True)
def home(monkeypatch, tmp_path):
    (tmp_path / "scripts").mkdir()
    (tmp_path / "scripts" / "drive.py").write_text("# drive\n")
    (tmp_path / "fixtures").mkdir()
    (tmp_path / "fixtures" / "click.html").write_text("<a>Widget</a>")
    monkeypatch.setenv("WWWDRIVE_HOME", str(tmp_path))
    # core.env owns the constant; the handler only re-exports it, so patching
    # the handler's copy would leave the writer reading the real ~/.cache.
    monkeypatch.setattr(core_env, "LOG_DIR", tmp_path / "logs")
    return tmp_path


def test_happy_path_aggregates_ticks(home):
    stdout = "\n".join(
        [
            json.dumps(
                {
                    "event": "browser",
                    "source": "terminal-browser",
                    "cdp_url": "ws://127.0.0.1:9/devtools/browser/x",
                    "auto_launched": False,
                }
            ),
            json.dumps(
                {
                    "status": "ready",
                    "url": "file:///click.html",
                    "last_action": "Widget",
                    "usage": {"input_tokens": 10, "output_tokens": 2, "cost": 0.001},
                }
            ),
            json.dumps(
                {
                    "status": "done",
                    "url": "file:///click.html#widget",
                    "last_action": "DONE",
                    "usage": {"input_tokens": 5, "output_tokens": 1, "cost": 0.0005},
                }
            ),
        ]
    )
    proc = FakeProc(stdout=stdout, returncode=0)
    result = handler.run_drive({"goal": "Click Widget"}, popen=lambda *a, **k: proc)
    assert result["success"] is True
    assert result["status"] == "done"
    assert result["final_url"].endswith("#widget")
    assert result["actions"] == ["Widget", "DONE"]
    assert result["ticks"] == 2
    assert result["usage"]["input_tokens"] == 15
    assert result["browser"]["source"] == "terminal-browser"


def test_missing_drive_does_not_spawn(monkeypatch, tmp_path):
    """No importable driver and no checkout: refuse before a browser or a spawn."""
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("WWWDRIVE_HOME", str(empty))
    monkeypatch.setattr(handler, "_module_available", lambda name: False)
    popen = Mock(side_effect=AssertionError("must not spawn"))
    result = handler.run_drive({"goal": "x"}, popen=popen)
    assert result["success"] is False
    assert "driver not installed" in result["error"]
    popen.assert_not_called()


def test_timeout_kills_process_group(home):
    kills = []
    proc = FakeProc(timeout=True)

    def kill(p):
        kills.append(p.pid)
        p.killed = True
        p.returncode = -9

    result = handler.run_drive({"goal": "Click", "timeout_s": 1}, popen=lambda *a, **k: proc, kill_group=kill)
    assert result["status"] == "blocked"
    assert result["error"] == "timeout"
    assert result["success"] is False
    assert kills == [4242]


def test_schema_is_openai_function_shape():
    schema = plugin.SCHEMA
    assert schema["name"] == "drive"
    assert schema["description"]
    assert schema["parameters"]["type"] == "object"
    assert "goal" in schema["parameters"]["required"]
    assert "goal" in schema["parameters"]["properties"]


def test_schema_accepts_watch_and_passes_argv(home):
    assert plugin.SCHEMA["parameters"]["properties"]["watch"]["type"] == "boolean"
    captured = {}

    def popen(argv, **kwargs):
        captured["argv"] = argv
        return FakeProc(stdout=json.dumps({"status": "done", "url": "x"}), returncode=0)

    handler.run_drive({"goal": "g", "watch": True}, popen=popen)
    assert "--watch" in captured["argv"]
    assert "--url" not in captured["argv"]


def test_page_text_truncated_on_final_tick_only():
    snap = {
        "status": "ready",
        "page": {"url": "https://example.test/", "text": "x" * 3000},
        "history": [],
        "decisions": [],
    }
    ready = tick_record(snap)
    assert "page_text" not in ready
    snap["status"] = "done"
    done = tick_record(snap)
    assert done["page_text"] == "x" * 2000


def test_compact_result_passes_page_text():
    rows = [
        {"status": "done", "url": "file:///x", "page_text": "hello widget"},
    ]
    out = handler.compact_result(rows, 0)
    assert out["page_text"] == "hello widget"


def test_compact_result_passes_continuity_meta():
    rows = [
        {
            "event": "browser",
            "source": "agent-browser-daemon",
            "continuity": "dropped:stale-id",
        },
        {"status": "done", "url": "https://example.test/"},
    ]
    out = handler.compact_result(rows, 0)
    assert out["browser"]["continuity"] == "dropped:stale-id"


def test_tui_run_does_not_open_desktop_preview(monkeypatch, home):
    calls = []
    dui = types.ModuleType("tools.desktop_ui")
    tools = types.ModuleType("tools")

    def emit_or_error(*args, **kwargs):
        calls.append(args)
        raise AssertionError("desktop preview is out of TUI-only scope")

    dui.emit_or_error = emit_or_error
    tools.desktop_ui = dui
    monkeypatch.setitem(sys.modules, "tools", tools)
    monkeypatch.setitem(sys.modules, "tools.desktop_ui", dui)
    proc = FakeProc(stdout=json.dumps({"status": "done", "url": "x", "why": "done"}), returncode=0)
    result = handler.run_drive({"goal": "g", "url": "https://example.test/widget"}, popen=lambda *a, **k: proc)
    assert calls == []
    assert result["success"] is True


def test_compact_result_keeps_debug_insights():
    out = handler.compact_result(
        [
            {"event": "browser", "source": "terminal-browser"},
            {
                "status": "ready",
                "url": "file:///click.html",
                "last_action": "Widget",
                "why": "CLICK Widget (page changed)",
                "insight": {"operation": "CLICK", "target": "Widget", "why": "CLICK Widget (page changed)"},
            },
            {
                "status": "done",
                "url": "file:///click.html#widget",
                "last_action": "DONE",
                "why": "Model chose DONE.",
                "insight": {"operation": "DONE", "why": "Model chose DONE."},
            },
        ],
        0,
    )
    assert out["why"] == "Model chose DONE."
    assert [row["operation"] for row in out["insights"]] == ["CLICK", "DONE"]
    assert out["browser"]["visibility"] == "terminal-browser-pane"


def test_out_of_range_budgets_rejected_before_spawn(home):
    spawned = []
    (home / "scripts" / "read.py").write_text("# read\n")

    def popen(argv, **kwargs):
        spawned.append(argv)
        return FakeProc(stdout=json.dumps({"status": "done", "url": "x"}), returncode=0)

    out = handler.run_drive({"goal": "g", "max_steps": 99, "timeout_s": 9999}, popen=popen)
    assert spawned == []
    assert out["status"] == "error"
    assert out["stopped_reason"] == "error"
    assert "max_steps must be an integer 1..30" in out["error"]

    out = handler.run_drive({"goal": "g", "max_steps": 1.5}, popen=popen)
    assert spawned == []
    assert "max_steps must be an integer" in out["error"]

    # Integral floats are accepted for JSON cross-adapter parity (TS accepts 12.0).
    handler.run_drive({"goal": "g", "max_steps": 12.0}, popen=popen)
    argv = spawned[-1]
    assert argv[argv.index("--max-steps") + 1] == "12"
    spawned.clear()

    out = handler.run_drive({"goal": "g", "timeout_s": 0}, popen=popen)
    assert spawned == []
    assert "timeout_s must be an integer" in out["error"]

    out = handler.run_read({"scrolls": 99}, popen=popen)
    assert spawned == []
    assert "scrolls must be an integer 0..15" in out["error"]


def test_valid_budgets_pass_through(home):
    captured = {}

    def popen(argv, **kwargs):
        captured["argv"] = argv
        return FakeProc(stdout=json.dumps({"status": "done", "url": "x"}), returncode=0)

    handler.run_drive({"goal": "g", "max_steps": 30, "timeout_s": 900}, popen=popen)
    assert captured["argv"][captured["argv"].index("--max-steps") + 1] == "30"


def test_read_background_attach_forwarded(home):
    (home / "scripts" / "read.py").write_text("# read\n")
    captured = {}

    def popen(argv, **kwargs):
        captured["argv"] = argv
        return FakeProc(stdout=json.dumps({"success": True, "url": "x"}), returncode=0)

    out = handler.run_read(
        {"background": True, "cdp_url": "http://127.0.0.1:1"}, popen=popen
    )
    assert "--background" in captured["argv"]
    assert captured["argv"][captured["argv"].index("--cdp") + 1] == "http://127.0.0.1:1"
    assert out["url"] == "x"

    # No CDP URL without explicit background attach.
    handler.run_read({"cdp_url": "http://127.0.0.1:1"}, popen=popen)
    assert "--cdp" not in captured["argv"]


def test_result_carries_verification_and_stop_taxonomy(home):
    done = handler.compact_result([{"status": "done", "url": "x"}], 0)
    assert done["verified"] is None
    assert done["outcome_verification"].startswith("unverified")
    assert done["stopped_reason"] == "model_done"

    budget = handler.compact_result([{"status": "blocked", "url": "x", "reason": "max_steps"}], 1)
    assert budget["stopped_reason"] == "action_budget"
    assert budget["reason"] == "max_steps"  # granular detail preserved
    assert budget["verified"] is None
    assert budget["outcome_verification"] == "not_applicable"

    blocked = handler.compact_result([{"status": "blocked", "url": "x"}], 1)
    assert blocked["stopped_reason"] == "model_blocked"

    # Quarantine cleared the tab and no url was passed — not a model BLOCKED.
    no_page = handler.compact_result(
        [{"status": "blocked", "error": "no remembered tab", "reason": "no_page"}], 1
    )
    assert no_page["stopped_reason"] == "no_page"
    assert no_page["reason"] == "no_page"


def test_page_text_capped(home):
    out = handler.compact_result([{"status": "done", "url": "x", "page_text": "y" * 5000}], 0)
    assert len(out["page_text"]) == handler.PAGE_TEXT_LIMIT


def test_final_view_surfaced_in_compact_result(home):
    probe = {"page_changed_since_decision": False, "url": "x", "title": "T"}
    out = handler.compact_result([{"status": "done", "url": "x", "final_view": probe}], 0)
    assert out["final_view"] == probe
    out = handler.compact_result([{"status": "blocked", "url": "x"}], 1)
    assert "final_view" not in out


def test_omitted_actions_surfaced_in_compact_result(home):
    """Reviewer PR #10 M1: omitted_actions must reach MCP/Hermes clients
    through compact_result, not die in the handler."""
    out = handler.compact_result([{"status": "blocked", "url": "x", "omitted_actions": 50}], 1)
    assert out["omitted_actions"] == 50
    out = handler.compact_result([{"status": "done", "url": "x"}], 0)
    assert "omitted_actions" not in out


def test_drive_schema_has_no_control_driving_params():
    forbidden = {"selector", "index", "coordinate", "coordinates", "xpath", "css", "script", "js", "javascript"}
    drive_params = set(plugin.SCHEMA["parameters"]["properties"])
    assert drive_params & forbidden == set()
    assert "goal" in plugin.SCHEMA["parameters"]["required"]
    # read.script is the deliberate read-only exception: evaluated in-page,
    # never drives input. Nothing else script-like may exist on either tool.
    read_params = set(plugin.READ_SCHEMA["parameters"]["properties"])
    assert (read_params & forbidden) <= {"script"}


def test_cli_stdout_carries_only_json():
    for path in ("jev_driver/cli.py", "scripts/drive.py", "scripts/read.py", "jev_driver/page_read.py"):
        for lineno, line in enumerate(Path(path).read_text().splitlines(), 1):
            stripped = line.strip()
            if stripped.startswith("print(") and "file=sys.stderr" not in stripped:
                assert "json.dumps" in stripped, f"{path}:{lineno} prints non-JSON to stdout"


def test_debug_setting_ignores_the_model_flag():
    assert "debug" not in plugin.SCHEMA["parameters"]["properties"]
    assert plugin.apply_debug_setting({"goal": "g", "debug": False}, True)["debug"] is True
    assert plugin.apply_debug_setting({"goal": "g", "debug": True}, False)["debug"] is False


def test_read_expression_scrolls_then_runs_the_body():
    from jev_driver.page_read import read_expression

    outline = read_expression(None, 2)
    assert "scrollBy" in outline
    assert "outline" in outline
    scripted = read_expression("return document.title", 99)
    assert "return document.title" in scripted
    assert "i < 15" in scripted
    assert "\\n" not in scripted
    assert "return \n" not in outline


def test_blocked_row_error_reaches_the_agent(home):
    out = handler.compact_result([{"status": "blocked", "error": "No page to reuse. Pass url."}], 1)
    assert out["error"] == "No page to reuse. Pass url."


def test_timeout_is_logged_by_the_handler(home):
    handler.run_drive({"goal": "g"}, popen=lambda argv, **kw: FakeProc(timeout=True), kill_group=lambda proc: None)
    rows = [json.loads(line) for line in (home / "logs" / "drive.jsonl").read_text().splitlines()]
    assert rows[-1]["event"] == "handler"
    assert rows[-1]["tool"] == "drive"
    assert "timeout" in rows[-1]["error"]


def test_driver_home_walks_up_to_drive_py(monkeypatch):
    monkeypatch.delenv("WWWDRIVE_HOME", raising=False)
    monkeypatch.delenv("JEV_DRIVER_HOME", raising=False)
    assert (handler.driver_home() / "scripts" / "drive.py").is_file()


def test_legacy_driver_home_var_still_resolves(home, monkeypatch):
    """Pre-1.0 client configs set JEV_DRIVER_HOME; the rename must not break them."""
    monkeypatch.delenv("WWWDRIVE_HOME", raising=False)
    monkeypatch.setenv("JEV_DRIVER_HOME", str(home))
    assert handler.driver_home() == home


def test_wwwdrive_home_wins_over_the_legacy_var(home, monkeypatch, tmp_path):
    other = tmp_path / "other"
    (other / "scripts").mkdir(parents=True)
    monkeypatch.setenv("WWWDRIVE_HOME", str(other))
    monkeypatch.setenv("JEV_DRIVER_HOME", str(home))
    assert handler.driver_home() == other


def test_handler_and_driver_share_one_log_dir(monkeypatch):
    """Both writers append to the same file, so they must agree on the directory."""
    from jev_driver import runlog

    monkeypatch.undo()  # drop the fixture's tmp LOG_DIR: read both import-time defaults
    assert handler.LOG_DIR == runlog.LOG_DIR == Path.home() / ".cache" / "wwwdrive"


def test_read_script_forms_all_return_a_value():
    from jev_driver.page_read import read_page

    class Page:
        def __init__(self):
            self.calls = []

        def call(self, method, **params):
            expression = params["expression"]
            self.calls.append(expression)
            if "await (return" in expression or "await (const" in expression:
                return {"exceptionDetails": {"exception": {"description": "SyntaxError: Unexpected token"}}}
            return {"result": {"value": {"json": "1"}}}

        def evaluate(self, expression):
            return "https://example.test/"

    for script in ("document.title", "() => 1", "return 1", "const a = 1; return a"):
        page = Page()
        assert read_page(page, script, 0)["data"] == 1
    assert len(page.calls) == 2


def test_a_browser_death_after_ticks_reports_the_drive_own_error(home):
    """Killed mid-drive, the driver prints its reason to stderr and exits 1 with tick
    rows already on stdout. Reading stdout alone answered `blocked, error: null` with
    the last tick's action as `why`: the caller could not tell the browser was gone."""
    stdout = json.dumps({"status": "ready", "url": "https://example.test/", "last_action": "Search"}) + "\n"
    stderr = (
        "wwwdrive: continuity lookup\n"
        '{"status": "blocked", "error": "CDP connection lost during Runtime.evaluate '
        '(WebSocketConnectionClosedException)"}\n'
    )
    proc = FakeProc(stdout=stdout, stderr=stderr, returncode=1)

    result = handler.run_drive({"goal": "g"}, popen=lambda *a, **k: proc)

    assert result["status"] == "blocked"
    assert "CDP connection lost" in (result["error"] or "")
