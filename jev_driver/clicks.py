"""Is this the same control? Used to find a control again, and to not undo a click."""

import re

_COUNTS = re.compile(r"\d[\d.,]*\s*[KMBkmb]?")
_PAGING = re.compile(r"^(next|previous|prev|more|load more|show more|continue|older|newer)\b|[›»→←‹«]|^\d+$")
_REPEAT_GOAL = re.compile(r"\b(twice|times|each|every|until|pages|all of)\b")


def without_counts(value):
    """Live feeds tick like counts and relative times. Those must not cancel a click."""
    return _COUNTS.sub("#", value) if isinstance(value, str) else value


def _state(action: dict) -> tuple:
    return action.get("checked"), action.get("selected")


def find_again(page: dict, wanted: dict) -> dict | None:
    """The control on a fresh read, in the same state: the same label, or the only one that differs by a count."""
    alike = [
        a for a in page["actions"]
        if a["kind"] == wanted["kind"] and without_counts(a["label"]) == without_counts(wanted["label"])
        and _state(a) == _state(wanted)
    ]
    exact = [a for a in alike if a["label"] == wanted["label"]]
    return exact[0] if exact else alike[0] if len(alike) == 1 else None


def click_record(action: dict, page: dict, led_to: str) -> dict:
    """What a control was when it was clicked."""
    rect, scroll = action.get("rect") or {}, page.get("scroll") or {}
    return {
        "node": action.get("node"), "url": page["url"], "led_to": led_to, "label": action["label"],
        "at": (rect.get("x", 0) + scroll.get("x", 0), rect.get("y", 0) + scroll.get("y", 0)),
        "state": _state(action),
    }


def undoes(clicked: list[dict], action: dict, page: dict, goal: str) -> str | None:
    """Why this click would undo the run's own work: `toggle_undo`, `already_followed`, or None."""
    now = click_record(action, page, "")
    repeats = _PAGING.search(now["label"].strip().lower()) or _REPEAT_GOAL.search(goal.lower())
    for before in clicked:
        moved = before["led_to"].split("#")[0] != before["url"].split("#")[0]
        if moved and not repeats and before["label"] == now["label"] and before["url"] != now["url"]:
            return "already_followed"
        near = all(abs(a - b) < 8 for a, b in zip(before["at"], now["at"]))
        if before["url"] == now["url"] and (before["node"] == now["node"] or near):
            if (without_counts(before["label"]), before["state"]) != (without_counts(now["label"]), now["state"]):
                return "toggle_undo"
    return None
