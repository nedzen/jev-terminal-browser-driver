"""cmux instance ledger: one pane per session, reused by the next drive.

A provisioned instance is recorded by key/port/pid; the next discover() reuses it
only when all three still match a live browser. The socket route itself is covered
in test_cmux_provision.py.
"""

import subprocess
from unittest.mock import Mock

from cmux_support import (
    _fake_terminal_browser,
    _instance_listing,
    _ledger_write,
    _recorded,
    _socket,
    isolated_state,  # noqa: F401 — autouse fixture, imported for pytest
)

from jev_driver import discover as disc


def test_a_provisioned_instance_is_ledged_with_its_identity(monkeypatch, tmp_path):
    """Key, port and pid together: the port alone cannot prove it is the same process."""
    _socket(monkeypatch, tmp_path, workspace="ws-3")
    monkeypatch.setattr(disc, "list_browsers", lambda: _instance_listing(port=55538, pid=33709))
    monkeypatch.setattr(disc.subprocess, "run", lambda argv, **kw: subprocess.CompletedProcess(argv, 0, "", ""))
    found = disc.Discovery("ws://127.0.0.1:55538/x", "http://127.0.0.1:55538", "terminal-browser")

    disc._remember_instance(found)

    record = disc._read_ledger()
    assert record["key"] == "33709-1"
    assert record["port"] == 55538
    assert record["pid"] == 33709
    assert record["workspace"] == "ws-3"


def test_provisioning_through_cmux_writes_the_ledger(monkeypatch, tmp_path):
    """The wiring, not just the writer: a real cmux provision must leave a record.

    Calling `_remember_instance` directly would still pass if the provisioner
    stopped calling it, so this drives `_provision_via_cmux` and checks the record
    appeared. Without it, deleting the one line that connects the two breaks nothing.
    """
    _socket(monkeypatch, tmp_path, workspace="ws-5")
    _fake_terminal_browser(monkeypatch, tmp_path)
    _recorded(monkeypatch)
    monkeypatch.setattr(disc, "browser_websocket_url", lambda port: f"ws://127.0.0.1:{port}/devtools/browser/x")
    monkeypatch.setattr(disc, "list_browsers", lambda: _instance_listing(port=40001, pid=40001))
    monkeypatch.setattr(
        disc,
        "_terminal_browser_discovery",
        lambda: disc.Discovery("ws://127.0.0.1:40001/x", "http://127.0.0.1:40001", "terminal-browser"),
    )

    assert not disc.LEDGER_PATH.exists()
    disc._provision_via_cmux("https://example.test/", {"workspace": "ws-5", "socket_path": str(tmp_path)})

    record = disc._read_ledger()
    assert record is not None, "provisioning opened a pane but recorded nothing"
    assert (record["port"], record["pid"], record["key"]) == (40001, 40001, "33709-1")


def test_a_ledgered_instance_is_reused_instead_of_a_second_pane(monkeypatch, tmp_path):
    """The whole point: one pane, and the next drive attaches to it.

    Named without the word "live" deliberately. A `-k "not live"` filter deselects
    by substring, so a unit test called `test_a_live_...` is skipped by the very
    command used to run the live checks and to mutation-check the unit ones — and a
    mutation check that silently stops selecting the covering test reports a false
    pass. That happened to this test.
    """
    _ledger_write(monkeypatch, tmp_path)
    monkeypatch.setattr(disc, "list_browsers", _instance_listing)
    monkeypatch.setattr(disc, "browser_websocket_url", lambda port: f"ws://127.0.0.1:{port}/devtools/browser/x")
    provision = Mock(side_effect=AssertionError("must not provision a second pane"))
    monkeypatch.setattr(disc, "_provision_terminal_browser", provision)
    monkeypatch.setattr(disc, "_terminal_browser_discovery", lambda: None)
    monkeypatch.setattr(disc, "_daemon_db_discovery", lambda: None)

    found = disc.discover()

    assert found.http_origin == "http://127.0.0.1:55538"
    assert found.source == "terminal-browser"
    assert found.auto_launched is False, "a reused instance launched nothing"
    provision.assert_not_called()


def test_an_instance_whose_pid_changed_is_not_reused(monkeypatch, tmp_path):
    """A different process on the same port is a different browser. Never drive it."""
    _ledger_write(monkeypatch, tmp_path, pid=33709)
    # No cmux route in this test (after the ledger helper, which installs a
    # fake socket context): the adapter fallback is the subject, and any cmux
    # env would rightly route to the socket instead.
    monkeypatch.delenv("CMUX_SOCKET_PATH", raising=False)
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    monkeypatch.setattr(disc, "list_browsers", lambda: _instance_listing(port=55538, pid=99999))
    monkeypatch.setattr(disc, "browser_websocket_url", lambda port: f"ws://127.0.0.1:{port}/devtools/browser/x")
    monkeypatch.setattr(
        disc,
        "_provision_terminal_browser",
        lambda url, **kw: disc.Discovery("ws://127.0.0.1:60001/x", "http://127.0.0.1:60001", "terminal-browser"),
    )
    monkeypatch.setattr(disc, "_terminal_browser_discovery", lambda: None)
    monkeypatch.setattr(disc, "_daemon_db_discovery", lambda: None)
    monkeypatch.setattr(disc, "_resolve_cmux", lambda: "/bin/cmux")
    monkeypatch.setattr(disc, "resolve_terminal_browser", lambda: "/bin/terminal-browser")

    # Explicit empty env: neither a cmux route nor the herdr refusal may fire
    # here — the adapter fallback is the subject, and the real shell carries
    # both CMUX_* and HERDR_* exports.
    found = disc.discover(env={})

    assert found.http_origin == "http://127.0.0.1:60001", "attached to a stranger's port"


def test_an_instance_that_is_gone_provisions_again(monkeypatch, tmp_path):
    """A dead ledger must send the run back through provisioning, not silently reuse nothing."""
    _ledger_write(monkeypatch, tmp_path)
    # The instance the ledger names is no longer listed: the pane was closed.
    monkeypatch.setattr(disc, "list_browsers", lambda: {"browsers": []})
    monkeypatch.setattr(disc, "_resolve_cmux", lambda: "/bin/cmux")
    monkeypatch.setattr(disc, "resolve_terminal_browser", lambda: "/bin/terminal-browser")
    spawned = []
    monkeypatch.setattr(
        disc.subprocess,
        "run",
        lambda argv, **kw: spawned.append(list(argv)) or subprocess.CompletedProcess(argv, 0, "", ""),
    )

    assert disc._provisioned_instance_discovery() is None

    # The readiness poll answers with the fresh instance, so this stops one poll in.
    monkeypatch.setattr(
        disc,
        "_terminal_browser_discovery",
        lambda: disc.Discovery("ws://127.0.0.1:40008/x", "http://127.0.0.1:40008", "terminal-browser"),
    )
    found = disc._provision_terminal_browser("https://example.test/")

    assert any(argv[:2] == ["/bin/cmux", "new-split"] for argv in spawned), spawned
    assert found.auto_launched is True


def test_a_ledger_from_another_cmux_session_is_ignored(monkeypatch, tmp_path):
    """A pane belongs to the cmux that made it; a foreign record must not satisfy this drive."""
    _ledger_write(monkeypatch, tmp_path, workspace="ws-old")
    monkeypatch.setattr(disc, "list_browsers", _instance_listing)
    monkeypatch.setattr(disc, "browser_websocket_url", lambda port: f"ws://127.0.0.1:{port}/devtools/browser/x")
    monkeypatch.setattr(disc, "_provision_via_cmux", Mock(side_effect=AssertionError("must provision")))

    # A second cmux session on this box: same instance, different socket.
    other = tmp_path / "other-cmux.sock"
    other.write_text("")
    monkeypatch.setenv("CMUX_SOCKET_PATH", str(other))

    assert disc._read_ledger() is None
    assert disc._provisioned_instance_discovery() is None


def test_an_unreadable_ledger_provisions_rather_than_failing(monkeypatch, tmp_path):
    """A corrupt record must cost a pane, never a drive."""
    disc.LEDGER_PATH.parent.mkdir(parents=True, exist_ok=True)
    disc.LEDGER_PATH.write_text("{not json")
    _socket(monkeypatch, tmp_path)

    assert disc._read_ledger() is None
    assert disc._provisioned_instance_discovery() is None


