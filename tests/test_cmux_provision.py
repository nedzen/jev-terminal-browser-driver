"""cmux socket provisioning: the pane is made by cmux, not by terminal-browser
guessing a terminal.

Unit level: the route is chosen on a live socket, the argv is quoted and placed at
the calling workspace, failures are reported, and every entry path reaches the same
provisioner. Ledger reuse lives in test_cmux_ledger.py; live pane placement in
test_cmux_live.py. No browser is driven here.
"""

import json
import subprocess
from pathlib import Path

import pytest
from cmux_support import (
    _adapter_spawn,
    _cmux_close,
    _fake_ready,
    _fake_terminal_browser,
    _provisioned_argv,
    _provisioning_argv,
    _ReachedSpawn,
    _ready,
    _recorded,
    _socket,
    isolated_state,  # noqa: F401 — autouse fixture, imported for pytest
)

from jev_driver import discover as disc

# --- the cmux route is taken when, and only when, a socket is there ---


def test_a_cmux_socket_makes_the_pane_instead_of_guessing_a_terminal(monkeypatch, tmp_path):
    """The bug: the adapter chain resolves to herdr and nests the browser. cmux is asked first."""
    _socket(monkeypatch, tmp_path)
    binary = _fake_terminal_browser(monkeypatch, tmp_path)
    seen = _recorded(monkeypatch)
    _fake_ready(monkeypatch)

    found = disc._provision_terminal_browser("https://example.test/")

    # cmux made the split; terminal-browser only ran as the new pane's command.
    assert seen["argv"][:3] == ["/bin/cmux", "new-split", "right"]
    assert "--split" not in seen["argv"], "the new pane already exists; terminal-browser must not split again"
    assert seen["argv"][-2:] == ["--command", f"{binary} open https://example.test/"]
    assert found.auto_launched is True


def test_the_cmux_path_keeps_herdr_vars_out_of_the_child(monkeypatch, tmp_path):
    """Scrubbing is what stops a nested terminal-browser re-entering the herdr adapter."""
    _socket(monkeypatch, tmp_path)
    _fake_terminal_browser(monkeypatch, tmp_path)
    seen = _recorded(monkeypatch)
    monkeypatch.setenv("HERDR_PANE_ID", "wJ:p2T")
    monkeypatch.setenv("HERDR_ENV", "1")
    _fake_ready(monkeypatch)

    disc._provision_terminal_browser("https://example.test/")

    assert not any(key.startswith("HERDR_") for key in seen["env"])
    assert seen["env"]["CMUX_SOCKET_PATH"], "kept: cmux needs to know where its own socket is"


def test_the_split_is_addressed_to_the_calling_workspace(monkeypatch, tmp_path):
    _socket(monkeypatch, tmp_path, workspace="ws-42")
    _fake_terminal_browser(monkeypatch, tmp_path)
    seen = _recorded(monkeypatch)
    _fake_ready(monkeypatch)

    disc._provision_terminal_browser("https://example.test/")

    argv = seen["argv"]
    assert argv[argv.index("--workspace") + 1] == "ws-42"


def test_a_url_cannot_inject_a_second_command_into_the_new_pane(monkeypatch, tmp_path):
    """cmux runs --command through a shell, so the URL must be quoted, not pasted."""
    _socket(monkeypatch, tmp_path)
    binary = _fake_terminal_browser(monkeypatch, tmp_path)
    seen = _recorded(monkeypatch)
    _fake_ready(monkeypatch)

    disc._provision_terminal_browser("https://example.test/; rm -rf /")

    command = seen["argv"][seen["argv"].index("--command") + 1]
    assert command == f"{binary} open 'https://example.test/; rm -rf /'"


def test_provision_routes_on_the_cmux_context_alone(monkeypatch, tmp_path):
    """The branch itself: socket present -> cmux, absent -> terminal-browser.

    The other tests each pin one route's argv; this one pins the decision between
    them, so a delegation that is deleted, inverted, or made unconditional fails
    here even though the route tests could still pass on their own.
    """
    _fake_terminal_browser(monkeypatch, tmp_path)
    routes = []
    monkeypatch.setattr(
        disc, "_provision_via_cmux", lambda url, context, **kw: routes.append(("cmux", context)) or _ready()
    )
    monkeypatch.setattr(disc, "_terminal_browser_discovery", lambda: routes.append(("adapter", None)) or _ready())

    # No CMUX_SOCKET_PATH at all: the adapter route, which parses an instance record.
    monkeypatch.setattr(disc, "_instance_record_port", lambda text: 40005)
    disc._provision_terminal_browser("https://example.test/")

    # Socket present: the cmux route, with the context handed through.
    context = _socket(monkeypatch, tmp_path, workspace="ws-7")
    disc._provision_terminal_browser("https://example.test/")

    assert [name for name, _payload in routes] == ["adapter", "cmux"]
    assert routes[1][1]["workspace"] == "ws-7"
    assert routes[1][1]["socket_path"] == context
    assert routes[0][1] is None  # the adapter route takes no context


def test_a_stale_socket_still_routes_to_the_adapter(monkeypatch, tmp_path):
    """The branch reads a *live* socket, not merely an exported variable."""
    monkeypatch.setenv("CMUX_SOCKET_PATH", str(tmp_path / "not-here.sock"))
    _fake_terminal_browser(monkeypatch, tmp_path)
    routes = []
    monkeypatch.setattr(disc, "_provision_via_cmux", lambda *a, **k: routes.append("cmux"))
    monkeypatch.setattr(disc, "_instance_record_port", lambda text: 40007)
    monkeypatch.setattr(disc, "browser_websocket_url", lambda port: f"ws://127.0.0.1:{port}/devtools/browser/a")
    monkeypatch.setattr(disc.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))

    disc._provision_terminal_browser("https://example.test/")

    assert routes == [], "a socket path that does not exist is not a cmux context"


def test_without_a_socket_the_adapter_path_still_runs(monkeypatch, tmp_path):
    """Non-cmux terminals keep the terminal-browser split; nothing regresses."""
    binary = _fake_terminal_browser(monkeypatch, tmp_path)
    seen = _recorded(monkeypatch, stdout=json.dumps({"cdpPort": 40002}))
    monkeypatch.setattr(disc, "browser_websocket_url", lambda port: f"ws://127.0.0.1:{port}/devtools/browser/a")

    found = disc._provision_terminal_browser("https://example.test/")

    assert _adapter_spawn(seen) == [binary, "open", "https://example.test/", "--split", "right", "--no-merge"]
    assert found.auto_launched is True


def test_a_stale_socket_path_falls_through_to_the_adapter_path(monkeypatch, tmp_path):
    """An exported socket that no longer exists means cmux is gone, not that cmux is unusable."""
    monkeypatch.setenv("CMUX_SOCKET_PATH", str(tmp_path / "gone.sock"))
    assert disc.cmux_context() is None

    binary = _fake_terminal_browser(monkeypatch, tmp_path)
    seen = _recorded(monkeypatch, stdout=json.dumps({"cdpPort": 40003}))
    monkeypatch.setattr(disc, "browser_websocket_url", lambda port: f"ws://127.0.0.1:{port}/devtools/browser/a")

    disc._provision_terminal_browser("https://example.test/")

    assert _adapter_spawn(seen)[:2] == [binary, "open"]


def test_cmux_context_never_exposes_the_socket_capability(monkeypatch, tmp_path):
    """A credential must not travel through a value that could reach a log or an error."""
    path = _socket(monkeypatch, tmp_path)
    monkeypatch.setenv("CMUX_SOCKET_CAPABILITY", "v1.supersecret")
    monkeypatch.setenv("CMUX_SOCKET_PASSWORD", "hunter2")

    context = disc.cmux_context()
    dumped = json.dumps(context)

    assert context["socket_path"] == path
    assert "supersecret" not in dumped
    assert "hunter2" not in dumped
    assert "CAPABILITY" not in dumped
    assert "PASSWORD" not in dumped


def test_a_cmux_failure_is_reported_not_swallowed(monkeypatch, tmp_path):
    _socket(monkeypatch, tmp_path)
    _fake_terminal_browser(monkeypatch, tmp_path)

    def run(argv, **kwargs):
        return subprocess.CompletedProcess(argv, 1, "", "cmux: no such workspace")

    monkeypatch.setattr(disc.subprocess, "run", run)

    with pytest.raises(disc.WatchUnavailable, match="no such workspace"):
        disc._provision_terminal_browser("https://example.test/")


def test_a_pane_that_never_becomes_ready_is_a_failure_not_a_hidden_browser(monkeypatch, tmp_path):
    _socket(monkeypatch, tmp_path)
    _fake_terminal_browser(monkeypatch, tmp_path)
    _recorded(monkeypatch)
    monkeypatch.setattr(disc, "_terminal_browser_discovery", lambda: None)
    monkeypatch.setattr(disc, "_daemon_db_discovery", lambda: None)
    monkeypatch.setattr(disc.time, "sleep", lambda seconds: None)

    with pytest.raises(disc.WatchUnavailable, match="did not become ready"):
        disc._provision_terminal_browser("https://example.test/")


def test_no_cmux_cli_on_path_is_reported_clearly(monkeypatch, tmp_path):
    _socket(monkeypatch, tmp_path)
    _fake_terminal_browser(monkeypatch, tmp_path)
    monkeypatch.setattr(disc, "_resolve_cmux", lambda: None)

    with pytest.raises(disc.WatchUnavailable, match="cmux CLI is not on PATH"):
        disc._provision_terminal_browser("https://example.test/")


def test_cmux_close_retries_with_force_when_the_surface_has_a_running_process(monkeypatch):
    """The refusal cmux gives on a healthy run must not be read as a permanent no."""
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        if "--force" in argv:
            return subprocess.CompletedProcess(argv, 0, "", "")
        refusal = "Error: confirmation_required: Surface has a running process; retry with force=true"
        return subprocess.CompletedProcess(argv, 1, "", refusal)

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "ws-1")

    assert _cmux_close("surface:7") is None
    assert "--force" not in calls[0]
    assert calls[1] == ["cmux", "close-surface", "--surface", "surface:7", "--workspace", "ws-1", "--force"]


def test_cmux_close_does_not_force_over_an_unrelated_refusal(monkeypatch):
    """Only the documented confirmation hint earns a force retry."""
    calls = []

    def fake_run(argv, **kwargs):
        calls.append(list(argv))
        return subprocess.CompletedProcess(argv, 2, "", "Error: workspace_not_found")

    monkeypatch.setattr(subprocess, "run", fake_run)
    monkeypatch.setenv("CMUX_WORKSPACE_ID", "ws-1")

    complaint = _cmux_close("surface:7")

    assert len(calls) == 1
    assert complaint is not None
    assert "workspace_not_found" in complaint


def test_the_cli_entry_path_provisions_through_cmux(monkeypatch, tmp_path):
    """scripts/drive.py -> cli.main() -> discover()."""
    from jev_driver import cli

    _socket(monkeypatch, tmp_path)
    binary = _fake_terminal_browser(monkeypatch, tmp_path)
    seen = _provisioning_argv(monkeypatch)

    with pytest.raises(_ReachedSpawn):
        cli.main(["--goal", "Open https://example.com and stop", "--url", "https://example.com", "--no-debug"])

    spawn = _provisioned_argv(seen)
    assert spawn[:3] == ["/bin/cmux", "new-split", "right"]
    assert spawn[-2:] == ["--command", f"{binary} open https://example.com"]


def test_the_mcp_entry_path_provisions_through_cmux(monkeypatch, tmp_path):
    """scripts/mcp.py stdio serve() -> handler.run_drive() -> scripts/drive.py -> discover()."""
    from plugin import handler

    _socket(monkeypatch, tmp_path)
    binary = _fake_terminal_browser(monkeypatch, tmp_path)
    seen = _provisioning_argv(monkeypatch)

    class InlinePopen:
        """Runs the handler's own argv through cli.main instead of spawning it.

        The handler's subprocess boundary is what the MCP server and the Hermes
        plugin both go through, so standing in for the spawn keeps that boundary
        real — argv, cwd, and all — while the driver inside it still executes.
        """

        def __init__(self, argv, **kwargs):
            from jev_driver import cli

            assert argv[1] == "-m" and argv[2] == "jev_driver.cli", argv
            self.kwargs = kwargs
            goal = str(argv[argv.index("--goal") + 1])
            url = str(argv[argv.index("--url") + 1])
            # Not wrapped: the sentinel has to leave this constructor so the test
            # can see that the handler's subprocess boundary really was crossed.
            cli.main(["--goal", goal, "--url", url, "--no-debug"])

        def communicate(self, timeout=None):
            return "", ""

        @property
        def returncode(self):
            return 0

    # `popen` is run_drive's own injection seam (its default is bound at def time,
    # so patching the module attribute would not be seen here).
    with pytest.raises(_ReachedSpawn):
        handler.run_drive(
            {"goal": "Open https://example.com and stop", "url": "https://example.com"},
            popen=InlinePopen,
        )

    spawn = _provisioned_argv(seen)
    assert spawn[:3] == ["/bin/cmux", "new-split", "right"]
    assert spawn[-2:] == ["--command", f"{binary} open https://example.com"]


def test_the_read_entry_path_provisions_through_cmux(monkeypatch, tmp_path):
    """jev_driver.read_cli -> discover(). The third caller, same module."""
    from jev_driver import read_cli as read_entry  # noqa: PLC0415

    _socket(monkeypatch, tmp_path)
    _fake_terminal_browser(monkeypatch, tmp_path)
    seen = _provisioning_argv(monkeypatch)

    with pytest.raises(_ReachedSpawn):
        read_entry.main(["--url", "https://example.com", "--no-debug"])

    assert _provisioned_argv(seen)[:3] == ["/bin/cmux", "new-split", "right"]


def test_every_caller_goes_through_the_one_discover_module():
    """The structural reason the three entry paths cannot diverge.

    `cdp.connect` and `cdp.http_origin` import `discover` lazily from inside the
    function body, so they are checked by reading the module source: that is the
    only place the binding exists.
    """
    from jev_driver import cdp, cli
    from jev_driver import read_cli as read_entry  # noqa: PLC0415

    assert cli.discover is disc.discover
    assert read_entry.discover is disc.discover
    cdp_source = Path(cdp.__file__).read_text()
    assert "from .discover import LAST, discover" in cdp_source
    assert "from .discover import LAST" in cdp_source
