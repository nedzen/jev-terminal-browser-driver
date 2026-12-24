"""Where the browser goes: beside the agent, in the terminal the human is looking at.

The caller's environment cannot be trusted to describe that terminal. Hermes strips it.
omp and OpenCode run one MCP server under a daemon, with the variables of whichever
session started it. Inside herdr it describes herdr's pane. So go by the processes:

1. the nearest process, starting with this one, that knows its terminal;
2. under a daemon, the same from that agent's own UI process;
3. if that is a herdr pane, the terminal the attached herdr client runs in;
4. if none of these has a terminal (a launchd gateway), a new terminal window.

Only our ancestors, our agent's UI and the herdr client showing our pane are ever read.
An unrelated shell's environment is not ours to borrow.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
from dataclasses import dataclass, field
from pathlib import Path

OPEN_TIMEOUT_S = 45
_ENV_PAIR = re.compile(r"(?:^|\s)([A-Z_][A-Z0-9_]*)=(\S*)")
_TERMINAL_VAR = re.compile(
    r"^(CMUX_|GHOSTTY_|HERDR_|KITTY_|WEZTERM_|TMUX|TERM$|TERM_|TERMINFO|ITERM_|LC_TERMINAL|SUPACODE_|REX_|VSCODE_)"
)
# Any one of these names a surface terminal-browser can be asked to split.
_SURFACE_VARS = (
    "CMUX_SURFACE_ID", "TMUX", "KITTY_WINDOW_ID", "WEZTERM_PANE", "GHOSTTY_RESOURCES_DIR", "ITERM_SESSION_ID",
    "SUPACODE_SURFACE_ID", "TERM_PROGRAM",
)
_GHOSTTY = "Ghostty.app/Contents/MacOS/ghostty"
_CMUX_APP = Path("/Applications/cmux.app/Contents/Resources/bin/cmux")
_WINDOW_APPS = (("Ghostty", ["-e"]), ("kitty", []), ("WezTerm", ["start", "--"]))


class OpenFailed(RuntimeError):
    """No visible browser could be opened. The message says what was tried."""


@dataclass
class Host:
    """The terminal pane a browser should open beside."""

    env: dict = field(default_factory=dict)
    tty: str | None = None

    @property
    def id(self) -> str:
        """Stable name for "this terminal tab", so its browser is found again."""
        return self.env.get("CMUX_WORKSPACE_ID") or self.tty or "terminal"

    def child_env(self) -> dict:
        """Our environment, describing this terminal and no other."""
        kept = {key: value for key, value in os.environ.items() if not _TERMINAL_VAR.match(key)}
        return {**kept, **{key: value for key, value in self.env.items() if not key.startswith("HERDR_")}}


_INTERPRETER = re.compile(r"-?(?:python|node|bun|deno|ruby|perl|env|login|(?:ba|z|fi)?sh)[\d.]*$")


def browser_binary() -> str | None:
    """terminal-browser's path: TERMINAL_BROWSER, then PATH, then the default install."""
    default = Path.home() / ".local" / "bin" / "terminal-browser"
    for candidate in (os.environ.get("TERMINAL_BROWSER", "").strip(), "terminal-browser", str(default)):
        found = shutil.which(os.path.expanduser(candidate)) if candidate else None
        if found:
            return found
    return None


def _ps(*args: str) -> str:
    try:
        return subprocess.run(["ps", *args], capture_output=True, text=True, timeout=5).stdout
    except (OSError, subprocess.SubprocessError):
        return ""


def _processes() -> dict[int, tuple[int, str | None, str]]:
    """pid -> (parent pid, tty path or None, command line)."""
    table = {}
    for line in _ps("-axo", "pid=,ppid=,tty=,command=").splitlines():
        parts = line.split(None, 3)
        if len(parts) == 4 and parts[0].isdigit() and parts[1].isdigit():
            tty = None if parts[2].startswith("?") else f"/dev/{parts[2]}"
            table[int(parts[0])] = (int(parts[1]), tty, parts[3])
    return table


def _terminal_env(pid: int) -> dict:
    """Another process's terminal variables, and nothing else from its environment."""
    pairs = _ENV_PAIR.findall(_ps("eww", "-o", "command=", "-p", str(pid)))
    return {key: value for key, value in pairs if value and _TERMINAL_VAR.match(key)}


def _herdr_role(command: str) -> str | None:
    """"server", "client", or None for a process that is not herdr itself."""
    words = command.split()
    if not words or Path(words[0]).name != "herdr":
        return None
    return "server" if "server" in words[1:] else "client"


def _herdr_client(processes: dict, session: str) -> int | None:
    """The attached herdr client showing this session; the newest one when several match."""
    clients = {}
    for pid, (_parent, tty, command) in processes.items():
        if tty and _herdr_role(command) == "client":
            named = re.search(r"(?:--session[ =]|session attach )(\S+)", command)
            clients[pid] = named.group(1) if named else "default"
    ours = [pid for pid, name in clients.items() if name == (session or "default")]
    return max(ours or clients, default=None)


def find_host() -> Host | None:
    """The terminal to open beside, or None when no terminal is above us."""
    processes = _processes()
    env = {key: value for key, value in os.environ.items() if _TERMINAL_VAR.match(key)}
    pid, seen = os.getpid(), set()
    if _nearest_tty(pid, processes) is None:
        # Under a daemon: omp and OpenCode run one MCP server for all their sessions. Our
        # variables are those of whichever session started it, so go by the agent's own UI.
        pid = _front_end(pid, processes)
        env = _terminal_env(pid) if pid else {}
    while pid > 1 and pid not in seen:
        seen.add(pid)
        parent, _tty, command = processes.get(pid, (0, None, ""))
        # macOS hides the environment of system binaries, /bin/zsh included, so a herdr
        # pane can be invisible from below. Its server above it is not.
        if env.get("HERDR_PANE_ID") or _herdr_role(command) == "server":
            client = _herdr_client(processes, env.get("HERDR_SESSION", ""))
            if client is None:
                return None
            # The client's own variables, never the pane's or the server's: those describe
            # whichever terminal started the server, which may be long gone.
            return Host(_terminal_env(client), processes[client][1])
        if any(env.get(name) for name in _SURFACE_VARS):
            return Host(env, _nearest_tty(pid, processes))
        if _GHOSTTY in command:
            return Host({"TERM_PROGRAM": "ghostty"}, _nearest_tty(os.getpid(), processes))
        pid = parent
        env = _terminal_env(pid) if pid > 1 else {}
    return None


def _front_end(pid: int, processes: dict) -> int:
    """The agent UI in a terminal that the daemon above us serves. 0 when there is none.

    Several sessions of one agent can be open: prefer the surface the agent's config named,
    then the session in our folder, then the terminal drawn to last, which is the one working.
    """
    programs = {}
    for line in _ps("-axo", "pid=,comm=").splitlines():
        number, _space, path = line.strip().partition(" ")
        if number.isdigit():
            programs[int(number)] = Path(path.strip())
    above = set()
    while (pid := processes.get(pid, (0,))[0]) > 1:
        path = programs.get(pid, Path())
        above |= {*path.parts, path.stem}
    found = [
        pid for pid, path in programs.items()
        if path.name in above and not _INTERPRETER.match(path.name) and processes.get(pid, (0, None))[1]
    ]
    surface, folders = os.environ.get("WWWDRIVE_SURFACE"), _folders(found) if len(found) > 1 else {}

    def rank(pid):
        named = bool(surface) and _terminal_env(pid).get("CMUX_SURFACE_ID") == surface
        return named, folders.get(pid) == os.getcwd(), _last_drawn(processes[pid][1])

    return max(found, key=rank, default=0)


def _folders(pids: list[int]) -> dict[int, str]:
    """pid -> working folder."""
    try:
        listed = subprocess.run(
            ["lsof", "-a", "-d", "cwd", "-Fn", "-p", ",".join(map(str, pids))],
            capture_output=True, text=True, timeout=5,
        ).stdout
    except (OSError, subprocess.SubprocessError):
        return {}
    return {int(pid): folder for pid, folder in re.findall(r"^p(\d+)\n(?:f.*\n)?n(.*)$", listed, re.MULTILINE)}


def _last_drawn(tty: str) -> float:
    try:
        return os.stat(tty).st_mtime
    except OSError:
        return 0.0


def _nearest_tty(pid: int, processes: dict) -> str | None:
    seen = set()
    while pid in processes and pid not in seen:
        seen.add(pid)
        parent, tty, _command = processes[pid]
        if tty:
            return tty
        pid = parent
    return None


def _run(argv: list[str], env: dict, tty: str | None = None) -> str | None:
    """Run one opener. None on success, else what it said."""
    stdin = subprocess.DEVNULL
    try:
        if tty:
            # terminal-browser asks its stdin which pane it is in. Nothing is read from it.
            stdin = os.open(tty, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    except OSError:
        stdin = subprocess.DEVNULL
    try:
        done = subprocess.run(argv, env=env, stdin=stdin, capture_output=True, text=True, timeout=OPEN_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        return f"no answer after {OPEN_TIMEOUT_S}s"
    except OSError as exc:
        return str(exc)
    finally:
        if stdin != subprocess.DEVNULL:
            os.close(stdin)
    if done.returncode == 0:
        return None
    return " ".join((done.stderr or done.stdout or f"exit {done.returncode}").split())[-300:]


def _open_beside(host: Host, command: list[str]) -> str | None:
    if host.env.get("CMUX_SURFACE_ID"):
        cmux = shutil.which(host.env.get("CMUX_BUNDLED_CLI_PATH") or "cmux") or shutil.which("cmux") or str(_CMUX_APP)
        argv = [cmux, "new-split", "right", "--surface", host.env["CMUX_SURFACE_ID"]]
        if host.env.get("CMUX_WORKSPACE_ID"):
            argv += ["--workspace", host.env["CMUX_WORKSPACE_ID"]]
        return _run([*argv, "--command", shlex.join(command)], host.child_env())
    return _run([*command, "--split", "right"], host.child_env(), host.tty)


def _open_window(command: list[str]) -> str | None:
    """A new window of an installed terminal that can show the browser."""
    for app, flags in _WINDOW_APPS:
        if sys.platform == "darwin":
            if any((root / f"{app}.app").is_dir() for root in (Path("/Applications"), Path.home() / "Applications")):
                return _run(["open", "-na", app, "--args", *flags, *command], dict(os.environ))
        elif binary := shutil.which(app.lower()):
            try:
                subprocess.Popen(
                    [binary, *flags, *command], start_new_session=True,
                    stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                )
                return None
            except OSError as exc:
                return str(exc)
    return "none of Ghostty, kitty or WezTerm is installed"


def open_browser(host: Host | None, url: str) -> None:
    """Open one visible browser: beside the agent, else in its own window."""
    binary = browser_binary()
    if not binary:
        raise OpenFailed("terminal-browser is not installed. Install it from https://terminal-browser.dev")
    command = [binary, "open", url]
    tried = []
    if host is not None:
        problem = _open_beside(host, command)
        # "did not register" means the pane is open and still starting: a window on top
        # of it would leave the user with two browsers.
        if problem is None or "did not register" in problem or "no answer" in problem:
            return
        tried.append(f"split: {problem}")
    problem = _open_window(command)
    if problem is None:
        return
    tried.append(f"window: {problem}")
    raise OpenFailed("Could not open the browser (" + "; ".join(tried) + ")")
