"""What a drive tells its caller: tick rows in, one small result out. Stdlib only."""

from __future__ import annotations

import json

PAGE_TEXT_LIMIT = 2000
# Optional on a tick row; absent when empty.
_TICK_OPTIONAL = ("page_text", "why", "reason", "omitted_actions", "error", "degenerate")

_CONTINUE = "Call drive again with what is left of the goal. Omit url to stay on this page."
_MOVED = "The page moved before the click was sent. Call drive again with the same goal, without url."
# The next move, given only when it applies: small models follow one instruction in the
# result far better than a glossary in the tool description.
NEXT = {
    "done": "Check that page_text shows the goal was met before you report success.",
    "max_steps": _CONTINUE,
    "time_budget": _CONTINUE,
    "click_not_sent": _MOVED,
    "stale_page": _MOVED,
    "field_changed": _MOVED,
    "covered_target": "Something covers the control. Drive again to close the popup or dialog first, without url.",
    "toggle_undo": "The earlier click already worked. Do not repeat it.",
    "already_followed": "The link was already followed. Do not repeat it.",
    "shell": "The page was still loading. Call read to look at it.",
    "weak_done": "It is unclear whether the goal was met. Call read to check.",
    "low_confidence": "The goal was unclear for this page. Call read to look, then drive with a more specific goal.",
    "scrolled": "Do not collect rows with drive. Call read with a script and scrolls: one call reads them all.",
    "extract": "drive does not collect data. Call read with a script.",
    "unsupported": "Screenshots are not available. Use page_text, or call read.",
    "missing_value": "Ask the user for that value, then call drive again with it in the goal, without url.",
    "no_page": "Pass url.",
    "no_browser": "Tell the user this error word for word. Do not guess about their terminal.",
    "model_blocked": (
        "The next step was not visible. If the page wants a login, a captcha or a payment, ask the user to do it in "
        "the browser beside them, then call drive again without url. Otherwise call read to see what is there."
    ),
}


def build_tick_row(base: dict, **fields) -> dict:
    """One tick row: base keys always, optional fields only when they say something."""
    row = dict(base)
    for name in _TICK_OPTIONAL:
        value = fields.get(name)
        if value or (name == "page_text" and value is not None):
            row[name] = value[:PAGE_TEXT_LIMIT] if name == "page_text" else value
    return row


def parse_json_lines(text: str) -> list[dict]:
    rows = []
    for line in (text or "").splitlines():
        if line.lstrip().startswith("{"):
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


def error_result(message: str, reason: str | None = None) -> dict:
    result = {"status": "error", "error": message}
    if reason:
        result.update(reason=reason, next=NEXT[reason])
    return result


def drive_result(rows: list[dict], error: str | None = None) -> dict:
    """Fold tick rows into the caller's result."""
    ticks = [row for row in rows if row.get("status")]
    last = ticks[-1] if ticks else {}
    error = error or last.get("error")
    if not ticks:
        return error_result(error or "The driver stopped without a result.")
    status = "error" if error else "done" if last["status"] == "done" else "blocked"
    reason = "done" if status == "done" else last.get("reason") or ("time_budget" if error == "timeout" else None)
    actions = [row["last_action"] for row in ticks if row.get("last_action") not in {None, "DONE", "BLOCKED"}]
    only_scrolled = len(actions) > 2 and all(action.startswith("Scroll ") for action in actions)
    if only_scrolled and not error:
        next_move = NEXT["scrolled"]
    else:
        next_move = NEXT.get(reason) or (None if status == "error" else NEXT["model_blocked"])
    result = {
        "status": status,
        "url": last.get("url"),
        "actions": actions,
        "reason": None if status == "done" else reason,
        "why": None if status == "done" else last.get("why"),
        "error": error,
        "next": next_move,
        "page_text": last.get("page_text"),
    }
    return {key: value for key, value in result.items() if value is not None}
