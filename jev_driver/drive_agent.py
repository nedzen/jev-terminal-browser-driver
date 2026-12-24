"""The drive loop. One `tick`: look at the page, ask the model for one action, do it.

`readiness.verdict` decides whether a DONE or BLOCKED may end the run; this module only
carries out what it says.
"""

import time

from .browser import Browser, StalePage
from .clicks import click_record, find_again, undoes
from .model import choose, field_context, field_text
from .model_wire import LeaveBlank
from .readiness import (
    Evidence,
    degenerate,
    end_state_reached,
    goal_evidenced,
    model_action_count,
    page_is_shell,
    verdict,
)
from .runlog import write_event

TERMINAL = {"DONE", "BLOCKED"}
LOOK_BUDGET = 3  # times a BLOCKED is answered by looking further
SHORT_PAGE = 160  # characters: less is a page that is still loading


class DriveAgent:
    def __init__(self, tab, goal: str, *, debug: bool = False, time_budget_s: int | None = None):
        self.goal = goal.strip()
        if not self.goal:
            raise ValueError("Supply a goal")
        self.time_budget_s = time_budget_s
        self.started: float | None = None  # at the first tick: opening the browser costs no budget
        self.status, self.reason = "ready", None  # ready | done | blocked, and why it stopped
        self.decision: dict = {}
        self.history: list[dict] = []
        self.clicked: list[dict] = []
        self.leave_blank: set = set()  # fields the goal wants empty
        self.weak_dones = self.coin_flips = self.looks = 0
        self.missed = None  # the action that could not be sent last time
        self.browser = Browser(tab)
        self.browser.debug = debug
        try:
            self.page = self.browser.observe()
        except Exception:
            self.browser.close()
            raise
        self.start_url = self.page["url"]

    @property
    def elapsed_ms(self) -> int:
        return 0 if self.started is None else round((time.perf_counter() - self.started) * 1000)

    def close(self) -> None:
        self.browser.close()

    def tick(self) -> None:
        self.decision = {}
        if self.started is None:
            self.started = time.perf_counter()
        try:
            self._tick()
        except StalePage:
            self.page = self.browser.observe()
        if self.status != "ready":
            self.browser.show(f"{self.status}: {self.goal}")

    def _tick(self) -> None:
        if self._late():
            return self._stop("time_budget")
        self.page = self.browser.observe()
        offered = [a for a in self.page["actions"] if a.get("node") is None or a["node"] not in self.leave_blank]
        self.decision = choose({**self.page, "actions": offered}, self.goal, self.history)
        choice = self.decision["choice"]
        if self._late() and choice not in TERMINAL:
            return self._stop("time_budget")  # nothing touches the page after the deadline
        if self._may_go_on(choice):
            self._act(next(a for a in self.page["actions"] if a["id"] == choice))

    def _late(self) -> bool:
        return bool(self.time_budget_s) and self.elapsed_ms >= self.time_budget_s * 1000

    def _stop(self, reason: str | None, status: str = "blocked") -> None:
        self.status, self.reason = status, reason

    # ------------------------------------------------------------- may the run end?

    def _may_go_on(self, choice: str) -> bool:
        """True when the decision is an action to carry out. Otherwise it was dealt with here."""
        probabilities = self.decision["operation_probabilities"]
        self.coin_flips = self.coin_flips + 1 if degenerate(probabilities) else 0
        page, shell = self.page, page_is_shell(self.page["text"])
        moved_on = self.start_url.split("#")[0] != page["url"].split("#")[0]
        judgment = verdict(Evidence(
            choice=choice,
            top_op=max(probabilities, key=probabilities.get),
            done_p=probabilities["DONE"],
            shell=shell,
            time_budget_spent=self._late(),
            weak_done=self.weak_dones,
            degenerate_streak=self.coin_flips,
            looks_left=LOOK_BUDGET - self.looks,
            has_scroll_down=any(a["id"] == "scroll_down" for a in page["actions"]),
            short_page=len(page["text"].strip()) < SHORT_PAGE,
            model_history=model_action_count(self.history),
            end_state=end_state_reached(page, goal=self.goal, history=self.history, moved_on=moved_on),
            goal_evidenced=goal_evidenced(page, goal=self.goal, history=self.history),
        ))
        if judgment.kind == "stop":
            self._stop(judgment.stop_reason)
        elif judgment.kind == "rescue_done":
            self._stop("end_state_reached", "done")
        elif choice not in TERMINAL:
            return True
        elif judgment.kind in {"allow", "noop"}:
            if not self.browser.fresh(page, {"kind": "done"}):
                raise StalePage("Page changed since the decision.")
            self._stop(*((None, "done") if choice == "DONE" else ("model_blocked", "blocked")))
        elif judgment.kind == "reject_done":
            write_event({"event": "reject_done", "goal": self.goal, "url": page["url"]})
            if shell:
                if not self._wait_for(lambda text: not page_is_shell(text), rounds=6):
                    self._stop("shell")
            else:
                self.weak_dones += 1
                self._look_down()
        else:
            self.looks += 1
            if judgment.kind == "look_wait":
                self._wait_for(lambda text: not page_is_shell(text) and len(text.strip()) >= SHORT_PAGE, rounds=8)
            else:
                self._look_down()
        return False

    def _wait_for(self, ready, *, rounds: int) -> bool:
        for _ in range(rounds):
            self.browser.sleep(self.browser.HYDRATE_SLEEP_S)
            self.page = self.browser.observe()
            if ready(self.page["text"]):
                return True
        return False

    def _look_down(self) -> None:
        """Scroll once on the driver's own account. `auto`: the model did not choose it."""
        scroll = next((a for a in self.page["actions"] if a["id"] == "scroll_down"), None)
        if scroll is None:
            self._wait_for(lambda _text: True, rounds=1)
            return
        self.browser.act(scroll, self.page)
        self._record(scroll, "SCROLL_DOWN", auto=True)

    # ------------------------------------------------------------------ do one action

    def _act(self, action: dict) -> None:
        operation, text = self.decision["operation"], None
        undone = undoes(self.clicked, action, self.page, self.goal) if action["kind"] == "click" else None
        if undone:
            return self._stop(undone, "done" if undone == "already_followed" else "blocked")
        if action["kind"] == "fill":
            try:
                text = field_text(field_context(self.goal, action, self.page, self.history))
            except LeaveBlank:
                self.leave_blank.add(action["node"])
                return
        self.browser.show(f"{operation.replace('_', ' ').lower()} {action['label']}")
        sent = self._send(action, text)
        if sent:
            self.missed = None
            self._record(sent, operation, text=text)

    def _send(self, action: dict, text: str | None) -> dict | None:
        """Send the input. A target that moved is looked up again on a fresh read, twice."""
        for attempt in range(3):
            try:
                self.browser.act(action, self.page, text=text, reprobe=attempt == 0)
                return action
            except StalePage as exc:
                stale = exc
            url, self.page = self.page["url"], self.browser.observe()
            again = find_again(self.page, action) if self.page["url"] == url else None
            if again is None:
                break
            action = again
        # Never sent. The model may choose again once; a second miss on the same control stops the run.
        target = (action["kind"], action["label"])
        if target == self.missed:
            return self._stop(
                "covered_target" if stale.covered else "click_not_sent" if action["kind"] == "click" else "stale_page"
            )
        self.missed = target
        raise stale

    def _record(self, action: dict, operation: str, *, text: str | None = None, auto: bool = False) -> None:
        before, self.page = self.page, self.browser.observe()
        self.history.append({
            "action": action["label"], "kind": action["kind"], "operation": operation, "text": text, "auto": auto,
            "page_changed": self.page["fingerprint"] != before["fingerprint"],
        })
        if action["kind"] == "click":
            self.clicked.append(click_record(action, before, self.page["url"]))
        last = self.history[-3:]
        if len(last) == 3 and all(not h["page_changed"] and h["kind"] != "wait" for h in last):
            self._stop(None)
