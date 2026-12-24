"""`wwwdrive`: drive or read the visible browser. JSON lines on stdout.

    wwwdrive drive --goal "..." [--url URL]
    wwwdrive read [--url URL] [--script JS] [--scrolls N]
    wwwdrive check
"""

from __future__ import annotations

import argparse
import json
import sys
import uuid

from . import __version__, terminal
from . import model as model_mod
from .discover import OpenFailed
from .drive_agent import DriveAgent
from .model_wire import MissingValue
from .questions import MAX_STEPS
from .read import MAX_SCROLLS, read_tab
from .readiness import REASON_WHY, degenerate, unsupported_goal, why_text
from .result import build_tick_row
from .runlog import write_event
from .session import page_session
from .tabs import NoPage, site_in
from .trace import build_trace_record, last_decision

FAULTS = (ValueError, RuntimeError, TimeoutError)  # OpenFailed and NoPage are RuntimeErrors
FAULT_REASONS = {NoPage: "no_page", OpenFailed: "no_browser", MissingValue: "missing_value"}
TIME_BUDGET_CAP = 900


def _emit(row: dict) -> None:
    print(json.dumps(row), flush=True)


def tick_record(snap: dict, **overrides) -> dict:
    """One tick row: what just happened, plus the page text on a stopping tick."""
    history = snap.get("history") or []
    decision = last_decision(snap)
    last = history[-1] if history else None
    page = snap.get("page") or {}
    choice = decision.get("choice")
    status = overrides.get("status") or snap.get("status")
    stopped = snap.get("status") in {"done", "blocked"}
    if stopped and (choice in {"DONE", "BLOCKED"} or snap.get("stop_reason") or not last):
        last_action = choice if choice in {"DONE", "BLOCKED"} else snap["status"].upper()
        usage = decision.get("usage") or {}
    else:
        last_action = (last or {}).get("action")
        usage = (last or {}).get("usage") or {}
    reason = snap.get("stop_reason")
    fields = {
        "why": why_text(snap.get("status"), decision, history, reason) or _step_why(last),
        "reason": reason,
        "omitted_actions": page.get("omitted_actions"),
        "degenerate": True if degenerate(decision) else None,
    }
    if status in {"done", "blocked"} or reason:
        fields["page_text"] = page.get("text") or ""
    fields.update({key: value for key, value in overrides.items() if value is not None})
    return build_tick_row(
        {
            "status": status,
            "url": page.get("url"),
            "last_action": last_action,
            "elapsed_ms": snap.get("elapsed_ms"),
            "usage": usage,
        },
        **fields,
    )


def _step_why(last: dict | None) -> str:
    if not last:
        return ""
    changed = {True: " (page changed)", False: " (page unchanged)"}.get(last.get("page_changed"), "")
    return f"{last.get('operation') or last.get('kind') or 'acted'} {last.get('action') or ''}".strip() + changed


def _final_page(snap: dict, browser) -> dict | None:
    """The page as it is now, after DONE: a page that moved must not be reported as it was."""
    try:
        fresh = browser.observe(screenshot=False)
        return {**snap, "page": fresh} if isinstance(fresh, dict) and fresh.get("url") else snap
    except Exception:  # a re-read must never turn a finished run into a crash
        return snap


def _tick_loop(args, agent) -> int:
    """Run ticks until done, blocked, or out of steps. Returns the exit code."""

    def emit(snap, **overrides):
        row = tick_record(snap, **overrides)
        write_event(build_trace_record(row, last_decision(snap), goal=args.goal))
        _emit(row)

    snap = agent.snapshot()
    refused = unsupported_goal(args.goal)
    if refused:
        emit({**snap, "status": "blocked", "stop_reason": refused})
        return 1
    for _step in range(args.max_steps):
        snap = agent.command("tick")
        if snap.get("status") == "done":
            emit(_final_page(snap, agent.browser))
            return 0
        emit(snap)
        if snap.get("status") == "blocked":
            return 1
    kinds = {item.get("kind") for item in snap.get("history") or []}
    why = REASON_WHY["scroll_only" if kinds and kinds <= {"scroll", "wait"} else "max_steps"]
    emit(snap, status="blocked", reason="max_steps", why=why)
    return 1


def _drive(args) -> int:
    model_mod.set_deny_names(args.deny_names)
    run_id = uuid.uuid4().hex
    where = {"target_id": args.target_id, "cdp_url": args.cdp_url, "fallback": site_in(args.goal)}
    with page_session(args.url, **where) as (found, tab):
        event = {"event": "run", "run_id": run_id, "goal": args.goal, "url": tab.url, "source": found.source}
        write_event({**event, "stage": "start", "version": __version__})
        agent = DriveAgent(tab, args.goal, debug=args.debug, time_budget_s=args.time_budget_s)
        try:
            return _tick_loop(args, agent)
        finally:
            agent.close()
            write_event({**event, "stage": "finish"})


def _read(args) -> int:
    with page_session(args.url, target_id=args.target_id, cdp_url=args.cdp_url) as (_found, tab):
        result = read_tab(tab, args.script, args.scrolls, save_to=args.save_to, debug=args.debug)
    write_event(
        {
            "event": "read",
            "url": result.get("url") or args.url,
            "scrolls": args.scrolls,
            "script": (args.script or "")[:400] or None,
            "success": result["status"] == "ok",
            "error": result.get("error"),
        }
    )
    _emit(result)
    return 0 if result["status"] == "ok" else 1


def check() -> dict:
    """Can this machine drive? Presence only, never key material."""
    host = terminal.find_host()
    return {
        "terminal_browser": terminal.browser_binary() or "missing: install from https://terminal-browser.dev",
        "decision_key": "ok" if model_mod.load_decision_key() else "missing: set TYPESAFE_API_KEY (drive only)",
        "typing_key": "ok" if model_mod.load_text_key() else "missing: set OPENROUTER_API_KEY (typing only)",
        "opens_beside": host.id if host else "nothing: opens its own terminal window",
    }


def _bounded(low: int, high: int):
    def parse(raw: str) -> int:
        value = int(raw)
        if not low <= value <= high:
            raise argparse.ArgumentTypeError(f"must be {low}..{high}")
        return value

    return parse


def parse_args(argv=None):
    parser = argparse.ArgumentParser(prog="wwwdrive", description="Drive or read the visible terminal-browser tab.")
    commands = parser.add_subparsers(dest="command", required=True)
    page = argparse.ArgumentParser(add_help=False)
    page.add_argument("--url", help="Page to open. Omit to use the tab that is showing.")
    page.add_argument("--target", dest="target_id", help="Attach to this CDP target id instead.")
    page.add_argument("--cdp", dest="cdp_url", help="Attach to a browser you started, by CDP URL.")
    page.add_argument("--debug", action=argparse.BooleanOptionalAction, default=False, help="Show the overlay.")
    drive = commands.add_parser("drive", parents=[page], help="Click, type and scroll until a goal is done.")
    drive.add_argument("--goal", required=True)
    drive.add_argument("--max-steps", type=_bounded(1, MAX_STEPS), default=20)
    drive.add_argument("--time-budget-s", type=_bounded(1, TIME_BUDGET_CAP), help="Stop deciding after N seconds.")
    drive.add_argument("--deny-name", dest="deny_names", action="append", help="Never offer elements matching this.")
    read = commands.add_parser("read", parents=[page], help="Read the page without clicking.")
    read.add_argument("--script")
    read.add_argument("--scrolls", type=_bounded(0, MAX_SCROLLS), default=0)
    read.add_argument("--save-to", help="Write the full result to this .json file.")
    commands.add_parser("check", help="Say what is missing on this machine.")
    return parser.parse_args(argv)


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.command == "check":
        print(json.dumps(check(), indent=2))
        return 0
    try:
        return (_drive if args.command == "drive" else _read)(args)
    except FAULTS as exc:
        message = str(exc) or exc.__class__.__name__
        reason = next((name for kind, name in FAULT_REASONS.items() if isinstance(exc, kind)), None)
        row = {"status": "error", "error": message, **({"reason": reason} if reason else {})}
        write_event({"event": "blocked", "goal": getattr(args, "goal", None), "url": args.url, **row})
        _emit(row)
        return 1


if __name__ == "__main__":
    sys.exit(main())
