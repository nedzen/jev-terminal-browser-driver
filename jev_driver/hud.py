"""Debug overlay payload: presentation only, never a decision input.

`hud_payload` turns one agent state into the JSON the in-page panel draws. Keeping
it out of `DriveAgent` keeps the decision loop free of label formatting, probability
rounding and token totals, none of which the loop reads back.
"""

import json
from datetime import datetime, timezone
from pathlib import Path

from plugin.core.trace import label_of

from .lease import hud_open, save_hud_open
from .model import action_space
from .readiness import degenerate, why_text

HUD_JS = Path(__file__).with_name("hud.js").read_text()


def _ranked(probs, limit=6):
    items = sorted((probs or {}).items(), key=lambda kv: -float(kv[1] or 0))
    return [[str(key), round(float(val), 3)] for key, val in items[:limit]]


def hud_payload(state) -> dict:
    """Overlay payload for one tick. Pure — no browser I/O."""
    state = state or {}
    decision = state.get("decision") or ((state.get("decisions") or [None])[-1]) or {}
    page = state.get("page") or {}
    _elements, targets, _controls = action_space(page.get("actions") or [])
    label_by_index = {}
    node_by_index = {}
    for group in targets.values():
        for index, action in group.items():
            label_by_index.setdefault(index, (action.get("label") or "").split(" → ")[0][:60])
            if action.get("node") is not None:
                node_by_index.setdefault(index, action["node"])
    questions = ((decision.get("request") or {}).get("questions") or {})
    op_key = (decision.get("operation") or "").lower() + "_target"
    criteria = (questions.get(op_key) or {}).get("criteria") or {}

    def index_label(index):
        return label_of(criteria.get(index), label_by_index.get(index) or index, 60)

    target_key = decision.get("target")
    target_probs = decision.get("target_probabilities") or {}
    same_page = not decision.get("fingerprint") or decision.get("fingerprint") == page.get("fingerprint")
    marks = []
    if same_page:
        for index, prob in sorted(target_probs.items(), key=lambda kv: -float(kv[1] or 0))[:8]:
            node = node_by_index.get(index)
            if node is None:
                continue
            marks.append(
                {
                    "node": node,
                    "label": index_label(index),
                    "p": round(float(prob), 3),
                    "chosen": index == target_key,
                }
            )
    steps = []
    for item in (state.get("history") or [])[-12:]:
        text = item.get("text") or ""
        steps.append(
            {
                "n": item.get("step"),
                "op": item.get("operation") or item.get("kind"),
                "label": (item.get("action") or "").split(" → ")[0][:60],
                "p": round(float(item.get("probability") or 0), 3),
                "changed": item.get("page_changed"),
                "text": text[:40] or None,
            }
        )
    op_probs = decision.get("operation_probabilities") or {}
    operation = decision.get("operation") or decision.get("choice") or ""
    target_label = index_label(target_key) if target_key else ""
    if operation in {"DONE", "BLOCKED", "WAIT", "SCROLL_UP", "SCROLL_DOWN"}:
        target_label = ""
    last = ((state.get("history") or [None])[-1]) or {}
    status = state.get("status") or ""
    why = why_text(status, decision, state.get("history") or [], state.get("stop_reason"))
    history = state.get("history") or []
    usage = {"input_tokens": 0, "output_tokens": 0, "cost": 0.0}
    for item in history:
        row = item.get("usage") or {}
        usage["input_tokens"] += int(row.get("input_tokens") or 0)
        usage["output_tokens"] += int(row.get("output_tokens") or 0)
        usage["cost"] += float(row.get("cost") or 0)
    if status == "predicted":
        row = decision.get("usage") or {}
        usage["input_tokens"] += int(row.get("input_tokens") or 0)
        usage["output_tokens"] += int(row.get("output_tokens") or 0)
        usage["cost"] += float(row.get("cost") or 0)
    return {
        "goal": state.get("goal") or "",
        "status": status,
        "reason": state.get("stop_reason") or "",
        "operation": operation,
        "confidence": decision.get("confidence"),
        "target_label": target_label,
        "last_action": last.get("action") or "",
        "why": why,
        "degenerate": degenerate(decision),
        "ops": _ranked(op_probs),
        "targets": [
            [index_label(key), round(float(val), 3)]
            for key, val in sorted(target_probs.items(), key=lambda kv: -float(kv[1] or 0))[:6]
        ],
        "steps": steps,
        "marks": marks,
        "url": (page.get("url") or "")[:180],
        "step": len(history),
        "usage": usage,
    }


class HudPaint:
    """Install, paint, and restore the in-page panel (mixed into Browser)."""

    def _install_hud(self):
        """Repaint the saved panel on every new document in this tab while attached."""
        if getattr(self, "_hud_installed", False) or not self.session:
            return
        source = (
            HUD_JS
            + "\nif (document.readyState === 'loading') {"
            " document.addEventListener('DOMContentLoaded', () => window.__jevHudRestore()); }"
            " else { window.__jevHudRestore(); }"
        )
        try:
            self.call("Page.addScriptToEvaluateOnNewDocument", source=source)
            self._hud_installed = True
        except RuntimeError:
            return

    def _keep_hud_toggle(self):
        """The user may have toggled the panel since the last paint. Save it before the document goes away."""
        opened = self._value_quietly("window.__jevHudOpen")
        if isinstance(opened, bool) and opened != hud_open():
            save_hud_open(opened)

    def _hud_eval(self, expression):
        opened = self._value_quietly(HUD_JS + "\n" + expression)
        if isinstance(opened, bool) and opened != hud_open():
            save_hud_open(opened)

    def paint_hud(self, payload):
        """Draw the panel. The stamp lives here, not in each caller's payload.

        The panel outlives the paint: every later read re-installs it from
        sessionStorage, so it has to carry its own time to be able to say how old
        it is. One stamping site means a read, a drive and any future painter all
        age correctly instead of each remembering to.
        """
        if not getattr(self, "debug", False) or not self.session:
            return
        self._install_hud()
        stamped = {
            **payload,
            "open": hud_open(),
            "painted_at": datetime.now(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z"),
        }
        self._hud_eval("window.__jevHudPaint(" + json.dumps(stamped) + ");")

    def restore_hud(self):
        """Show the last saved panel without a new decision.

        The `true` is the restored flag: the panel labels itself as a snapshot of
        an older decision rather than passing for the page's current state.
        """
        if not getattr(self, "debug", False) or not self.session:
            return
        self._install_hud()
        self._hud_eval("window.__jevHudRestore(true);")

