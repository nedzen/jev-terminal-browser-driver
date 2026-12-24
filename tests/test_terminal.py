"""Which terminal the browser opens beside. Each case is one an agent really runs in."""

import os

import pytest

from jev_driver import terminal
from jev_driver.terminal import Host, OpenFailed

CMUX = {"CMUX_SURFACE_ID": "S1", "CMUX_WORKSPACE_ID": "W1", "CMUX_SOCKET_CAPABILITY": "cap", "TERM_PROGRAM": "ghostty"}
GHOSTTY = {"GHOSTTY_RESOURCES_DIR": "/x", "TERM_PROGRAM": "ghostty"}
PANE = {"HERDR_PANE_ID": "w1:p1", "HERDR_SESSION": "default", "CMUX_SURFACE_ID": "STALE", "CMUX_WORKSPACE_ID": "STALE"}


@pytest.fixture()
def machine(monkeypatch):
    """A process tree: {pid: (parent, tty, command, env)}. Pid 10 is us."""

    def build(tree, own=None, folders=None):
        for name in list(os.environ):
            if terminal._TERMINAL_VAR.match(name):
                monkeypatch.delenv(name)
        for name, value in (own or {}).items():
            monkeypatch.setenv(name, value)
        monkeypatch.setattr(terminal.os, "getpid", lambda: 10)
        monkeypatch.setattr(terminal, "_processes", lambda: {pid: row[:3] for pid, row in tree.items()})
        monkeypatch.setattr(terminal, "_terminal_env", lambda pid: dict(tree[pid][3]) if pid in tree else {})
        listed = "\n".join(f"{pid} {row[2].split(' -')[0]}" for pid, row in tree.items())
        monkeypatch.setattr(terminal, "_ps", lambda *args: listed)
        monkeypatch.setattr(terminal, "_folders", lambda pids: folders or {})
        monkeypatch.setattr(terminal, "_last_drawn", lambda tty: int(tty[-1]))
        return terminal.find_host()

    return build


def test_our_own_terminal_is_used_when_we_can_see_it(machine):
    host = machine({10: (9, "/dev/ttys1", "python", {})}, own=CMUX)
    assert (host.id, host.tty) == ("W1", "/dev/ttys1")


def test_a_stripped_environment_is_recovered_from_the_agent_above_us(machine):
    """Hermes starts MCP servers with five variables, none about the terminal."""
    host = machine({10: (9, None, "python", {}), 9: (8, "/dev/ttys1", "hermes", CMUX), 8: (1, None, "cmux", {})})
    assert host.env["CMUX_SURFACE_ID"] == "S1"


@pytest.mark.parametrize("outer", [CMUX, GHOSTTY])
def test_inside_herdr_the_browser_goes_beside_the_herdr_client(machine, outer):
    """Never the pane's own variables: they describe whatever started the herdr server."""
    host = machine(
        {
            10: (9, None, "python", {}), 9: (8, "/dev/ttys5", "claude", PANE), 8: (1, None, "herdr server", CMUX),
            30: (29, "/dev/ttys1", "herdr", outer), 29: (1, "/dev/ttys1", "-zsh", {}),
        }
    )
    assert host.tty == "/dev/ttys1"
    assert host.env == outer


def test_a_herdr_pane_is_recognised_by_its_server_when_macos_hides_the_shell_environment(machine):
    host = machine(
        {
            10: (9, "/dev/ttys5", "python", {}), 9: (8, "/dev/ttys5", "/bin/zsh", {}),
            8: (1, None, "/opt/bin/herdr server", {**CMUX, "CMUX_SURFACE_ID": "STALE"}),
            30: (1, "/dev/ttys1", "herdr", GHOSTTY),
        }
    )
    assert host.env == GHOSTTY


def test_the_client_of_our_own_herdr_session_wins_over_another_session(machine):
    tree = {
        10: (9, None, "python", {}), 9: (1, "/dev/ttys5", "claude", {**PANE, "HERDR_SESSION": "work"}),
        30: (1, "/dev/ttys1", "herdr --session work", CMUX), 31: (1, "/dev/ttys2", "herdr", GHOSTTY),
    }
    assert machine(tree).tty == "/dev/ttys1"


def test_a_herdr_pane_nobody_is_attached_to_has_no_terminal(machine):
    assert machine({10: (9, None, "python", {}), 9: (1, "/dev/ttys5", "claude", PANE)}) is None


def test_a_background_service_does_not_borrow_an_unrelated_terminal(machine):
    tree = {10: (9, None, "python", {}), 9: (1, None, "hermes gateway", {}), 50: (1, "/dev/ttys1", "-zsh", CMUX)}
    assert machine(tree) is None


OPENCODE = "/npm/@opencode/cli/bin/opencode.exe"


def _daemon(*clients):
    """Our server under a shared daemon, and that agent's UIs: (pid, tty, surface)."""
    tree = {10: (9, None, "wwwdrive-mcp", {}), 9: (1, None, OPENCODE, CMUX)}
    for pid, tty, surface in clients:
        tree[pid] = (1, tty, "opencode", {**CMUX, "CMUX_SURFACE_ID": surface})
    return tree


def test_under_a_shared_daemon_the_agents_own_ui_decides_not_the_daemons_variables(machine):
    """OpenCode's daemon kept the variables of its first session, so every later browser
    would have opened in that session's workspace."""
    host = machine(_daemon((30, "/dev/ttys3", "MINE")), own=CMUX)
    assert (host.env["CMUX_SURFACE_ID"], host.tty) == ("MINE", "/dev/ttys3")


def test_among_several_uis_the_one_in_our_folder_wins_then_the_one_drawn_last(machine):
    tree = _daemon((30, "/dev/ttys3", "A"), (31, "/dev/ttys7", "B"))
    assert machine(tree, folders={30: os.getcwd(), 31: "/other"}).env["CMUX_SURFACE_ID"] == "A"
    assert machine(tree).env["CMUX_SURFACE_ID"] == "B"


def test_the_surface_named_in_the_agents_config_wins(machine):
    tree = _daemon((30, "/dev/ttys3", "A"), (31, "/dev/ttys7", "B"))
    own = {"WWWDRIVE_SURFACE": "A"}
    assert machine(tree, own=own, folders={31: os.getcwd()}).env["CMUX_SURFACE_ID"] == "A"


def test_a_daemon_with_no_ui_open_has_no_terminal(machine):
    """And a shell that only shares the daemon's interpreter is not its UI."""
    tree = {**_daemon(), 9: (1, None, "/opt/bin/python3", CMUX), 40: (1, "/dev/ttys4", "python3", GHOSTTY)}
    assert machine(tree, own=CMUX) is None


def test_the_child_environment_describes_one_terminal_only(monkeypatch):
    monkeypatch.setenv("CMUX_SURFACE_ID", "STALE")
    monkeypatch.setenv("HERDR_PANE_ID", "w1:p1")
    monkeypatch.setenv("TERMINAL_BROWSER", "/opt/tb")
    env = Host({**GHOSTTY, "HERDR_SESSION": "x"}).child_env()
    assert "CMUX_SURFACE_ID" not in env and not [name for name in env if name.startswith("HERDR_")]
    assert env["TERMINAL_BROWSER"] == "/opt/tb" and env["TERM_PROGRAM"] == "ghostty"


@pytest.fixture()
def openers(monkeypatch):
    """Record each command run; answers come from `problems`, in order."""
    ran, problems = [], []
    monkeypatch.setattr(terminal, "browser_binary", lambda: "/bin/tb")
    monkeypatch.setattr(terminal, "_run", lambda argv, env, tty=None: ran.append((argv, env)) or problems.pop(0))
    monkeypatch.setattr(terminal.sys, "platform", "darwin")
    monkeypatch.setattr(terminal.Path, "is_dir", lambda self: self.name == "Ghostty.app")
    return ran, problems


def test_cmux_splits_the_agents_own_surface(openers):
    ran, problems = openers
    problems.append(None)
    terminal.open_browser(Host(CMUX), "about:blank")
    argv, env = ran[0]
    assert argv[1:] == [
        "new-split", "right", "--surface", "S1", "--workspace", "W1", "--command", "/bin/tb open about:blank",
    ]
    assert env["CMUX_SOCKET_CAPABILITY"] == "cap"


def test_other_terminals_get_flags_terminal_browser_still_accepts(openers):
    """`--no-merge` was dropped in v0.19 and broke every terminal but cmux."""
    ran, problems = openers
    problems.append(None)
    terminal.open_browser(Host(GHOSTTY), "about:blank")
    assert ran[0][0] == ["/bin/tb", "open", "about:blank", "--split", "right"]


def test_a_terminal_that_cannot_split_falls_back_to_a_window(openers):
    ran, problems = openers
    problems.extend(["Unsupported terminal", None])
    terminal.open_browser(Host({"TERM_PROGRAM": "Apple_Terminal"}), "about:blank")
    assert ran[1][0][:3] == ["open", "-na", "Ghostty"]


def test_a_slow_split_does_not_open_a_second_browser(openers):
    ran, problems = openers
    problems.append("browser did not register within 20s (is the split open?)")
    terminal.open_browser(Host(GHOSTTY), "about:blank")
    assert len(ran) == 1


def test_a_failure_reports_what_was_tried_and_never_lists_supported_terminals(openers):
    """The old message named supported terminals on every failure; agents read it as "yours is not"."""
    _ran, problems = openers
    problems.extend(["Access denied", "Ghostty is damaged"])
    with pytest.raises(OpenFailed) as failure:
        terminal.open_browser(Host(CMUX), "about:blank")
    assert "Access denied" in str(failure.value) and "Ghostty is damaged" in str(failure.value)
    assert "kitty" not in str(failure.value) and "support" not in str(failure.value)
