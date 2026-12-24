"""Jev on TypeSafe makes choices; a separate chat model writes field values."""

import json
import os
import re
import time
from pathlib import Path

from . import runlog
from .model_wire import (
    LeaveBlank,
    MissingValue,
    decisions_url,
    explicit_endpoint,
    post_json,
    validate_choice,
    validate_model_name,
)
from .questions import NEXT_ACTION, TARGET, TEXT_VALUE

DEFAULT_MODEL = "jev-1.13.0"
# An alias, not a version: a pinned model was retired and took all typing down with it.
DEFAULT_TEXT_MODEL = "~anthropic/claude-haiku-latest"
LABEL_MAX = 80
VALUE_MAX = 40
_DECISION_KEYS = ("DECISION_GATE_API_KEY", "TYPESAFE_API_KEY", "OPENROUTER_API_KEY")
_TEXT_KEYS = ("TEXT_MODEL_API_KEY", "OPENROUTER_API_KEY")


def _env_files():
    homes = [Path.home() / ".hermes" / ".env"]
    hermes_home = os.environ.get("HERMES_HOME", "").strip()
    if hermes_home:
        homes.append(Path(hermes_home).expanduser() / ".env")
    return homes


def _key_from_env_files(names: tuple[str, ...]) -> str | None:
    for name in names:
        prefix = name + "="
        for path in _env_files():
            if not path.is_file():
                continue
            for line in path.read_text().splitlines():
                if not line.startswith(prefix):
                    continue
                val = line.split("=", 1)[1].strip().strip('"').strip("'")
                if val:
                    return val
    return None


def _key_from_environ(names: tuple[str, ...]) -> str | None:
    for name in names:
        val = os.environ.get(name, "").strip()
        if val:
            return val
    return None


def load_decision_key() -> str | None:
    url = decisions_url()
    names = _DECISION_KEYS
    if "openrouter.ai" in url:
        names = ("DECISION_GATE_API_KEY", "OPENROUTER_API_KEY", "TYPESAFE_API_KEY")
    return _key_from_environ(names) or _key_from_env_files(names)


def load_text_key() -> str | None:
    return _key_from_environ(_TEXT_KEYS) or _key_from_env_files(_TEXT_KEYS)


DENY_NAMES: tuple = ()  # compiled patterns of element names this run never offers


def set_deny_names(patterns=()) -> None:
    """Install this run's denylist. A bad pattern raises before any decision."""
    global DENY_NAMES
    compiled = []
    for pattern in patterns or ():
        try:
            compiled.append(re.compile(pattern))
        except re.error:
            raise ValueError(f"deny_names pattern {pattern[:60]!r} is not a valid regular expression.") from None
    DENY_NAMES = tuple(compiled)


def action_space(actions):
    """Indexed actions after denylist drop — denied names are never offered."""
    actions = [action for action in actions if not any(rule.search(action["label"]) for rule in DENY_NAMES)]
    elements, indices, targets, controls = [], {}, {}, {}
    operations = {"click": "CLICK", "fill": "TYPE_TEXT", "select": "SELECT"}
    for action in actions:
        kind = action["kind"]
        if kind not in operations:
            controls[action["id"].upper()] = action
            continue
        node = action["node"]
        if node not in indices:
            index = str(len(elements) + 1)
            indices[node] = index
            element = {k: action[k] for k in ("role", "value", "checked", "selected", "expanded") if k in action}
            element.update(index=index, label=action["label"].split(" → ")[0], operations=[])
            if kind == "select":
                element["value"] = action.get("current_value", "")
                element["options"] = []
            elements.append(element)
        index = indices[node]
        operation = operations[kind]
        group = targets.setdefault(operation, {})
        element = elements[int(index) - 1]
        if operation not in element["operations"]:
            element["operations"].append(operation)
        target = index
        if kind == "select":
            target = f"{index}:{len(element['options']) + 1}"
            element["options"].append({"index": target, "label": action["label"], "value": action["value"]})
        group[target] = action
    return elements, targets, controls


def short_criterion(index, action):
    label = (action.get("label") or "")[:LABEL_MAX]
    bits = [f"[{index}] {label}"]
    if action.get("role"):
        bits.append(str(action["role"]))
    current = action.get("current_value", action.get("value", ""))
    if current:
        bits.append(f"value={str(current)[:VALUE_MAX]}")
    for key in ("checked", "selected", "expanded"):
        if key in action:
            bits.append(f"{key}={action[key]}")
    return "; ".join(bits)


OPERATIONS = {
    "CLICK": "Click an element, button, menu option, autocomplete suggestion, or calendar day.",
    "TYPE_TEXT": "Enter or replace text in an editable field. A small LLM will supply the value from the goal.",
    "SELECT": "Select an observed dropdown value.",
}


def choose(page: dict, goal: str, history: list[dict]) -> dict:
    """One decision: which operation, and on which control.

    Every question goes out in one request. An operation with a single possible target is
    not asked about: the answer is known.
    """
    elements, targets, controls = action_space(page["actions"])
    operations = {key: OPERATIONS[key] for key in targets} | {key: a["label"] for key, a in controls.items()}
    operations |= {"DONE": "Every requirement is visibly satisfied.", "BLOCKED": "No supported operation can progress."}
    questions = {
        "operation": {
            "type": "choice", "criteria": operations, "instructions": {"goal": goal, "rules": NEXT_ACTION},
        }
    }
    for operation, candidates in targets.items():
        if len(candidates) > 1:
            questions[operation.lower() + "_target"] = {
                "type": "choice",
                "criteria": {index: short_criterion(index, action) for index, action in candidates.items()},
                "instructions": {"goal": goal, "operation": operation, "rules": [NEXT_ACTION, TARGET]},
            }
    key = load_decision_key()
    if not key and not explicit_endpoint("DECISION_GATE_URL"):
        raise RuntimeError("Set TYPESAFE_API_KEY; no action executed.")
    # Page text, labels and goal are third-party content: a credential in any of them stays here.
    body = runlog.redact_for_wire({
        "model": os.environ.get("DECISION_GATE_MODEL") or os.environ.get("TYPESAFE_DEFAULT_MODEL") or DEFAULT_MODEL,
        "state": {
            "page": {k: page[k] for k in ("url", "title", "text")},
            "elements": elements,
            "recent_actions": [{k: h[k] for k in ("action", "kind", "text", "page_changed")} for h in history[-10:]],
        },
        "questions": questions,
    })
    started = time.perf_counter()
    result = post_json(decisions_url(), key, body)
    latency_ms = round((time.perf_counter() - started) * 1000)
    validate_model_name(result)
    answer = validate_choice(result["answers"].get("operation", {}), operations)
    operation, picks = answer["choice"], {}
    if operation in targets:
        candidates = targets[operation]
        picks = {next(iter(candidates)): 1.0}
        if len(candidates) > 1:
            head = result["answers"].get(operation.lower() + "_target", {})
            picks = validate_choice(head, candidates)["probabilities"]
        action = candidates[max(picks, key=picks.get)]
        picks = {candidates[index]["label"]: p for index, p in picks.items()}
    else:
        action = controls.get(operation)
    return {
        "choice": action["id"] if action else operation,  # an action's id, DONE or BLOCKED
        "operation": operation,
        "confidence": answer["confidence"],
        "operation_probabilities": answer["probabilities"],
        "target_probabilities": picks,
        "model": result["model"],
        "usage": result.get("usage", {}),
        "latency_ms": latency_ms,
    }


def field_context(goal, action, page, history):
    return {
        "goal": goal,
        "field": {k: action.get(k) for k in ("label", "role", "value")},
        "page": {"title": page["title"], "text": page["text"][:6000]},
        "recent_actions": [{k: h[k] for k in ("action", "text")} for h in history[-6:]],
    }


def field_text(context) -> str:
    """The value to type. Raises MissingValue or LeaveBlank when there is none."""
    key = load_text_key()
    endpoint = explicit_endpoint("TEXT_MODEL_BASE_URL")
    base = (endpoint or "https://openrouter.ai/api/v1").rstrip("/")
    if not key and not endpoint:
        raise ValueError(
            "Typing needs OPENROUTER_API_KEY or TEXT_MODEL_API_KEY. "
            "No text was typed."
        )
    model = os.environ.get("TEXT_MODEL", DEFAULT_TEXT_MODEL)
    reasoning = {"thinking": {"type": "disabled"}} if "api.deepseek.com/" in base else {"reasoning": {"effort": "low"}}
    if os.environ.get("TEXT_MODEL_REASONING", "none") == "none":
        reasoning = {"reasoning": {"enabled": False}}
    body = runlog.redact_for_wire({
        "model": model,
        "max_tokens": 1024,
        "response_format": {"type": "json_object"},
        **reasoning,
        "messages": [{"role": "system", "content": TEXT_VALUE}, {"role": "user", "content": json.dumps(context)}],
    })
    field = context["field"].get("label")
    for _attempt in range(3):
        content = None
        result = post_json(base + "/chat/completions", key, body)
        try:
            content = result["choices"][0]["message"]["content"]
            output = json.loads(re.sub(r"^\s*```\w*\s*|\s*```\s*$", "", content))
            value = output["text"]
        except (KeyError, IndexError, TypeError, ValueError):
            continue  # not the shape that was asked for: ask again
        if value is None:
            raise MissingValue(f"The goal does not say what to type in {field!r}.")
        if value == "":
            raise LeaveBlank(f"Nothing to type in {field!r}.")
        if set(output) == {"text"} and isinstance(value, str) and value.strip() and len(value) <= 2000:
            return value
        break
    raise ValueError(f"Text helper returned no valid field value; nothing typed. Response: {content!r}")
