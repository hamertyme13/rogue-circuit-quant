"""Stable strategy configuration identity and restricted promotion stages."""

import hashlib
import json


RESEARCH = "RESEARCH"
BACKTESTED = "BACKTESTED"
OUT_OF_SAMPLE = "OUT_OF_SAMPLE"
LIMITED_LIVE_CANDIDATE = "LIMITED_LIVE_CANDIDATE"
SUSPENDED = "SUSPENDED"


def strategy_identity(name: str, model_version: str, parameters: dict) -> dict:
    if not isinstance(name, str) or not name.strip():
        raise ValueError("Strategy name is required.")
    if not isinstance(model_version, str) or not model_version.strip():
        raise ValueError("Strategy model version is required.")
    if not isinstance(parameters, dict) or not parameters:
        raise ValueError("Strategy parameters are required.")
    if any(not isinstance(key, str) or not key for key in parameters):
        raise ValueError("Strategy parameter names must be nonempty strings.")
    if any(type(value) not in {int, float, str} for value in parameters.values()):
        raise ValueError("Strategy parameters must be scalar values.")
    canonical = json.dumps(
        {"name": name, "model_version": model_version, "parameters": parameters},
        sort_keys=True, separators=(",", ":"), allow_nan=False,
    )
    return {
        "name": name,
        "model_version": model_version,
        "parameters": dict(parameters),
        "version_hash": hashlib.sha256(canonical.encode("utf-8")).hexdigest(),
    }
