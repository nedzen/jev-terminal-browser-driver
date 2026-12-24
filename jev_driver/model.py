"""Jev on TypeSafe makes choices; a separate chat model writes field values.

Request assembly, the decision record, and the text helper live here; the HTTP
client, endpoint resolution, and response validators live in `model_wire.py` and
are re-exported so `model.X` stays the patchable seam it always was.
"""

import json
import os
import re
import time
from pathlib import Path

from . import runlog
from .model_wire import (
    LeaveBlank,
    MissingValue,  # noqa: F401 — re-exported: model.X is the patching seam
    _attach_provenance,
    _PermanentError,
    _read_answers,
    _request_retryable,
    _strip_code_fences,
    decisions_url,
    explicit_endpoint,
    post_json,
    validate_response_model,
)
from .questions import NEXT_ACTION, TARGET, TEXT_VALUE

DEFAULT_MODEL = "jev-1.13.0"
# An alias, not a version: a pinned model was retired and took all typing down with it.
DEFAULT_TEXT_MODEL = "~anthropic/claude-haiku-latest"
LABEL_MAX = 80
VALUE_MAX = 40
BACKEND_MODEL = "typesafe"
BACKEND_DETERMINISTIC = "deterministic"
CALIBRATION_SURFACE = "typesafe_cloud"
# A head that was skipped because it had one candidate, and whose decision some
# other operation won instead. Distinct from "bypass": no answer was needed, so
# there is no number a consumer could mistake for a model's.
NOT_EXECUTED = "not-executed"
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


# Element names this run refuses to act on, as compiled regexes. Installed once
# per run by cli.main: the loop cannot pass arguments into action_space, so the
# denylist lives here where both callers read it.
DENY_NAMES: tuple = ()


def set_deny_names(patterns=()) -> tuple:
    """Install this run's denylist, compiled once. A bad pattern raises before any decision."""
    global DENY_NAMES
    compiled = []
    for pattern in patterns or ():
        try:
            compiled.append(re.compile(pattern))
        except (re.error, TypeError):
            raise ValueError(f"deny_names pattern {str(pattern)[:60]!r} is not a valid regular expression.") from None
    DENY_NAMES = tuple(compiled)
    return DENY_NAMES


def _dedup_from_env() -> bool:
    raw = os.environ.get("WWWDRIVE_REQUEST_DEDUP", "").strip().lower()
    return raw not in {"", "0", "false", "no"}


# Request-assembly de-duplication, off by default so the full request keeps
# working unchanged: WWWDRIVE_REQUEST_DEDUP=1 opts a run into the compact body.
# Two payloads are duplicated when several operation heads are asked. Element
# labels ride both state.elements and every per-operation criteria, and the
# NEXT_ACTION/TARGET rules ride every question's instructions. Each is sent once
# instead. The gate is A/B only: whether the decision backend reads a hoisted
# rule block or a label it must now join on criteria is a backend property this
# module cannot assert, so bench_nway.py accuracy and the live Wikipedia action
# sequence are the only honest evidence that it is behaviour-neutral.
# Read from the environment at import so the gate is reachable from any entry
# point (cli.py installs the denylist and is owned elsewhere; bench_nway.py
# calls choose() directly) without any of them having to know this exists.
REQUEST_DEDUP: bool = _dedup_from_env()


def denied(action, patterns) -> bool:
    """True when the element name matches the denylist. Empty labels never deny."""
    label = str(action.get("label") or "")
    return bool(label) and any(re.search(pattern, label) for pattern in patterns)


def action_space(actions, deny_names=None):
    """Indexed actions after denylist drop — denied names are never offered."""
    patterns = DENY_NAMES if deny_names is None else deny_names
    if patterns:
        actions = [action for action in actions if not denied(action, patterns)]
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


def _build_request(state, goal, history):
    """Assemble the decision body: the operation head plus one per multi-candidate target.

    A head with a single candidate has no choice to make: asking only buys a hedged
    probability the agent cannot act on. Those heads are not asked at all; their
    answer is synthesized and tagged deterministic so a synthetic 1.0 is never
    mistaken for a model confidence.
    """
    elements, targets, controls = action_space(state["actions"])
    labels = {
        "CLICK": "Click an element, button, menu option, autocomplete suggestion, or calendar day.",
        "TYPE_TEXT": "Enter or replace text in an editable field. A small LLM will supply the value from the goal.",
        "SELECT": "Select an observed dropdown value.",
    }
    operations = {key: labels[key] for key in targets}
    operations.update({key: value["label"] for key, value in controls.items()})
    operations.update(DONE="Every requirement is visibly satisfied.", BLOCKED="No supported operation can progress.")
    bypassed = {operation for operation, candidates in targets.items() if len(candidates) == 1}
    questions = {
        "operation": {
            "type": "choice",
            "criteria": operations,
            "instructions": {"goal": goal, "rules": NEXT_ACTION},
        }
    }
    for operation, candidates in targets.items():
        if operation in bypassed:
            continue
        instructions = {"goal": goal, "operation": operation}
        # The rules block is optional per question (verified against the live
        # decision endpoint: a question without it is accepted, and an unknown
        # top-level sibling key is rejected with HTTP 400). So the gate drops the
        # repeats instead of hoisting them, leaving the operation head — the one
        # that picks the operation — byte-identical to the full request.
        if not REQUEST_DEDUP:
            instructions["rules"] = [NEXT_ACTION, TARGET]
        questions[operation.lower() + "_target"] = {
            "type": "choice",
            "criteria": {index: short_criterion(index, action) for index, action in candidates.items()},
            "instructions": instructions,
        }
    body = {
        "model": os.environ.get("DECISION_GATE_MODEL") or os.environ.get("TYPESAFE_DEFAULT_MODEL") or DEFAULT_MODEL,
        "state": {
            "page": {k: state[k] for k in ("url", "title", "text")},
            # The per-operation criteria above already carry every label, and
            # cli._target_labels reads labels from there, not from here, so the
            # copy in state is pure duplication when the gate is on.
            "elements": [
                {k: v for k, v in element.items() if k != "label"} if REQUEST_DEDUP else element for element in elements
            ],
            "recent_actions": [
                {k: h.get(k) for k in ("action", "kind", "text", "page_changed")} for h in history[-10:]
            ],
        },
        "questions": questions,
    }
    return body, targets, controls, operations, bypassed


def _call_gate(body):
    """Send the decision request. Returns (response, body-as-sent, latency_ms).

    Credential guard on the wire: page text, element labels and goal text are all
    third-party content, and a session token rendered into any of them would
    otherwise be handed to the model in a request nobody reviewed. The recorded
    `request` below is the body actually sent, so the audit trail cannot describe
    a different one. Scrubbed before the clock starts: it is our work, not the
    provider's latency.
    """
    key = load_decision_key()
    if not key and not explicit_endpoint("DECISION_GATE_URL"):
        raise RuntimeError("Set TYPESAFE_API_KEY; no action executed.")
    sent = runlog.redact_for_wire(body)
    started = time.perf_counter()
    result = post_json(decisions_url(), key, sent)
    validate_response_model(result)
    return result, sent, round((time.perf_counter() - started) * 1000)


def choose(state, goal, history):
    """One decision: build the request, call the gate, validate, attach provenance."""
    body, targets, controls, operations, bypassed = _build_request(state, goal, history)
    result, sent, latency_ms = _call_gate(body)
    resolved = _read_answers(result, targets, controls, operations, bypassed)
    return _attach_provenance(resolved, result=result, sent=sent, latency_ms=latency_ms, bypassed=bypassed)


def field_context(goal, action, page, history):
    return {
        "goal": goal,
        "field": {k: action.get(k) for k in ("label", "role", "value")},
        "page": {"title": page["title"], "text": page["text"][:6000]},
        "recent_actions": [{k: h.get(k) for k in ("action", "text")} for h in history[-6:]],
    }


def field_text(context):
    """Value to type from the text helper, or refuse (keyless only if endpoint is explicit)."""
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
    started = time.perf_counter()
    for attempt in range(3):
        content = None
        try:
            # Same wire guard as `choose`: the goal, the field label and the page
            # text all come from the page being driven, so a credential in any of
            # them must not be shipped to the text provider.
            result = post_json(
                base + "/chat/completions",
                key,
                runlog.redact_for_wire(
                    {
                        "model": model,
                        "max_tokens": 1024,
                        "response_format": {"type": "json_object"},
                        **reasoning,
                        "messages": [
                            {"role": "system", "content": TEXT_VALUE},
                            {
                                "role": "user",
                                "content": json.dumps(context),
                            },
                        ],
                    }
                ),
            )
            # Request failures (retryable RuntimeError from post_json) and
            # structurally malformed 200s (missing choices/message/content)
            # are retried: both are transient provider failures, not verdicts
            # on the task. Deterministic shape failures are not retried.
            content = result["choices"][0]["message"]["content"]
            output = json.loads(_strip_code_fences(content))
            value = output["text"]
            if value is None:
                raise MissingValue(f"The goal does not say what to type in {context['field'].get('label')!r}.")
            if value == "":
                raise LeaveBlank(f"Nothing to type in {context['field'].get('label')!r}.")
            if set(output) != {"text"} or not isinstance(value, str) or not value.strip() or len(value) > 2000:
                raise _PermanentError()
        except (LeaveBlank, MissingValue):
            raise
        except _PermanentError:
            raise ValueError(
                f"Text helper returned no valid field value; nothing typed. Response: {content!r}"
            ) from None
        except RuntimeError as exc:
            if attempt >= 2 or not _request_retryable(exc):
                detail = f" Response: {content!r}" if content is not None else f" Request failed: {exc}"
                raise ValueError(f"Text helper returned no valid field value; nothing typed.{detail}") from None
            time.sleep(0.5 * 2**attempt)
        except (KeyError, IndexError, TypeError, ValueError):
            if attempt >= 2:
                raise ValueError(
                    f"Text helper returned no valid field value; nothing typed. Response: {content!r}"
                ) from None
            time.sleep(0.5 * 2**attempt)
        else:
            return value, {
                "model": model,
                "latency_ms": round((time.perf_counter() - started) * 1000),
                "usage": result.get("usage", {}),
            }
