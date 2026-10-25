"""Drive loop: observe → decide → act, plus the command that runs one tick.

The gate that may stop a run is `gates.FinishGates`, the overlay payload is
`hud.py`, and stale-page recovery is `act_retry.py`.
"""

import base64
import time
from pathlib import Path

from plugin.core.trace import label_of  # noqa: F401 — re-exported: callers import it from here

from . import act_retry
from .act_retry import RetryMethods
from .browser import Browser, StalePage
from .gates import FinishGates
from .hud import hud_payload
from .model import action_space, choose, field_context, field_text
from .questions import MAX_STEPS
from .readiness import (
    REASON_WHY,
    why_text,
)
from .runlog import write_event

TIME_BUDGET_WHY = REASON_WHY["time_budget"]

# `_why` and `_click_named` used to be defined here; callers still import them.
_why = why_text
_click_named = act_retry._click_named

_TERMINAL = {"DONE", "BLOCKED"}


def _top_operation(decision) -> str | None:
    probs = (decision or {}).get("operation_probabilities") or {}
    if not probs:
        return None
    return max(probs.items(), key=lambda kv: float(kv[1] or 0))[0]


def _performs_input(decision) -> bool:
    """False for DONE/BLOCKED (settle-only). Uses ``choice`` only, not ``operation``."""
    return (decision or {}).get("choice") not in _TERMINAL


class DriveAgent(FinishGates, RetryMethods):
    """Observe → decide → act, with finish/stop gates and optional debug HUD."""

    LOOK_SCROLLS = 3
    HYDRATE_MIN_ACTIONS = 8
    HYDRATE_MAX_ROUNDS = 3
    HYDRATE_SHELL_ROUNDS = 8
    HYDRATE_SLEEP_S = 0.4
    sleep = staticmethod(time.sleep)

    def __init__(self, url, goals, *, debug=False, time_budget_s=None, record_dir=None, screenshots=False):
        task = goals.strip() if isinstance(goals, str) else "\n".join(goals).strip()
        if not task:
            raise ValueError("Supply a task")
        plan = [task]
        self.pending_text = None
        self.browser = Browser(url)
        self.record_dir = Path(record_dir) if record_dir else None
        self.screenshots = screenshots or bool(record_dir)
        try:
            page = self.browser.observe(screenshot=self.screenshots)
        except Exception:
            self.browser.close()
            raise
        self.state = dict(
            browser=self.browser,
            goal="\n".join(plan),
            page=page,
            decision=None,
            history=[],
            status="ready",
            plan=plan,
            plan_index=0,
            decisions=[],
            text_calls=[],
            elapsed_ms=0,
            started_at=None,
            record=bool(self.record_dir),
        )
        if self.record_dir:
            self.record_dir.mkdir(parents=True, exist_ok=True)
            (self.record_dir / "000000.jpg").write_bytes(base64.b64decode(page["screenshot"]))
        self.debug = debug
        # Optional inner deadline; timeout_s stays the outer subprocess kill.
        self.time_budget_s = None if time_budget_s in (None, "") else int(time_budget_s)
        self._budget_deadline = None
        self._budget_stopped = False
        self._unexecuted_key = None
        self._unexecuted_count = 0
        self._weak_done = 0
        self._degenerate_streak = 0
        self._clicked = []
        self._start_url = (self.state.get("page") or {}).get("url")
        browser = self.state.get("browser")
        if browser is not None:
            browser.debug = debug
            if debug:
                browser.paint_hud(self._hud_payload())

    def snapshot(self):
        return {
            **{k: v for k, v in self.state.items() if k != "browser"},
            "elements": action_space(self.state["page"]["actions"])[0],
        }

    def run(self):
        while self.state["status"] not in {"done", "blocked"}:
            yield self.command("tick")

    def __enter__(self):
        return self

    def __exit__(self, *_args):
        self.close()

    def _write_event(self, event) -> None:
        """Write through this module's binding, so a test patch on `write_event` fires."""
        write_event(event)

    # ------------------------------------------------------------------ tick

    def _core_command(self, name, body=None):
        """Dispatch one command. `tick` is predict then act; the halves are below."""
        if name == "tick":
            try:
                self.command("predict", {})
                return self.command("act", {"fingerprint": self.state["page"]["fingerprint"]})
            except StalePage:
                state = self.state
                state["decision"] = None
                state["status"] = "ready"
                state["page"] = state["browser"].observe(screenshot=self.screenshots)
                state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
                return self.snapshot()
        if name == "predict":
            return self._predict()
        if name != "act":
            raise ValueError("Unknown command")
        return self._execute_act(body or {})

    def _predict(self):
        """Observe, then ask the model for one operation."""
        state = self.state
        if not state["browser"]:
            raise ValueError("Start a demo first")
        if state["started_at"] is None:
            state["started_at"] = time.perf_counter()
        if not state["browser"].fresh(state["page"]):
            state["page"] = state["browser"].observe(screenshot=self.screenshots)
        state["decision"] = None
        if state["status"] in {"done", "blocked"}:
            raise ValueError("This run has stopped. Start a fresh demo.")
        if len(state["decisions"]) >= MAX_STEPS * 2:
            raise ValueError("Reached the demo's model-call budget")
        state["decision"] = choose(state["page"], state["goal"], state["history"])
        state["decisions"].append(
            {
                **state["decision"],
                "fingerprint": state["page"]["fingerprint"],
                "elapsed_ms": round((time.perf_counter() - state["started_at"]) * 1000),
            }
        )
        state["status"] = "predicted"
        return self.snapshot()

    def _fill_text(self, action, page):
        """Value to type: reuse the one this decision already generated, or ask."""
        context = field_context(self.state["goal"], action, page, self.state["history"])
        # Node is in the cache key so same-labeled fields do not share typed text (#191).
        cache_key = (action.get("node"), context)
        if self.pending_text and self.pending_text[0] == cache_key:
            _, text, helper = self.pending_text
            return text, helper
        text, helper = field_text(context)
        self.pending_text = (cache_key, text, helper)
        self.state["text_calls"].append({**helper, "field": action["label"], "value": text})
        return text, helper

    def _execute_act(self, body):
        """Perform the pending decision, then re-observe."""
        state = self.state
        decision, page = state["decision"], state["page"]
        if not decision or body.get("fingerprint") != page["fingerprint"]:
            raise ValueError("Observe and choose before acting")
        # Consume once before mutation — a retry cannot double-click.
        state["decision"] = None
        selected = decision["choice"]
        if selected in _TERMINAL:
            if not state["browser"].fresh(page, {"kind": "done"}):
                state["status"] = "ready"
                raise StalePage("Page changed since the decision. Choose again.")
            state["status"] = "done" if selected == "DONE" else "blocked"
            state["plan_index"] = int(selected == "DONE")
            state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
            return self.snapshot()
        action = next(a for a in page["actions"] if a["id"] == selected)
        if len(state["history"]) >= MAX_STEPS:
            state["status"] = "blocked"
            raise ValueError(f"Stopped at the {MAX_STEPS}-action demo budget")
        text, helper = None, None
        if action["kind"] == "fill":
            if not state["browser"].fresh(page):
                raise StalePage("Page changed before text generation. Choose again.")
            text, helper = self._fill_text(action, page)
        state["browser"].act(action, page, text=text)
        self.pending_text = None
        state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
        state["history"].append(
            {
                "step": len(state["history"]) + 1,
                "action": action["label"],
                "kind": action["kind"],
                "choice": selected,
                "probability": decision["probabilities"][selected],
                "confidence": decision["confidence"],
                "latency_ms": decision["latency_ms"],
                "text": text,
                "text_helper": helper["model"] if helper else None,
                "text_latency_ms": helper["latency_ms"] if helper else 0,
                "operation": decision["operation"],
                "target": decision["target"],
                "page_changed": None,
                "url": page["url"],
                "usage": decision["usage"],
                "executed_ms": round((time.perf_counter() - state["started_at"]) * 1000),
                "elapsed_ms": state["elapsed_ms"],
            }
        )
        state["page"] = state["browser"].observe(screenshot=self.screenshots)
        state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
        state["history"][-1].update(
            page_changed=state["page"]["fingerprint"] != page["fingerprint"],
            url=state["page"]["url"],
            elapsed_ms=state["elapsed_ms"],
        )
        if state["record"]:
            (self.record_dir / f"{state['elapsed_ms']:06d}.jpg").write_bytes(
                base64.b64decode(state["page"]["screenshot"])
            )
        repeated = state["history"][-3:]
        state["status"] = (
            "blocked"
            if len(repeated) == 3 and all(h["page_changed"] is False and h["kind"] != "wait" for h in repeated)
            else "ready"
        )
        return self.snapshot()

    def close(self) -> None:
        """Close the browser. Never let cleanup raise out of a finished run."""
        self.browser.close()

    # ----------------------------------------------------------- time budget

    def _start_time_budget(self) -> None:
        """Start the clock at the first decision, so opening the tab spends none of it."""
        if getattr(self, "time_budget_s", None) and getattr(self, "_budget_deadline", None) is None:
            self._budget_deadline = time.perf_counter() + self.time_budget_s

    def _time_budget_spent(self) -> bool:
        """True once the inner budget is used up. No budget set means never."""
        deadline = getattr(self, "_budget_deadline", None)
        return deadline is not None and time.perf_counter() >= deadline

    def _stop_time_budget(self):
        """Stop on the inner deadline; discard the pending decision (log once)."""
        state = self.state
        state["decision"] = None
        state["status"] = "blocked"
        state["stop_reason"] = "time_budget"
        if state.get("started_at") is not None:
            state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
        if not self._budget_stopped:
            self._budget_stopped = True
            self._write_event(
                {
                    "event": "blocked",
                    "goal": state.get("goal"),
                    "reason": "time_budget",
                    "why": TIME_BUDGET_WHY,
                }
            )
        self._paint_hud()
        return self.snapshot()

    # --------------------------------------------------------------- command

    def command(self, name, body=None):
        if name == "predict":
            if self._time_budget_spent():
                return self._stop_time_budget()
            self._start_time_budget()
            snap = self._core_command(name, body)
            self._paint_hud()
            return snap
        if name == "act":
            if self._time_budget_spent() and _performs_input(self.state.get("decision")):
                return self._stop_time_budget()
            rejected = self._finish_gate()
            if rejected is not None:
                self._paint_hud()
                return rejected
            before_y = ((self.state.get("page") or {}).get("scroll") or {}).get("y")
            page = self.state.get("page") or {}
            decision = self.state.get("decision") or {}
            chosen = next((a for a in page.get("actions") or [] if a.get("id") == decision.get("choice")), None)
            if chosen is not None and self._would_undo(chosen, page):
                self.state["decision"] = None
                self._paint_hud()
                return self.snapshot()
            steps_before = len(self.state.get("history") or [])
            try:
                snap = self._core_command("act", body)
            except StalePage as exc:
                decision = (self.state.get("decisions") or [None])[-1] or {}
                write_event(
                    {
                        "event": "stale",
                        "goal": self.state.get("goal"),
                        "kind": decision.get("operation"),
                        "label": self._decision_label(decision, self.state.get("page")) or None,
                        "target": decision.get("target"),
                        "why": str(exc),
                    }
                )
                recovered = self._retry_fill(decision) or self._retry_click(decision)
                if recovered is not None:
                    self._unexecuted_key = None
                    self._unexecuted_count = 0
                    self._paint_hud()
                    return recovered
                if self._note_unexecuted(exc):
                    self._paint_hud()
                    return self.snapshot()
                raise
            if chosen is not None and len(self.state.get("history") or []) > steps_before:
                self._remember_click(chosen, page, (self.state.get("page") or {}).get("url"))
            self._unexecuted_key = None
            self._unexecuted_count = 0
            self._note_model_blocked()
            snap = self._maybe_unblock_scroll(snap, before_y)
            self._paint_hud()
            return snap
        snap = self._core_command(name, body)
        if name in {"predict", "tick"}:
            self._paint_hud()
        return snap

    def _decision_label(self, decision: dict, page: dict | None = None) -> str:
        """Readable label for the chosen target, or "" (never a bare target key)."""
        operation = (decision.get("operation") or "").lower()
        questions = ((decision.get("request") or {}).get("questions") or {})
        criteria = (questions.get(operation + "_target") or {}).get("criteria") or {}
        raw = str(criteria.get(decision.get("target")) or "")
        if raw:
            if raw.startswith("[") and "]" in raw:
                raw = raw.split("]", 1)[1]
            return raw.split(";")[0].strip()
        return act_retry._observed_label(page, decision.get("target"))

    def _retry_fill(self, decision: dict):
        """The feed changed during the decision. Type into the same label on a fresh read."""
        if (decision or {}).get("operation") != "TYPE_TEXT":
            return None
        # Criteria only, no observed-page fallback: this path spends a text-helper
        # call on the label it recovers, so widening what counts as recoverable
        # here would buy new paid calls, not new clicks.
        label = self._decision_label(decision)
        if not label:
            return None
        return act_retry.retry_fill(self, decision, label, field_text=field_text, field_context=field_context)

    def _retry_click(self, decision: dict):
        """The page changed during the decision. Click the same label on a fresh read."""
        if (decision or {}).get("operation") != "CLICK":
            return None
        label = self._decision_label(decision, self.state.get("page"))
        if not label:
            return None
        return act_retry.retry_click(self, decision, label)

    # ---------------------------------------------------------------- gates

    def _hud_payload(self):
        return hud_payload(self.state)

    def _paint_hud(self):
        browser = (self.state or {}).get("browser")
        if browser is None or not getattr(self, "debug", False):
            return
        browser.paint_hud(self._hud_payload())
