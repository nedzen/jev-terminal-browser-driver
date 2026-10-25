"""Shared helpers for the cmux provisioning tests: sockets, spawns, ledgers.

Not a test module. Imported by test_cmux_provision.py, test_cmux_ledger.py and
test_cmux_live.py so the three behaviour files do not each carry a copy.
"""

import os
import subprocess

import pytest

from jev_driver import discover as disc

# The ambient cmux session, captured at import — before any fixture clears it — so a
# live check can ask for it back by name.
REAL_SOCKET_PATH = (os.environ.get("CMUX_SOCKET_PATH") or "").strip()
REAL_WORKSPACE = (os.environ.get("CMUX_WORKSPACE_ID") or "").strip()


@pytest.fixture(autouse=True)
def isolated_state(monkeypatch, tmp_path):
    """Every test starts as a non-cmux session, with no ledger, and leaves state as found.

    The CMUX_* variables are cleared so a test about the adapter route cannot be
    satisfied by whichever terminal the suite happens to run inside. The live tests
    below ask for `real_cmux_session` to put them back — see its docstring for why
    that split matters.
    """
    monkeypatch.delenv("CMUX_SOCKET_PATH", raising=False)
    monkeypatch.delenv("CMUX_WORKSPACE_ID", raising=False)
    monkeypatch.setattr(disc, "LEDGER_PATH", tmp_path / "cmux-instance.json")
    monkeypatch.setattr(disc, "LAST", None)
    yield
    disc.LAST = None


def _socket(monkeypatch, tmp_path, *, workspace="ws-1"):
    """A cmux context backed by a socket path that exists."""
    path = tmp_path / "cmux.sock"
    path.write_text("")
    monkeypatch.setenv("CMUX_SOCKET_PATH", str(path))
    if workspace:
        monkeypatch.setenv("CMUX_WORKSPACE_ID", workspace)
    return str(path)


def _recorded(monkeypatch, *, stdout="", returncode=0):
    """A fake subprocess.run that records argv/env instead of touching a terminal.

    Only the provisioning spawn is recorded; `terminal-browser ls` runs around the
    edges (instance lookup, ledger) and is not what these tests are about.
    """
    seen = {}

    def run(argv, **kwargs):
        argv = list(argv)
        seen["argvs"] = seen.get("argvs", []) + [argv]
        if not (len(argv) >= 3 and os.path.basename(str(argv[0])) == "cmux" and argv[1] == "new-split"):
            return subprocess.CompletedProcess(argv, returncode, stdout, "")
        seen["argv"] = argv
        seen["env"] = kwargs.get("env")
        return subprocess.CompletedProcess(argv, returncode, stdout, "")

    monkeypatch.setattr(disc.subprocess, "run", run)
    return seen


def _adapter_spawn(seen):
    """The terminal-browser provisioning spawn, from the recorded sequence."""
    for argv in seen.get("argvs", []):
        if any(str(item) == "open" for item in argv):
            return argv
    raise AssertionError(f"no terminal-browser open spawn; saw {seen.get('argvs')}")


def _fake_terminal_browser(monkeypatch, tmp_path):
    binary = tmp_path / "terminal-browser"
    binary.write_text("#!/bin/sh\n")
    binary.chmod(0o755)
    monkeypatch.setattr(disc, "resolve_terminal_browser", lambda: str(binary))
    monkeypatch.setattr(disc, "_resolve_cmux", lambda: "/bin/cmux")
    return str(binary)


def _fake_ready(monkeypatch, port=40001):
    monkeypatch.setattr(
        disc,
        "_terminal_browser_discovery",
        lambda: disc.Discovery(f"ws://127.0.0.1:{port}/x", f"http://127.0.0.1:{port}", "terminal-browser"),
    )


def _ready():
    return disc.Discovery("ws://127.0.0.1:40006/x", "http://127.0.0.1:40006", "terminal-browser")


# --- reuse: tabs in the instance a previous drive provisioned, never a second pane ---


def _instance_listing(key="33709-1", port=55538, pid=33709):
    """`terminal-browser ls --all --json` shape, as the instance check reads it."""
    return {
        "browsers": [
            {
                "key": key,
                "pid": pid,
                "cdpPort": port,
                "socket": f"/tmp/instances/{key}.sock",
                "tty": "/dev/ttys013",
                "inCurrentTab": False,
                "tabs": [{"id": 1, "url": "https://example.com/", "active": True}],
            }
        ]
    }


def _ledger_write(monkeypatch, tmp_path, *, key="33709-1", port=55538, pid=33709, workspace="ws-1"):
    _socket(monkeypatch, tmp_path, workspace=workspace)
    disc._write_ledger({"key": key, "port": port, "pid": pid, "socket": ""})
    return disc._read_ledger()


class _ReachedSpawn(BaseException):
    """Raised at the moment provisioning would spawn, to end the entry path there.

    A BaseException so the driver code cannot catch it by accident: the point is to
    stop the entry path at its provisioning boundary, before it builds a Browser or
    opens a CDP socket. Everything above that boundary — argument parsing, budget
    validation, the argv the handler built — has already run for real by then.
    """


def _provisioning_argv(monkeypatch):
    """Record the argv each real entry path hands to provisioning, then stop it.

    Only the terminal-binary lookup is faked. The entry path itself runs for real
    from its own entry function, so what is asserted is genuinely the argv that
    path produced, not one this test assembled.

    The two pre-existing-pane readers are stubbed to "none" because provisioning
    only runs when there is no pane yet — and a real machine running this suite
    usually has one. Without the stub the entry path would correctly attach to it
    and never reach the code under test.
    """
    monkeypatch.setattr(disc, "_terminal_browser_discovery", lambda: None)
    monkeypatch.setattr(disc, "_daemon_db_discovery", lambda: None)
    seen = {}

    def run(argv, **kwargs):
        if _is_cmux_split(list(argv)):
            seen.setdefault("argvs", []).append(list(argv))
            raise _ReachedSpawn
        # Everything before provisioning is the entry path doing its own work
        # (terminal-browser ls, for one). Let it answer, so the test sees the real
        # sequence rather than a truncated one.
        return subprocess.CompletedProcess(argv, 1, "", "no instances")

    monkeypatch.setattr(disc.subprocess, "run", run)
    return seen


def _is_cmux_split(argv):
    """A `cmux new-split` spawn, however the cmux binary was resolved."""
    return len(argv) >= 3 and os.path.basename(str(argv[0])) == "cmux" and argv[1] == "new-split"


def _provisioned_argv(seen):
    """The argv that reached the cmux spawn."""
    assert seen.get("argvs"), "the entry path never reached the cmux provisioner"
    return seen["argvs"][0]


def _cmux_close(surface_ref, *, force=False):
    """Close one surface, so the pane the test opened does not outlive it.

    `--workspace` is not optional here. cmux rejects an explicit `--surface`
    without a workspace or window context ("close-surface requires --workspace or
    --window with explicit --surface"), so omitting it leaves the pane open — which
    is exactly the leak this hygiene rule exists to prevent, and it fails silently
    unless the return code is checked.

    A live surface refuses to close without `--force`, and on a healthy run the
    provisioned command is still running in the pane we just opened, so the first
    close is refused *every* time: cmux answers
    `confirmation_required: ... retry with force=true`. Treating that as a failure
    leaked one pane per run and turned every later leak assertion red, including
    runs of code that never touched provisioning. The retry is bounded to that one
    documented answer, so a real refusal (bad surface, missing workspace) is still
    reported instead of being force-killed.

    Returns None on success, or a short record of what cmux said.
    """
    argv = ["cmux", "close-surface", "--surface", surface_ref]
    workspace = (os.environ.get("CMUX_WORKSPACE_ID") or "").strip()
    if workspace:
        argv += ["--workspace", workspace]
    if force:
        argv.append("--force")
    result = subprocess.run(argv, capture_output=True, text=True, timeout=20, check=False)
    if result.returncode == 0:
        return None
    said = (result.stderr or result.stdout or "").strip()
    if not force and "confirmation_required" in said:
        return _cmux_close(surface_ref, force=True)
    return f"{surface_ref}:rc={result.returncode}:{said[:120]}"
