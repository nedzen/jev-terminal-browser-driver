"""The model providers over HTTP: endpoints, retries, and what counts as a valid answer."""

import math
import os
import re
import time

import httpx

CLIENT = httpx.Client(http2=True, timeout=25)
BUSY = {429, 503, 504, 529}
DEFAULT_BASE = "https://api.typesafe.ai"
# Sum-of-probabilities slack. Loose enough for a rounded backend answer, tight
# enough that a head still has to commit to a distribution.
PROBABILITY_TOLERANCE = 0.05
# Provider-supplied, and written to the log: anchored, no whitespace, bounded length.
_MODEL_ID_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9._+-]*(/[A-Za-z0-9][A-Za-z0-9._+-]*)?")
_MODEL_ID_MAX = 128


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
    return os.environ.get(name, "").strip() or None


def post_json(url, key, body):
    """The provider's answer. A passing failure is tried three times, a lasting one once."""
    # A local backend without a key must not receive an empty "Bearer " header.
    headers = {"Authorization": f"Bearer {key}"} if key else None
    for attempt in range(3):
        if attempt:
            time.sleep(0.5 * attempt)
        try:
            response = CLIENT.post(url, json=body, headers=headers)
        except httpx.HTTPError:
            problem = "could not be reached"
            continue
        if response.status_code in BUSY:
            problem = f"returned HTTP {response.status_code}"
            continue
        if response.is_error:
            raise RuntimeError(f"Model provider returned HTTP {response.status_code}; no action executed.")
        try:
            data = response.json()
        except ValueError:  # an HTML error page from a gateway
            problem = "returned an invalid response body"
            continue
        error = data.get("error") if isinstance(data, dict) else None
        if not error:
            return data
        message, code = (error.get("message", error), error.get("code")) if isinstance(error, dict) else (error, None)
        problem = f"returned an error: {message}"
        if str(code) not in {str(status) for status in BUSY}:
            break
    raise RuntimeError(f"Model provider {problem}; no action executed.")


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
    return {**answer, "choice": chosen}


def validate_model_name(answer) -> None:
    """Refuse a strange model id, without repeating it: it would reach the log."""
    name = answer.get("model") if isinstance(answer, dict) else None
    if not isinstance(name, str) or len(name) > _MODEL_ID_MAX or not _MODEL_ID_RE.fullmatch(name):
        raise RuntimeError("Model provider returned an unexpected model id; no action executed.")


class MissingValue(ValueError):
    """The field needs something only the user knows."""


class LeaveBlank(ValueError):
    """The goal wants this field empty. Not a failure: go on with the other fields."""
