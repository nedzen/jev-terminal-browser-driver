"""Debug overlay payload: presentation only, never a decision input.

`hud_payload` turns one agent state into the JSON the in-page panel draws. Keeping
it out of `DriveAgent` keeps the decision loop free of label formatting, probability
rounding and token totals, none of which the loop reads back.
"""

from plugin.core.trace import label_of

from .model import action_space
from .readiness import degenerate, why_text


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
