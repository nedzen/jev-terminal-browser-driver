"""Stale-page recovery and click idempotence.

When the page moves under a decision, the loop tries once more on a fresh read
rather than losing the step: `retry_fill` re-types into the same label, `retry_click`
re-clicks it. The label matcher (`_click_named`) recovers a control whose count
changed. The undo guards (`would_undo`) stop a retry or a model choice from
reversing an earlier click.

Every function here takes the agent as its first argument: the state and the
browser live there, and keeping the loop's own methods on `DriveAgent` is what the
source-level tests in tests/test_geometry_probe.py pin.
"""

import re

from .probe import without_counts
from .readiness import REASON_WHY

_PAGINATION = re.compile(r"^(next|previous|prev|more|load more|show more|continue|older|newer)\b|[›»→←‹«]|^\d+$")
_REPEAT_GOAL = re.compile(r"\b(twice|times|each|every|until|pages|all of)\b")


def _label_stem(label: str) -> str:
    """Drop a leading count so '12 comments' still matches '13 comments'."""
    parts = label.split(None, 1)
    if len(parts) == 2 and parts[0].isdigit():
        return parts[1].strip()
    return label.strip()


def _observed_label(page: dict | None, target) -> str:
    """Observed label for a target index, or ""."""
    from .model import action_space

    if not isinstance(target, str) or not target:
        return ""
    elements = action_space((page or {}).get("actions") or [])[0]
    for element in elements:
        if isinstance(element, dict) and str(element.get("index")) == target:
            label = str(element.get("label") or "").strip()
            if label:
                return label.split(";")[0].strip()
    return ""


def _click_named(actions, label: str):
    """Find the click target again. Exact label, or the same stem when the count changed."""
    exact = []
    stemmed = []
    want = _label_stem(label)
    for item in actions:
        if item.get("kind") != "click":
            continue
        got = (item.get("label") or "").split(" → ")[0].strip()
        if got == label:
            exact.append(item)
        elif want != label and _label_stem(got) == want:
            stemmed.append(item)
    if exact:
        return exact[0]
    if len(stemmed) == 1:
        return stemmed[0]
    return None


def control_state(action: dict, page: dict) -> dict:
    """What a control was when it was clicked: identity, position, label, flags."""
    rect = action.get("rect") or {}
    scroll = page.get("scroll") or {}
    return {
        "node": action.get("node"),
        "url": page.get("url"),
        "x": float(rect.get("x") or 0) + float(scroll.get("x") or 0),
        "y": float(rect.get("y") or 0) + float(scroll.get("y") or 0),
        "label": action.get("label"),
        "shape": without_counts(action.get("label")),
        "flags": tuple(action.get(key) for key in ("checked", "selected")),
    }


def repeats_ok(goal: str, control: dict) -> bool:
    """Pagination and goals that ask for repeats may follow the same label again."""
    label = str(control.get("label") or "").strip().lower()
    return bool(_PAGINATION.search(label) or _REPEAT_GOAL.search(str(goal or "").lower()))


def remember_click(agent, action: dict, page: dict, after_url: str | None = None) -> None:
    """Record a click that landed, so the next one can be checked against it."""
    if action.get("kind") == "click":
        record = {**control_state(action, page), "led_to": after_url}
        agent._clicked = [*getattr(agent, "_clicked", []), record]


def would_undo(agent, action: dict, page: dict) -> bool:
    """Stop instead of undoing a toggle or following the same link a second time."""
    if action.get("kind") != "click":
        return False
    now = control_state(action, page)
    for before in getattr(agent, "_clicked", []):
        led_to = before.get("led_to")
        if led_to and led_to.split("#")[0] != (before["url"] or "").split("#")[0] and not repeats_ok(
            agent.state.get("goal"), now
        ):
            if before["shape"] == now["shape"] and now["url"] != before["url"]:
                state = agent.state
                state["status"] = "done"
                state["stop_reason"] = "already_followed"
                agent._write_event(
                    {
                        "event": "done",
                        "goal": state.get("goal"),
                        "reason": "already_followed",
                        "label": now["label"],
                        "why": REASON_WHY["already_followed"],
                    }
                )
                return True
        if before["url"] != now["url"]:
            continue
        same = (before["node"] is not None and before["node"] == now["node"]) or (
            abs(before["x"] - now["x"]) < 8 and abs(before["y"] - now["y"]) < 8
        )
        if not same:
            continue
        if before["shape"] == now["shape"] and before["flags"] == now["flags"]:
            continue
        state = agent.state
        state["status"] = "blocked"
        state["stop_reason"] = "toggle_undo"
        agent._write_event(
            {
                "event": "blocked",
                "goal": state.get("goal"),
                "reason": "toggle_undo",
                "label": now["label"],
                "why": f"{REASON_WHY['toggle_undo']} Was {before['label']!r}, now {now['label']!r}.",
            }
        )
        return True
    return False


def note_unexecuted(agent, exc: BaseException | None = None) -> bool:
    """Count decisions that raised before anything was performed. Two on the same target stops the run."""
    decision = (agent.state.get("decisions") or [None])[-1] or {}
    operation = decision.get("operation")
    if operation not in {"TYPE_TEXT", "CLICK", "SELECT", "PRESS_ENTER"}:
        return False
    key = (operation, decision.get("target") or decision.get("choice"))
    if key == getattr(agent, "_unexecuted_key", None):
        agent._unexecuted_count = getattr(agent, "_unexecuted_count", 0) + 1
    else:
        agent._unexecuted_key = key
        agent._unexecuted_count = 1
    if agent._unexecuted_count < 2:
        return False
    message = str(exc or "")
    if "covered" in message:
        reason = "covered_target"
    elif operation == "CLICK":
        reason = "click_not_sent"
    elif "Field changed" in message:
        reason = "field_changed"
    else:
        reason = "stale_page"
    agent.state["decision"] = None
    agent.state["status"] = "blocked"
    agent.state["stop_reason"] = reason
    agent._write_event(
        {
            "event": "blocked",
            "goal": agent.state.get("goal"),
            "reason": reason,
            "why": REASON_WHY[reason],
            "kind": operation,
        }
    )
    return True


def retry_fill(agent, decision: dict, label: str, *, field_text, field_context) -> dict | None:
    """The feed changed during the decision. Type into the same label on a fresh read."""
    from .browser import StalePage

    state = agent.state
    browser = state.get("browser")
    if browser is None:
        return None
    page = state.get("page") or {}
    safe_page = {"title": page.get("title") or "", "text": page.get("text") or ""}
    try:
        text, helper = field_text(
            field_context(
                state.get("goal") or "",
                {"label": label, "role": "", "value": ""},
                safe_page,
                state.get("history") or [],
            )
        )
    except (RuntimeError, ValueError) as exc:
        agent._write_event({"event": "retry_fill", "goal": state.get("goal"), "label": label, "why": str(exc)})
        return None
    action = None
    for _ in range(2):
        page = browser._observe_once(screenshot=False)
        action = next(
            (
                item
                for item in (page.get("actions") or [])
                if item.get("kind") == "fill" and (item.get("label") or "").split(" → ")[0].strip() == label
            ),
            None,
        )
        if action is None:
            return None
        if agent._time_budget_spent():
            # The re-read cost the remaining budget. Discard the retry rather
            # than typing into a field past the deadline.
            return agent._stop_time_budget()
        try:
            browser.act(action, page, text=text)
            break
        except StalePage:
            action = None
    if action is None:
        return None
    state["page"] = browser.observe(screenshot=getattr(agent, "screenshots", False))
    history = state.setdefault("history", [])
    history.append(
        {
            "step": len(history) + 1,
            "action": label,
            "kind": "fill",
            "operation": "TYPE_TEXT",
            "text": text,
            "text_helper": helper.get("model") if isinstance(helper, dict) else None,
            "page_changed": True,
            "usage": {},
        }
    )
    extra = helper if isinstance(helper, dict) else {}
    state.setdefault("text_calls", []).append({"field": label, "value": text, **extra})
    state["decision"] = None
    state["status"] = "ready"
    agent._write_event(
        {
            "event": "retry_fill",
            "goal": state.get("goal"),
            "label": label,
            "typed": text[:80],
            "why": "Typed into the same field after the page changed.",
        }
    )
    return agent.snapshot()


def retry_click(agent, decision: dict, label: str) -> dict | None:
    """The page changed during the decision. Click the same label on a fresh read."""
    from .browser import StalePage

    state = agent.state
    browser = state.get("browser")
    if browser is None:
        return None
    action = None
    for _ in range(2):
        page = browser._observe_once(screenshot=False)
        action = _click_named(page.get("actions") or [], label)
        if action is None:
            return None
        if agent._would_undo(action, page):
            return agent.snapshot()
        if agent._time_budget_spent():
            # Same as the fill path: no click lands after the deadline.
            return agent._stop_time_budget()
        try:
            # The page was re-read on the line above, so the probe's settle
            # window has nothing left to wait for: it would re-decide the
            # node we just decided, 0.6s later, and reach the same answer.
            browser.act(action, page, reprobe=False)
            break
        except StalePage:
            action = None
    if action is None:
        agent._write_event(
            {
                "event": "blocked",
                "goal": state.get("goal"),
                "reason": "click_not_sent",
                "label": label,
                "why": REASON_WHY["click_not_sent"],
            }
        )
        return None
    state["page"] = browser.observe(screenshot=getattr(agent, "screenshots", False))
    remember_click(agent, action, page, state["page"].get("url"))
    history = state.setdefault("history", [])
    history.append(
        {
            "step": len(history) + 1,
            "action": (action.get("label") or label).split(" → ")[0].strip(),
            "kind": "click",
            "operation": "CLICK",
            "page_changed": True,
            "usage": {},
        }
    )
    state["decision"] = None
    state["status"] = "ready"
    agent._write_event(
        {
            "event": "retry_click",
            "goal": state.get("goal"),
            "label": label,
            "why": "Clicked the same control after the page changed.",
        }
    )
    return agent.snapshot()


class RetryMethods:
    """The DriveAgent seams for stale retries and click idempotence.

    The bodies live in the module functions above; these are the names the loop
    and its tests call, kept on the agent so a `DriveAgent.__new__` double works.
    """

    @staticmethod
    def _control_state(action, page):
        return control_state(action, page)

    def _remember_click(self, action, page, after_url=None):
        remember_click(self, action, page, after_url)

    def _repeats_ok(self, control):
        return repeats_ok(self.state.get("goal"), control)

    def _would_undo(self, action, page):
        return would_undo(self, action, page)

    def _note_unexecuted(self, exc=None):
        return note_unexecuted(self, exc)
