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
from .readiness import unsupported_goal, why_text
from .result import PAGE_TEXT_LIMIT
from .runlog import write_event
from .session import page_session
from .tabs import NoPage, site_in

FAULTS = (ValueError, RuntimeError, TimeoutError)  # OpenFailed and NoPage are RuntimeErrors
FAULT_REASONS = {NoPage: "no_page", OpenFailed: "no_browser", MissingValue: "missing_value"}
TIME_BUDGET_CAP = 900


def _emit(row: dict) -> None:
    print(json.dumps(row), flush=True)


def _row(agent) -> dict:
    """What just happened, plus the page text once the run has stopped."""
    decision, page = agent.decision, agent.page
    last = agent.history[-1] if agent.history else None
    stopped = agent.status != "ready"
    ended = stopped and (agent.reason or decision.get("choice") in {"DONE", "BLOCKED"})
    row = {
        "status": agent.status,
        "url": page["url"],
        "last_action": agent.status.upper() if ended else last and last["action"],
        "elapsed_ms": agent.elapsed_ms,
        "reason": agent.reason,
        "why": why_text(agent.status, agent.reason) or _step_why(last),
        "page_text": page["text"][:PAGE_TEXT_LIMIT] if stopped else None,
    }
    return {key: value for key, value in row.items() if value is not None}


def _step_why(last: dict | None) -> str:
    if not last:
        return ""
    return f"{last['operation']} {last['action']} (page {'changed' if last['page_changed'] else 'unchanged'})"


def _ranked(probabilities: dict | None) -> list[dict]:
    top = sorted((probabilities or {}).items(), key=lambda item: -item[1])[:8]
    return [{"name": name, "p": round(p, 3)} for name, p in top]


def _ticks(args, agent) -> int:
    """Run ticks until done, blocked, or out of steps. Returns the exit code."""

    def emit():
        row, decision = _row(agent), agent.decision
        write_event({
            "event": "tick", "goal": args.goal, **row,
            **{key: decision.get(key) for key in ("model", "confidence", "latency_ms", "usage")},
            "ranked_ops": _ranked(decision.get("operation_probabilities")),
            "ranked_targets": _ranked(decision.get("target_probabilities")),
        })
        _emit(row)

    agent.reason = unsupported_goal(args.goal)
    if agent.reason:
        agent.status = "blocked"
        emit()
        return 1
    for step in range(args.max_steps):
        agent.tick()
        if agent.status == "done":
            try:  # a page that moved must not be reported as it was
                agent.page = agent.browser.observe()
            except FAULTS:
                pass
        elif agent.status == "ready" and step == args.max_steps - 1:
            agent.status = "blocked"
            agent.reason = "max_steps"
        emit()
        if agent.status != "ready":
            break
    return 0 if agent.status == "done" else 1


def _drive(args) -> int:
    model_mod.set_deny_names(args.deny_names)
    run_id = uuid.uuid4().hex
    where = {"target_id": args.target_id, "cdp_url": args.cdp_url, "fallback": site_in(args.goal)}
    with page_session(args.url, **where) as (found, tab):
        event = {"event": "run", "run_id": run_id, "goal": args.goal, "url": tab.url, "source": found.source}
        write_event({**event, "stage": "start", "version": __version__})
        agent = DriveAgent(tab, args.goal, debug=args.debug, time_budget_s=args.time_budget_s)
        try:
            return _ticks(args, agent)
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
    page.add_argument("--debug", action=argparse.BooleanOptionalAction, default=False,
                      help="Say on the page what is being done.")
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
