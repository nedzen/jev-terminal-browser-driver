"""Run one tool call as a subprocess, so a hung page or a cancel can always be killed."""

from __future__ import annotations

import os
import signal
import subprocess
import sys

from .read import MAX_SCROLLS
from .result import drive_result, error_result, parse_json_lines
from .runlog import write_event

DEFAULT_STEPS, MAX_DRIVE_STEPS = 20, 40
# The driver stops itself with a result first (budget + a wait for its turn), the kill below
# is for a hang, and both come before the 300s at which Hermes gives up on a tool call.
TIME_BUDGET_S = 180
KILL_AFTER_S = 285


def number(value, low: int, high: int, default: int) -> int:
    """Clamp a model's number. Small models send "5", 5.0 and 500; none is worth a failed call."""
    try:
        return max(low, min(int(float(value)), high)) if value is not None else default
    except (TypeError, ValueError, OverflowError):
        return default


class Call:
    """One tool call. `cancel()` is safe from another thread at any point."""

    def __init__(self, debug: bool = True):
        self.debug = debug
        self.cancelled = False
        self._process: subprocess.Popen | None = None

    def cancel(self) -> None:
        self.cancelled = True
        if self._process is not None:
            self._kill()

    def _kill(self) -> None:
        """The driver leads its own process group; take its children with it."""
        for sig in (signal.SIGTERM, signal.SIGKILL):
            try:
                os.killpg(self._process.pid, sig)
                self._process.wait(timeout=2)
                return
            except subprocess.TimeoutExpired:
                continue
            except OSError:
                return

    def _run(self, command: str, argv: list[str], timeout_s: int) -> tuple[list[dict], str | None]:
        """(JSON rows, error)."""
        argv = [sys.executable, "-m", "jev_driver.cli", command, *argv, "--debug" if self.debug else "--no-debug"]
        self._process = subprocess.Popen(
            argv, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            text=True, start_new_session=True,
        )
        if self.cancelled:
            self._kill()
        error = None
        try:
            stdout, stderr = self._process.communicate(timeout=timeout_s)
        except subprocess.TimeoutExpired:
            self._kill()
            stdout, stderr = self._process.communicate()
            error = "timeout"
        rows = parse_json_lines(stdout)
        if self.cancelled:
            error = "cancelled"
        elif error is None and self._process.returncode not in (0, 1):
            error = f"The driver crashed: {' | '.join(stderr.strip().splitlines()[-3:])[-300:]}"
        if error:
            write_event({"event": "handler", "tool": command, "error": error})
        return rows, error

    def drive(self, args: dict) -> dict:
        goal = str(args.get("goal") or "").strip()
        if not goal:
            return error_result("goal is required")
        argv = ["--goal", goal, "--time-budget-s", str(TIME_BUDGET_S)]
        argv += ["--max-steps", str(number(args.get("max_steps"), 1, MAX_DRIVE_STEPS, DEFAULT_STEPS))]
        if args.get("url"):
            argv.append(f"--url={args['url']}")
        rows, error = self._run("drive", argv, KILL_AFTER_S)
        return drive_result(rows, error)

    def read(self, args: dict) -> dict:
        argv = ["--scrolls", str(number(args.get("scrolls"), 0, MAX_SCROLLS, 0))]
        for name in ("url", "script", "save_to"):
            if args.get(name):
                argv.append(f"--{name.replace('_', '-')}={args[name]}")
        rows, error = self._run("read", argv, KILL_AFTER_S)
        if error or not rows:
            return error_result(error or "The read returned nothing.")
        if rows[-1].get("reason"):
            return error_result(rows[-1]["error"], rows[-1]["reason"])
        return rows[-1]
