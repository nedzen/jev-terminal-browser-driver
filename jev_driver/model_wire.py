"""Decision-request wire: client, endpoints, credentials, and response validation.

`model.py` imports these names, so a test that patches `model.post_json` or reads
`model.CLIENT` sees the same objects the request path uses. Key *lookup* stays in
`model.py`: it is the seam tests replace to simulate a keyless machine.
"""

import hashlib
import math
import os
import re
import time

import httpx

from .questions import NEXT_ACTION, TARGET, TEXT_VALUE

BACKEND_MODEL = "typesafe"
BACKEND_DETERMINISTIC = "deterministic"
NOT_EXECUTED = "not-executed"
CALIBRATION_SURFACE = "typesafe_cloud"

CLIENT = httpx.Client(http2=True, timeout=25)
DEFAULT_BASE = "https://api.typesafe.ai"
# Sum-of-probabilities slack. Loose enough for a rounded backend answer, tight
# enough that a head still has to commit to a distribution.
PROBABILITY_TOLERANCE = 0.05
# What a model id is allowed to look like: `jev-1.13.0`, `local`,
# `inception/mercury-2.5`. Anchored and free of whitespace and control
# characters, because the value is provider-supplied and is echoed into the run
# log and the CLI's rendering of it. The pattern cannot bound its own length, so
# `_MODEL_ID_MAX` does: a provider must not be able to write an unbounded string
# into our records by choosing a long id.
_MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*(/[A-Za-z0-9][A-Za-z0-9._+-]*)?")
_MODEL_ID_MAX = 128

# Fixed name/prompt pairs: the digest must not depend on dict order, and a
# prompt swapped between names must not collide with its neighbour.
_SPEC_NAMES = ("NEXT_ACTION", "TARGET", "TEXT_VALUE")
_SPEC_PROMPTS = (NEXT_ACTION, TARGET, TEXT_VALUE)


def question_spec_hash(prompts=None):
    """Truncated sha256 of the shipped decision prompts (prompt provenance)."""
    if prompts is None:
        pairs = tuple(zip(_SPEC_NAMES, _SPEC_PROMPTS))
    else:
        prompts = tuple(prompts)
        if len(prompts) != len(_SPEC_NAMES):
            raise ValueError(f"question_spec_hash takes {len(_SPEC_NAMES)} prompts")
        pairs = tuple(zip(_SPEC_NAMES, prompts))
    blob = "".join(f"{name}\x1f{prompt}\x1e" for name, prompt in pairs)
    return hashlib.sha256(blob.encode("utf-8")).hexdigest()[:16]


QUESTION_SPEC_HASH = question_spec_hash()


def decisions_url() -> str:
    explicit = os.environ.get("DECISION_GATE_URL", "").strip()
    if explicit:
        return explicit
    base = os.environ.get("TYPESAFE_BASE_URL", DEFAULT_BASE).strip().rstrip("/")
    if base.endswith("/v1/systemone"):
        return base
    return base + "/v1/systemone"


def explicit_endpoint(name: str) -> str | None:
    """Operator-configured endpoint for ``name``, or None (hosted defaults need a key)."""
    try:
        return os.environ.get(name, "").strip() or None
    except Exception:
        return None


def post_json(url, key, body):
    # An unauthenticated local backend must not receive a "Bearer " header:
    # an empty credential is no credential, not a malformed one. Deciding that
    # the credential may be empty at all belongs to the callers (`choose`,
    # `field_text`), which allow it only for an explicitly configured endpoint;
    # this function only renders the key it was handed.
    headers = {"Authorization": f"Bearer {key}"} if key else None
    for attempt in range(3):
        try:
            response = CLIENT.post(url, json=body, headers=headers)
        except httpx.HTTPError:
            raise RuntimeError("Model connection failed; no action executed.") from None
        if response.status_code in {429, 503, 504, 529} and attempt < 2:
            time.sleep(0.5 * 2**attempt)
            continue
        if response.is_error:
            raise RuntimeError(f"Model provider returned HTTP {response.status_code}; no action executed.")
        try:
            data = response.json()
        except ValueError:
            # 2xx with a non-JSON or empty body (HTML gateway/CDN error page):
            # a transient provider failure, not a usable response.
            if attempt < 2:
                time.sleep(0.5 * 2**attempt)
                continue
            raise RuntimeError("Model provider returned an invalid response body; no action executed.")
        error = data.get("error") if isinstance(data, dict) else None
        if error:
            message = error.get("message", error) if isinstance(error, dict) else error
            # Some gateways emit string-typed codes ("503"); normalize.
            if attempt < 2 and isinstance(error, dict) and str(error.get("code")) in {"429", "503", "504", "529"}:
                time.sleep(0.5 * 2**attempt)
                continue
            raise RuntimeError(f"Model provider returned an error: {message}")
        return data
    raise RuntimeError("Model unavailable")


def validate_choice(answer, ids):
    try:
        probabilities = answer["probabilities"]
        # Some backends name the picked option `decision`, others `choice`.
        chosen = answer["choice"] if "choice" in answer else answer["decision"]
        numbers = [*probabilities.values(), answer["confidence"]]
        valid = (
            chosen in ids
            and set(probabilities) == set(ids)
            and all(type(n) in (int, float) and math.isfinite(n) and 0 <= n <= 1 for n in numbers)
            and abs(sum(probabilities.values()) - 1) < PROBABILITY_TOLERANCE
            and probabilities[chosen] >= max(probabilities.values()) - 1e-6
            # Both keys present and disagreeing is a contradictory answer, not a
            # preference to resolve.
            and ("choice" not in answer or "decision" not in answer or answer["choice"] == answer["decision"])
        )
    except (KeyError, TypeError, ValueError):
        valid = False
    if not valid:
        raise ValueError("Invalid TypeSafe response; no action executed.")
    # A copy: raw_answers must keep exactly what the backend sent, while callers
    # always read the winner under "choice".
    return {**answer, "choice": chosen}


def validate_response_model(answer):
    """Validated response model id, or refuse (never echo the offending value)."""
    name = answer.get("model") if isinstance(answer, dict) else None
    if not isinstance(name, str) or len(name) > _MODEL_ID_MAX or not _MODEL_ID_RE.fullmatch(name):
        raise RuntimeError("Model provider returned an unexpected model id; no action executed.")
    return name


def sole_candidate_answer(candidates):
    """Sole legal answer for a one-candidate head (same shape as validate_choice)."""
    (index,) = candidates
    return {"choice": index, "confidence": 1.0, "probabilities": {index: 1.0}}


class MissingValue(ValueError):
    """The field needs something only the user knows."""


class LeaveBlank(ValueError):
    """The goal wants this field empty. Not a failure: go on with the other fields."""


class _PermanentError(ValueError):
    """Deterministic field_text failure — do not retry."""


def _request_retryable(exc: RuntimeError) -> bool:
    """True for retryable provider failures (429/5xx), not deterministic ones."""
    msg = str(exc)
    if "HTTP 429" in msg:
        return True
    if "HTTP 4" in msg:
        return False
    return "Model unavailable" not in msg


def _strip_code_fences(text):
    """Remove a surrounding markdown code fence (with or without a language tag)."""
    if not isinstance(text, str):
        raise ValueError("Text helper response was not a string")
    lines = text.strip().splitlines()
    if lines and lines[0].lstrip().startswith("```"):
        lines = lines[1:]
    if lines and lines[-1].strip() == "```":
        lines = lines[:-1]
    return "\n".join(lines).strip()


def _read_answers(result, targets, controls, operations, bypassed):
    """Validate each answered head and resolve the id this tick executes."""
    operation_answer = validate_choice(result["answers"].get("operation", {}), operations)
    operation = operation_answer["choice"]
    target = None
    target_answer = None
    probabilities = {}
    # Per-question provenance. A consumer calibrating on confidence reads
    # stages[<head>]["backend"]: "deterministic" numbers are ours, not the
    # model's, however plausible they look.
    stages = {"operation": {"backend": BACKEND_MODEL, "source": "model"}}
    if operation in targets:
        if operation in bypassed:
            target_answer = validate_choice(sole_candidate_answer(targets[operation]), targets[operation])
            target = target_answer["choice"]
            stages[operation] = {
                "backend": BACKEND_DETERMINISTIC,
                "source": "bypass",
                "target": target,
                "confidence": target_answer["confidence"],
                "probabilities": dict(target_answer["probabilities"]),
            }
        else:
            answer = result["answers"].get(operation.lower() + "_target", {})
            target_answer = validate_choice(answer, targets[operation])
            target = target_answer["choice"]
            stages[operation] = {"backend": BACKEND_MODEL, "source": "model"}
        choice = targets[operation][target]["id"]
        probabilities = {a["id"]: target_answer["probabilities"][index] for index, a in targets[operation].items()}
    else:
        choice = controls[operation]["id"] if operation in controls else operation
        probabilities[choice] = operation_answer["probabilities"][operation]
    # Every bypassed head gets an entry, not only the one this decision executed.
    # `bypassed_heads` and `decision_source: mixed` claim heads were answered in
    # process, and a record that names a bypass with no stage for it cannot be
    # checked without replaying the request. An unexecuted bypass carries no
    # numbers at all — that is the point of it — so it says so and stops there.
    # Sorted, because insertion order is what the run log serialises.
    for head in sorted(bypassed):
        stages.setdefault(head, {"backend": BACKEND_DETERMINISTIC, "source": NOT_EXECUTED})
    return {
        "choice": choice,
        "operation": operation,
        "target": target,
        "confidence": operation_answer["confidence"],
        "probabilities": probabilities,
        "operation_probabilities": operation_answer["probabilities"],
        "target_probabilities": target_answer["probabilities"] if target_answer else {},
        "target_confidence": target_answer["confidence"] if target_answer else None,
        "stages": stages,
    }


def _attach_provenance(resolved, *, result, sent, latency_ms, bypassed):
    """The decision record: what was chosen, by which model, under which prompt."""
    return {
        **resolved,
        "raw_answers": result["answers"],
        "model": result["model"],
        "usage": result.get("usage", {}),
        "latency_ms": latency_ms,
        "request": sent,
        # backend names the surface that produced the executed choice (the
        # operation head is always the model's; a bypassed target head is not).
        "backend": BACKEND_DETERMINISTIC if resolved["operation"] in bypassed else BACKEND_MODEL,
        "model_version": result.get("model_version") or result.get("version"),
        "question_spec_hash": QUESTION_SPEC_HASH,
        "decision_source": "mixed" if bypassed else "model",
        "calibration_surface": CALIBRATION_SURFACE,
        # Every head that was answered in process, not just the executed one, so
        # "mixed" is auditable without replaying the request. `stages` carries the
        # matching per-head record: a bypass the model chose is `bypass`, a bypass
        # another operation won instead is `not-executed`.
        "bypassed_heads": sorted(bypassed),
    }


