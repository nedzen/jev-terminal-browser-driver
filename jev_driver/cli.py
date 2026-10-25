"""CLI: discover CDP, lease an owned tab, run ticks, print compact JSON."""

from __future__ import annotations

import argparse
import json
import sys
import uuid
from pathlib import Path
from urllib.parse import urlsplit

from plugin.core.result import build_tick_row
from plugin.core.trace import build_trace_record, last_decision, target_labels, top_probs

from . import __version__
from . import browser as browser_mod
from . import model as model_mod

# `_log_continuity` and `set_lease` stay on this module: plan_lease reaches them
# through the caller's own namespace, so a test patch on `cli.set_lease` fires.
from .browser import _log_continuity, adoptable_page, find_continuable_page, set_lease  # noqa: F401
from .cdp import connect
from .discover import WatchUnavailable, discover
from .drive_agent import TIME_BUDGET_WHY, DriveAgent, _why
from .preflight import preflight
from .questions import MAX_STEPS
from .readiness import REASON_WHY, degenerate, unsupported_goal
from .runlog import JSONL_PATH, write_event
from .takeover import TAKEOVER_REASON, WatchAgent

ROOT = Path(__file__).resolve().parent.parent
# A checkout ships the click fixture; an installed wheel does not. The fallback
# keeps "no url and no remembered tab" a real page instead of a missing file://.
_FIXTURE = (ROOT / "fixtures" / "click.html").resolve()
DEFAULT_FIXTURE = _FIXTURE if _FIXTURE.is_file() else None
DEFAULT_LAUNCH = DEFAULT_FIXTURE.as_uri() if DEFAULT_FIXTURE else "about:blank"
TIME_BUDGET_CAP = 900  # same ceiling as the outer timeout_s kill


def same_document(left, right) -> bool:
    """True when both URLs are the same page, ignoring a trailing slash and fragment."""

    def norm(raw):
        parts = urlsplit((raw or "").strip())
        path = parts.path.rstrip("/") or "/"
        return (parts.scheme.lower(), parts.netloc.lower(), path, parts.query)

    if not left or not right:
        return False
    return norm(left) == norm(right)


def choose_lease(*, url, target_id, continuable, default_url, navigate_explicit=True, dropped=None):
    """Pick tab: explicit id, else reuse driver's tab (navigate if url), else new."""
    if target_id:
        return {
            "tab": "target",
            "target_id": target_id,
            "navigate": navigate_explicit,
            "agent_url": url or default_url,
            "continuity": None,
        }
    existing_id, existing_url = continuable or (None, None)
    if existing_id:
        return {
            "tab": "target",
            "target_id": existing_id,
            "navigate": bool(url) and not same_document(url, existing_url),
            "agent_url": url or existing_url or default_url,
            "continuity": "re-attach",
        }
    return {
        "tab": "new",
        "target_id": None,
        "navigate": True,
        "agent_url": url or default_url,
        "continuity": None if url else dropped,
    }


def no_page_error(plan, url):
    """A call without url must reuse the remembered tab, never fall back to the local fixture."""
    if url or plan["tab"] != "new":
        return None
    reason = plan.get("continuity") or "no remembered tab"
    return f"No page to reuse ({reason}). Pass url to open one."


def trace_fields(snap: dict, rec: dict, *, goal: str) -> dict:
    """Run-log record for one tick (shape from plugin.core.trace)."""
    return build_trace_record(rec, last_decision(snap), goal=goal)


def tick_record(snap: dict, *, debug: bool = False, **overrides) -> dict:
    """One tick row via plugin.core.result.build_tick_row (overrides win)."""
    history = snap.get("history") or []
    decisions = snap.get("decisions") or []
    last = history[-1] if history else None
    decision = decisions[-1] if decisions else None
    page = snap.get("page") or {}
    choice = (decision or {}).get("choice")
    stopped = snap.get("status") in {"done", "blocked"}
    if stopped and (choice in {"DONE", "BLOCKED"} or snap.get("stop_reason")):
        last_action = choice if choice in {"DONE", "BLOCKED"} else snap["status"].upper()
        usage = (decision or {}).get("usage") or {}
    elif last:
        last_action = last.get("action")
        usage = last.get("usage") or {}
    elif snap.get("status") in {"done", "blocked"}:
        last_action = snap["status"].upper()
        usage = (decision or {}).get("usage") or {}
    else:
        last_action = None
        usage = {}
    reason = snap.get("stop_reason")
    why = _why(snap.get("status"), decision, history, reason)
    if not why and last and snap.get("status") not in {"done", "blocked"}:
        changed = last.get("page_changed")
        bit = "page changed" if changed is True else "page unchanged" if changed is False else ""
        why = f"{last.get('operation') or last.get('kind') or 'acted'} {last.get('action') or ''}".strip()
        if bit:
            why += f" ({bit})"
    fields = {
        "why": why,
        "reason": reason,
        "error": TAKEOVER_REASON if snap.get("takeover") else None,
        # snapshot.js caps the action list at 250; when it trims, say so. A
        # blocked run then reads as "the model could not see these", not "the
        # page had none".
        "omitted_actions": page.get("omitted_actions"),
        "degenerate": True if degenerate(decision) else None,
    }
    # Page text only on a stopping tick: mid-run it is 2K chars the agent pays
    # for on every step and never reads.
    if overrides.get("status") or snap.get("status") in {"done", "blocked"} or reason:
        fields["page_text"] = page.get("text") or ""
    if debug and (decision or last):
        labels = target_labels(decision)
        operation = (decision or {}).get("operation") or (last or {}).get("operation")
        target_key = (decision or {}).get("target")
        target = labels.get(target_key)
        if not target and operation in {"CLICK", "TYPE_TEXT", "SELECT"}:
            target = (last or {}).get("action")
        fields["insight"] = {
            "operation": operation,
            "confidence": (decision or {}).get("confidence"),
            "target": target,
            "why": why,
            "top_ops": top_probs((decision or {}).get("operation_probabilities")),
            "top_targets": top_probs((decision or {}).get("target_probabilities"), labels),
            "page_changed": None if last is None else last.get("page_changed"),
        }
    # An override that is None means "nothing to override": the snapshot's own
    # value stands. Empty values are real values and do override.
    fields.update({key: value for key, value in overrides.items() if value is not None})
    return build_tick_row(
        {
            "status": overrides.get("status") or snap.get("status"),
            "url": page.get("url"),
            "last_action": last_action,
            "elapsed_ms": snap.get("elapsed_ms"),
            "usage": usage,
        },
        **fields,
    )


def _final_view(snap: dict, browser) -> dict:
    """Re-read after DONE for evidence; never changes status. Never raises."""
    page = snap.get("page") or {}
    decisions = snap.get("decisions") or []
    decision = (decisions[-1] if decisions else None) or {}
    at_decision = decision.get("fingerprint") or page.get("fingerprint")
    if browser is None:
        return {"error": "no browser to re-read"}
    try:
        fresh = browser.observe(screenshot=False) or {}
        # Nothing below may raise: a browser that answers with anything but a page
        # reports like a failed re-read instead of escaping past this function.
        if not isinstance(fresh, dict):
            return {"error": f"observe returned {type(fresh).__name__}, not a page"}
    except Exception as exc:  # a probe must never turn a finished run into a crash
        return {"error": str(exc)[:200] or exc.__class__.__name__}
    seen = fresh.get("fingerprint")
    return {
        "page_changed_since_decision": None if not (at_decision and seen) else at_decision != seen,
        "url": fresh.get("url"),
        "title": fresh.get("title"),
    }


def _run_event(identity, *, stage: str) -> dict:
    """Per-run log record (start + finish share ``run_id``)."""
    return {"event": "run", "stage": stage, **(identity or {})}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Drive a terminal-browser tab with Jev decisions.")
    parser.add_argument("--goal", default=None)
    parser.add_argument(
        "--check", action="store_true", help="Print startup statuses as JSON and exit. Needs no --goal."
    )
    parser.add_argument("--url", default=None, help="Page to open. Omit to re-attach to the last driven page.")
    parser.add_argument("--tab", choices=("new",), default="new")
    parser.add_argument("--target", dest="target_id", default=None, help="Attach to this CDP target id (explicit).")
    parser.add_argument("--browser", dest="browser_key", default=None)
    parser.add_argument("--max-steps", type=int, default=20)
    parser.add_argument(
        "--time-budget-s",
        dest="time_budget_s",
        type=int,
        default=None,
        help=(
            f"Stop this run after N seconds of deciding (1..{TIME_BUDGET_CAP}). Checked before "
            "every model call and before every click or type; a decision that outlives it is "
            "discarded. Omit for no inner deadline, and note timeout_s stays the outer kill. "
            "The clock starts at the first decision, not at tab creation."
        ),
    )
    parser.add_argument("--navigate", action="store_true", help="With --target, also Page.navigate to --url.")
    parser.add_argument(
        "--deny-name",
        dest="deny_names",
        action="append",
        default=None,
        help=(
            "Never offer an element whose name matches this regex to the model (repeatable). "
            "A denied element gets no index, so it cannot be chosen, clicked, or typed into."
        ),
    )
    parser.add_argument("--cdp", dest="cdp_url", default=None, help="Explicit CDP websocket or http discovery URL.")
    parser.add_argument(
        "--background",
        action="store_true",
        help="Attach to --cdp instead of a visible pane. Does not launch a hidden browser.",
    )
    parser.add_argument("--json", action="store_true", help="Plugin contract: browser meta line, then JSON ticks.")
    parser.add_argument("--watch", action="store_true", help="Drive a visible terminal-browser pane.")
    parser.add_argument(
        "--debug",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="Draw score outlines and include an insight trace. Off unless the user asks.",
    )
    args = parser.parse_args(argv)
    # --goal is required to drive, but not to ask whether driving is possible.
    if not args.check and not (args.goal or "").strip():
        parser.error("the following arguments are required: --goal (or pass --check)")
    return args


def emit_json(payload: dict, *, event: dict | None = None, stream=None, flush: bool = True) -> None:
    """Print one JSON line, and optionally record the same payload in the run log.

    One writer for both CLIs: the print and the event always describe the same
    result, and a new entry point gets the contract by calling this.
    """
    if event is not None:
        write_event(event)
    print(json.dumps(payload), file=stream or sys.stdout, flush=flush)


def _print_blocked(error: str, *, stream=None, flush: bool = False) -> int:
    """Print blocked status and return 1 (resolve stream at call time)."""
    emit_json({"status": "blocked", "error": error}, stream=stream or sys.stderr, flush=flush)
    return 1


def _blocked_fault(args, url, exc, *, why: bool = True) -> int:
    """Report a refusal after discovery, log it, and exit 1. Never raises.

    A dead endpoint, a lost CDP socket and a failed navigation all arrive here as
    RuntimeError/ValueError/TimeoutError. Unreported they reach the caller as a
    traceback ("driver failed with no output"); reported they are the same blocked
    shape every other refusal uses.
    """
    message = str(exc) or exc.__class__.__name__
    emit_json({"status": "blocked", "error": message}, stream=sys.stderr)
    event = {"event": "blocked", "goal": args.goal, "status": "blocked", "error": message, "url": url}
    if why:
        event["why"] = message
    write_event(event)
    return 1


def _prepare_drive(args):
    """Validate drive args and install the denylist. Returns an exit code on reject."""
    if args.max_steps < 1 or args.max_steps > MAX_STEPS:
        return _print_blocked(f"--max-steps must be 1..{MAX_STEPS}")
    if args.time_budget_s is not None and not (1 <= args.time_budget_s <= TIME_BUDGET_CAP):
        return _print_blocked(f"--time-budget-s must be 1..{TIME_BUDGET_CAP}")
    # Installed before the agent is built: the denylist is read by every decision
    # this run makes, and a pattern that cannot compile is rejected here rather
    # than after a browser and a paid call.
    try:
        model_mod.set_deny_names(args.deny_names)
    except ValueError as exc:
        return _print_blocked(str(exc))
    return None


def _discover_browser(args, launch: str):
    """Discover (and optionally note a spawn). Returns found, or an exit code."""
    try:
        found = discover(
            explicit=args.cdp_url,
            launch_url=launch,
            watch=args.watch,
            background=args.background,
        )
    except WatchUnavailable as exc:
        return _print_blocked(str(exc), stream=sys.stdout, flush=True)
    return found


def continuable_or_adopted():
    """Reuse the remembered page, else the one tab a relaunched browser restored.

    Both entry paths (drive and read) go through this. Without the fallback a drive
    with no url blocked with "No page to reuse" whenever the browser had restarted,
    while a read opened a second tab beside the restored one.
    """
    continuable = find_continuable_page()
    if not continuable[0]:
        continuable = adoptable_page()
    return continuable


def plan_lease(args, *, url, launch: str, mod, refused) -> tuple[dict | None, int | None]:
    """Choose and install the tab lease. Returns (plan, None) or (None, exit code).

    The sequence both CLIs run: continue-or-adopt, choose the tab, refuse a
    url-less call with nothing to reuse, install. `mod` is the caller's own module
    so a test patch on the entry point's `continuable_or_adopted`/`set_lease` is
    the binding that fires. `refused(missing, plan)` shapes the caller's refusal.
    """
    continuable = (None, None)
    dropped = None
    if not args.target_id:
        mod._log_continuity("lookup")
        continuable = mod.continuable_or_adopted()
        dropped = None if continuable[0] else browser_mod.LAST_CONTINUITY
    plan = choose_lease(
        url=url,
        target_id=args.target_id,
        continuable=continuable,
        default_url=launch,
        navigate_explicit=getattr(args, "navigate", True),
        dropped=dropped,
    )
    missing = no_page_error(plan, url)
    if missing:
        return None, refused(missing, plan)
    mod.set_lease(
        tab=plan["tab"],
        target_id=plan["target_id"],
        browser_key=getattr(args, "browser_key", None),
        navigate=plan["navigate"],
    )
    return plan, None


def _plan_lease(args, *, url, launch: str) -> tuple[dict | None, int | None]:
    """Drive's plan_lease: refuse a url-less call with nothing to reuse."""

    def refused(missing, plan):
        write_event(
            {"event": "blocked", "goal": args.goal, "error": missing, "continuity": plan.get("continuity")}
        )
        emit_json({"status": "blocked", "error": missing, "reason": "no_page"})
        return 1

    return plan_lease(args, url=url, launch=launch, mod=sys.modules[__name__], refused=refused)


def _open_agent(args, *, plan: dict, found, visibility: str):
    """Build the agent and run identity; optionally print the JSON browser meta line."""
    continuity = plan["continuity"]
    if args.json:
        meta = {
            "event": "browser",
            "source": found.source,
            "cdp_url": found.ws_url,
            "auto_launched": found.auto_launched,
            "visibility": visibility,
            "log": str(JSONL_PATH),
        }
        if continuity:
            meta["continuity"] = continuity
        emit_json(meta)
    identity = {
        # One id for this run's start and finish lines. It is the pane-idle signal
        # the live harness reads: an id that started and never finished means a
        # drive is still in flight (or died), so the next run must wait.
        "run_id": uuid.uuid4().hex,
        "goal": args.goal,
        "url": args.url,
        "continuity": continuity or ("new-tab" if plan["tab"] == "new" else "target"),
        "target_id": plan["target_id"],
        "source": found.source,
        "visibility": visibility,
        "version": __version__,
    }
    agent_cls = WatchAgent if args.watch else DriveAgent
    extra = {} if args.time_budget_s is None else {"time_budget_s": args.time_budget_s}
    agent = agent_cls(plan["agent_url"], args.goal, screenshots=False, debug=args.debug, **extra)
    return agent, identity


def _emit_tick(args, snap, rec):
    emit_json(rec, event=trace_fields(snap, rec, goal=args.goal))


def _refuse_unsupported(args, agent) -> int | None:
    refused = unsupported_goal(args.goal)
    if not refused:
        return None
    snap = agent.snapshot()
    snap["status"] = "blocked"
    snap["stop_reason"] = refused
    agent.state["status"] = "blocked"
    agent.state["stop_reason"] = refused
    rec = tick_record(snap, debug=args.debug, page_text=((snap.get("page") or {}).get("text") or ""))
    _emit_tick(args, snap, rec)
    return 1


def _tick_loop(args, agent) -> int:
    """Run ticks until done/blocked/max-steps. Returns the process exit code."""
    steps = 0
    snap = agent.snapshot()
    while agent.state["status"] not in {"done", "blocked"}:
        if steps >= args.max_steps:
            kinds = {item.get("kind") for item in snap.get("history") or []}
            why = REASON_WHY["max_steps"]
            if kinds and kinds <= {"scroll", "wait"}:
                why = REASON_WHY["scroll_only"]
            rec = tick_record(
                snap,
                debug=args.debug,
                status="blocked",
                error="max-steps",
                reason="max_steps",
                why=why,
                page_text=(snap.get("page") or {}).get("text") or "",
            )
            if args.debug and isinstance(rec.get("insight"), dict):
                rec["insight"]["why"] = why
            _emit_tick(args, snap, rec)
            return 1
        snap = agent.command("tick")
        steps += 1
        budget_stop = snap.get("stop_reason") == "time_budget"
        rec = tick_record(
            snap,
            debug=args.debug,
            # error=="timeout" maps to stopped_reason time_budget in the taxonomy.
            error="timeout" if budget_stop else None,
            why=TIME_BUDGET_WHY if budget_stop else None,
            final_view=_final_view(snap, (agent.state or {}).get("browser"))
            if snap.get("status") == "done"
            else None,
        )
        _emit_tick(args, snap, rec)
    return 0 if agent.state["status"] == "done" else 1


def _drive(args) -> int:
    """Discover a browser, lease a tab, run ticks."""
    url = args.url
    launch = url or DEFAULT_LAUNCH
    agent = None
    identity: dict | None = None
    # try wraps every early return so finally still writes close-time evidence.
    try:
        try:
            found = _discover_browser(args, launch)
            if isinstance(found, int):
                return found
            connect(found.ws_url)
            plan, err = _plan_lease(args, url=url, launch=launch)
        except (ValueError, RuntimeError, TimeoutError) as exc:
            # A dead endpoint is a refusal too: discover() normalizes an explicit
            # CDP URL and connect() opens it, and both raise RuntimeError before a
            # tab exists. An uncaught one is a traceback to the caller.
            return _blocked_fault(args, url, exc)
        if err is not None:
            return err
        visibility = "background" if args.background else "terminal-browser-pane"
        try:
            agent, identity = _open_agent(args, plan=plan, found=found, visibility=visibility)
        except (ValueError, RuntimeError, TimeoutError) as exc:
            # Opening the tab can fail before any tick: a dead host, a refused page.
            return _blocked_fault(args, url, exc, why=False)
        write_event(_run_event(identity, stage="start"))
        refused = _refuse_unsupported(args, agent)
        if refused is not None:
            return refused
        try:
            return _tick_loop(args, agent)
        except (ValueError, RuntimeError, TimeoutError) as exc:
            return _blocked_fault(args, url, exc)
    finally:
        if agent is not None:
            agent.close()
            try:
                write_event(_run_event(identity, stage="finish"))
            except Exception:
                pass


def main(argv=None) -> int:
    args = parse_args(argv)
    if args.check:
        # Statuses only: no browser, no model call, no key material. Exit 0 either
        # way so a shell script can read the JSON without treating a missing
        # dependency as a crash.
        emit_json(preflight())
        return 0
    rejected = _prepare_drive(args)
    if rejected is not None:
        return rejected
    return _drive(args)


if __name__ == "__main__":
    raise SystemExit(main())
