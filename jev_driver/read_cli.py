#!/usr/bin/env python3
"""Read the driver's tab: outline, or a caller script. No Jev loop.

Packaged so `wwwdrive read` works without a checkout; `scripts/read.py` is a shim.
"""

import argparse
import sys

from .browser import Browser, _log_continuity, set_lease  # noqa: F401 — plan_lease reads them via this module
from .cdp import connect
from .cli import (
    DEFAULT_LAUNCH,
    continuable_or_adopted,  # noqa: F401 — plan_lease reads it via this module
    emit_json,
    plan_lease,
)
from .discover import WatchUnavailable, discover
from .page_read import read_hud_detail, read_hud_payload, read_page
from .runlog import write_event

BLOCKED_KEYS = {"success": False, "status": "blocked"}


def parse_args(argv=None):
    parser = argparse.ArgumentParser(description="Read structured data from the visible tab.")
    parser.add_argument("--url", default=None)
    parser.add_argument("--script", default=None)
    parser.add_argument("--scrolls", type=int, default=0)
    parser.add_argument("--target", dest="target_id", default=None)
    parser.add_argument("--cdp", dest="cdp_url", default=None)
    parser.add_argument("--background", action="store_true")
    parser.add_argument("--json", action="store_true")
    parser.add_argument("--debug", action=argparse.BooleanOptionalAction, default=False)
    return parser.parse_args(argv)


def _blocked(error: str) -> int:
    """Read's refusal shape: no browser, no page, or a dead endpoint. Exit 1."""
    emit_json({**BLOCKED_KEYS, "error": error})
    return 1


def main(argv=None) -> int:
    args = parse_args(argv)
    launch = args.url or DEFAULT_LAUNCH
    try:
        found = discover(explicit=args.cdp_url, launch_url=launch, background=args.background)
        connect(found.ws_url)
    except WatchUnavailable as exc:
        return _blocked(str(exc))
    except (ValueError, RuntimeError, TimeoutError) as exc:
        # discover() normalizes an explicit CDP URL and connect() opens it: both
        # raise RuntimeError for a dead endpoint, and an uncaught one is a crash.
        return _blocked(str(exc))

    def refused(missing, plan):
        write_event({"event": "read", "success": False, "error": missing, "continuity": plan.get("continuity")})
        return _blocked(missing)

    plan, err = plan_lease(args, url=args.url, launch=launch, mod=sys.modules[__name__], refused=refused)
    if err is not None:
        return err
    browser = None
    try:
        browser = Browser(plan["agent_url"])
        browser.debug = args.debug
        browser.restore_hud()
        # Paint before and after: a slow read must show as work in progress, and
        # the panel must end up describing the page this read actually touched.
        browser.paint_hud(read_hud_payload(url=args.url or "", script=args.script, scrolls=args.scrolls))
        result = read_page(browser, args.script, args.scrolls)
        browser.paint_hud(
            read_hud_payload(
                url=result.get("url") or args.url or "",
                script=args.script,
                scrolls=args.scrolls,
                status="read",
                detail=read_hud_detail(result),
            )
        )
    except (ValueError, RuntimeError, TimeoutError) as exc:
        result = {**BLOCKED_KEYS, "error": str(exc)}
        if browser is not None:
            browser.paint_hud(
                read_hud_payload(
                    url=args.url or "",
                    script=args.script,
                    scrolls=args.scrolls,
                    status="blocked",
                    reason=str(exc),
                )
            )
    visibility = "background" if args.background else "terminal-browser-pane"
    result["browser"] = {"source": found.source, "visibility": visibility}
    if plan.get("continuity"):
        result["browser"]["continuity"] = plan["continuity"]
    outline = result.get("outline")
    write_event(
        {
            "event": "read",
            "url": result.get("url") or args.url,
            "scrolls": args.scrolls,
            "script": (args.script or "")[:400] or None,
            "success": bool(result.get("success")),
            "error": result.get("error"),
            "continuity": plan.get("continuity"),
            "outline": len(outline) if isinstance(outline, list) else None,
        }
    )
    emit_json(result)
    return 0 if result.get("success") else 1


if __name__ == "__main__":
    raise SystemExit(main())
