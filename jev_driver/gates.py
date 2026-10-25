"""When a run ends: the finish/stop gate and the side effects a verdict names.

Extracted unchanged from `DriveAgent` so the tick module holds only observe/decide/
act. Policy still lives in `readiness.verdict()`; these methods perform what a
verdict asks and are the only place a status becomes done or blocked.
"""

import time

from .browser import StalePage
from .readiness import (
    REASON_WHY,
    Evidence,
    degenerate,
    done_probability,
    end_state_reached,
    goal_evidenced,
    model_action_count,
    page_is_shell,
    verdict,
)

_TERMINAL = {"DONE", "BLOCKED"}


def _top_operation(decision) -> str | None:
    probs = (decision or {}).get("operation_probabilities") or {}
    if not probs:
        return None
    return max(probs.items(), key=lambda kv: float(kv[1] or 0))[0]


class FinishGates:
    """The gate, its evidence, its look-further handlers, and the HUD repaint."""

    def _note_model_blocked(self):
        state = self.state
        decision = (state.get("decisions") or [None])[-1] or {}
        # Logged before the guards on every BLOCKED tick, so a later rescue still
        # leaves an audit trail of the model's choice.
        if decision.get("choice") == "BLOCKED" or decision.get("operation") == "BLOCKED":
            self._log_model_blocked(decision)
        if state.get("status") != "blocked" or state.get("stop_reason"):
            return
        if decision.get("choice") == "BLOCKED" or decision.get("operation") == "BLOCKED":
            state["stop_reason"] = "model_blocked"

    def _log_model_blocked(self, decision: dict) -> None:
        """Log DONE confidence, targets, URL, and moved_on for a BLOCKED decision."""
        state = self.state
        page = state.get("page") or {}
        self._write_event(
            {
                "event": "model_blocked",
                "goal": state.get("goal"),
                "reason": "model_blocked",
                "done_p": round(done_probability(decision), 4),
                "ranked_targets_count": len(decision.get("target_probabilities") or {}),
                "final_url": page.get("url"),
                "moved_on": self._moved_on(page),
                "page_text": (page.get("text") or "")[:150],
            }
        )

    def _evidence(self) -> Evidence:
        """Snapshot the facts verdict() needs for this act-tick."""
        state = self.state
        decision = state.get("decision") or {}
        page = state.get("page") or {}
        text = page.get("text") or ""
        browser = state.get("browser")
        scroll = next((item for item in (page.get("actions") or []) if item.get("id") == "scroll_down"), None)
        history = state.get("history") or []
        goal = state.get("goal")
        moved = self._moved_on(page)
        return Evidence(
            choice=decision.get("choice"),
            top_op=_top_operation(decision),
            done_p=done_probability(decision),
            shell=page_is_shell(text),
            moved_on=moved,
            time_budget_spent=self._time_budget_spent(),
            weak_done=getattr(self, "_weak_done", 0),
            degenerate_streak=getattr(self, "_degenerate_streak", 0),
            looked=getattr(self, "_looked", 0),
            look_budget=self.LOOK_SCROLLS,
            has_browser=browser is not None,
            has_scroll_down=scroll is not None and browser is not None,
            short_page=len(text.strip()) < 160,
            model_history=model_action_count(history),
            end_state=end_state_reached(page, goal=goal, history=history, moved_on=moved),
            goal_evidenced=goal_evidenced(page, goal=goal, history=history),
        )

    def _finish_gate(self):
        """The tick's one finish/stop decision: one Evidence, one verdict, one dispatch.

        Policy lives in `readiness.verdict()`; this method only performs the side
        effects a verdict names. The degenerate streak advances first because it is
        itself a verdict input.
        """
        decision = self.state.get("decision") or {}
        self._degenerate_streak = getattr(self, "_degenerate_streak", 0) + 1 if degenerate(decision) else 0
        ev = self._evidence()
        judgment = verdict(ev)
        if judgment.kind == "stop" and judgment.stop_reason == "low_confidence":
            return self._stop_low_confidence()
        if ev.choice == "DONE":
            return self._done_gate(ev, judgment)
        if ev.choice == "BLOCKED":
            return self._blocked_gate(ev, judgment)
        return None

    def _stop_low_confidence(self):
        """Stop on the second consecutive degenerate tick. Decision discarded, never executed."""
        state = self.state
        state["decision"] = None
        state["status"] = "blocked"
        state["stop_reason"] = "low_confidence"
        self._write_event(
            {
                "event": "blocked",
                "goal": state.get("goal"),
                "reason": "low_confidence",
                "why": REASON_WHY["low_confidence"],
            }
        )
        return self.snapshot()

    def _hydrate(self, *, rounds: int, ready) -> bool:
        """Sleep and re-observe until ``ready(text)`` or rounds run out."""
        state = self.state
        browser = state.get("browser")
        if browser is None:
            return False
        for _ in range(rounds):
            browser.sleep(getattr(browser, "HYDRATE_SLEEP_S", 0) or 0)
            state["page"] = browser._observe_once(screenshot=False)
            if ready((state["page"] or {}).get("text") or ""):
                return True
        return False

    def _auto_scroll(self, page: dict, *, usage=None) -> bool:
        """One driver corrective scroll_down (``history.auto`` — not a model action)."""
        state = self.state
        browser = state.get("browser")
        scroll = next((item for item in (page.get("actions") or []) if item.get("id") == "scroll_down"), None)
        if scroll is None or browser is None:
            return False
        try:
            browser.act(scroll, page)
        except StalePage:
            pass
        state["page"] = browser.observe(screenshot=getattr(self, "screenshots", False))
        history = state.setdefault("history", [])
        history.append(
            {
                "step": len(history) + 1,
                "action": "Scroll down",
                "kind": "scroll",
                "operation": "SCROLL_DOWN",
                "page_changed": (state["page"] or {}).get("fingerprint") != page.get("fingerprint"),
                "usage": usage or {},
                "auto": True,
            }
        )
        return True

    def _done_gate(self, ev, judgment):
        """Perform what a DONE verdict asks: finish, reject, or stop after two."""
        state = self.state
        page = state.get("page") or {}
        if judgment.kind == "allow":
            return None
        state["decision"] = None
        self._write_event(
            {
                "event": "reject_done",
                "goal": state.get("goal"),
                "why": f"DONE p={ev.done_p:.2f} was not accepted",
                "url": page.get("url"),
            }
        )
        if ev.shell:
            if self._hydrate(rounds=6, ready=lambda text: not page_is_shell(text)):
                state["status"] = "ready"
                return self.snapshot()
            state["status"] = "blocked"
            state["stop_reason"] = "shell"
            return self.snapshot()
        self._weak_done = getattr(self, "_weak_done", 0) + 1
        if judgment.kind == "stop":
            state["status"] = judgment.status or "blocked"
            state["stop_reason"] = judgment.stop_reason or "weak_done"
            return self.snapshot()
        if not self._auto_scroll(page):
            browser = state.get("browser")
            if browser is not None:
                browser.sleep(getattr(browser, "HYDRATE_SLEEP_S", 0) or 0)
                state["page"] = browser._observe_once(screenshot=False)
        state["status"] = "ready"
        return self.snapshot()

    def _moved_on(self, page: dict) -> bool:
        """True when this run left the start URL (goal action likely happened)."""
        start = getattr(self, "_start_url", None)
        url = (page or {}).get("url")
        return bool(start and url) and start.split("#")[0] != url.split("#")[0]

    def _apply_rescue(self, page: dict):
        """Apply a verdict ``rescue_done`` — no re-check, no Evidence rebuild."""
        state = self.state
        state["decision"] = None
        state["status"] = "done"
        state["stop_reason"] = "end_state_reached"
        if state.get("elapsed_ms") is None and state.get("started_at") is not None:
            state["elapsed_ms"] = round((time.perf_counter() - state["started_at"]) * 1000)
        self._write_event(
            {
                "event": "done",
                "goal": state.get("goal"),
                "status": "done",
                "reason": "end_state_reached",
                "kind": "BLOCKED",
                "url": (page or {}).get("url"),
                "why": REASON_WHY["end_state_reached"],
            }
        )
        return self.snapshot()

    def _blocked_gate(self, ev, judgment):
        """BLOCKED: rescue to done, wait for the page, or scroll to look."""
        state = self.state
        decision = state.get("decision") or {}
        if judgment.kind == "rescue_done":
            return self._apply_rescue(state.get("page") or {})
        if judgment.kind == "look_wait":
            self._looked = getattr(self, "_looked", 0) + 1
            state["decision"] = None
            self._hydrate(
                rounds=8,
                ready=lambda text: not page_is_shell(text) and len(text.strip()) >= 160,
            )
            state["status"] = "ready"
            self._write_event(
                {
                    "event": "look_further",
                    "goal": state.get("goal"),
                    "why": "Model chose BLOCKED on a page still loading; waited.",
                }
            )
            return self.snapshot()
        if judgment.kind == "look_scroll":
            page = state.get("page") or {}
            self._looked = getattr(self, "_looked", 0) + 1
            state["decision"] = None
            self._auto_scroll(page, usage=decision.get("usage") or {})
            state["status"] = "ready"
            self._write_event(
                {
                    "event": "look_further",
                    "goal": state.get("goal"),
                    "why": (
                        f"Model chose BLOCKED; scrolled to look for the target "
                        f"({self._looked}/{self.LOOK_SCROLLS})."
                    ),
                }
            )
            return self.snapshot()
        return None

    def _maybe_unblock_scroll(self, snap, before_y):
        state = self.state
        if state.get("status") != "blocked":
            return snap
        history = state.get("history") or []
        last_three = history[-3:]
        if len(last_three) < 3 or any(h.get("kind") != "scroll" for h in last_three):
            return snap
        new_y = ((state.get("page") or {}).get("scroll") or {}).get("y")
        if before_y is None or new_y is None or new_y == before_y:
            return snap
        state["status"] = "ready"
        return self.snapshot()

    # ------------------------------------------------------------------ hud

