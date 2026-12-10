"""One-shot vision probe for relay-served models (中转站体验包 P2-2).

Heuristics can never keep up with the names a relay invents, so the first turn
that carries an image toward a model judged non-vision fires a background probe:
a 1×1 px test image goes to the model through the SAME provider client the
session uses. 200 (any answer) → vision=True recorded; a rejection naming
images/vision → vision=False; anything transient (429, network, timeout) records
nothing and retries later. The verdict persists in the state dir, so the next
session trusts it instead of spending the turn on a placeholder again.

Resolution order in capabilities.py: user override > probe verdict > matrix >
heuristic. The engine still sends the placeholder for the turn that triggered
the probe — the model list never blocks on it.
"""

from __future__ import annotations

import json
import logging
import threading
import time
from typing import Any, Optional

from .base import ProviderClient

logger = logging.getLogger(__name__)

FILE_NAME = "vision_probe_cache.json"
_RETRY_INTERVAL = 900.0  # a transient failure retries no more often than this
_LOCAL_PREFIXES = ("ollama", "llamacpp", "vllm")

# 1×1 transparent PNG — the smallest payload that still exercises the image path.
_TINY_IMAGE_DATA_URI = (
    "data:image/png;base64,"
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)
_IMAGE_REJECT_MARKERS = (
    "image",
    "vision",
    "multimodal",
    "not support",
    "unsupported",
    "does not support",
    "multi_modal",
    "invalid_image",
)

_lock = threading.Lock()
# model id -> True/False verdict (only concluded probes persist here and on disk)
_cache: dict[str, bool] = {}
_loaded = False
# model id -> last probe attempt epoch (concluded or transient) for the retry gate
_attempts: dict[str, float] = {}


def _path():
    from ..secrets import state_dir

    return state_dir() / FILE_NAME


def _load() -> None:
    global _loaded
    if _loaded:
        return
    try:
        raw = json.loads(_path().read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        raw = {}
    if isinstance(raw, dict):
        _cache.update({str(k): bool(v.get("vision")) for k, v in raw.items() if isinstance(v, dict)})
    _loaded = True


def _save() -> None:
    try:
        path = _path()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            json.dumps(
                {k: {"vision": v, "probed_at": time.time()} for k, v in _cache.items()},
                indent=2,
                sort_keys=True,
            )
            + "\n",
            encoding="utf-8",
        )
    except OSError:
        logger.warning("vision probe cache could not be written", exc_info=True)


def probe_result(model: str) -> Optional[bool]:
    """The recorded verdict for `model` (True/False), or None when never concluded."""
    with _lock:
        _load()
        return _cache.get(model)


def record_result(model: str, vision: bool) -> None:
    with _lock:
        _load()
        _cache[model] = vision
        _attempts[model] = time.time()
        _save()


def _user_forced_vision(model: str) -> bool:
    """True when the user saved an explicit vision override — the probe must never
    second-guess an explicit setting (capabilities_for already applies it)."""
    from ..model_config import get as saved_model_config

    candidates = [model]
    if ":" in model:
        candidates.append(model.split(":", 1)[-1])
    return any("vision" in saved_model_config(key) for key in candidates)


def maybe_probe(provider: ProviderClient, model: str) -> bool:
    """Kick the background probe when it applies (cloud model, judged non-vision, no
    concluded verdict, no explicit user override, past the retry gate). Returns whether
    a verdict already stands — purely informational for the caller's logging."""
    if model.split(":", 1)[0].lower() in _LOCAL_PREFIXES and ":" in model:
        return False
    if _user_forced_vision(model):
        return False
    with _lock:
        _load()
        if _cache.get(model) is not None:
            return _cache[model]
        last = _attempts.get(model) or 0.0
        if time.time() - last < _RETRY_INTERVAL:
            return False
        _attempts[model] = time.time()
    threading.Thread(
        target=_probe_worker, args=(provider, model), name=f"vision-probe-{model}", daemon=True
    ).start()
    return True


def _probe_worker(provider: ProviderClient, model: str) -> None:
    messages = [
        {
            "role": "user",
            "content": [
                {"type": "text", "text": "What shape is this image? One word."},
                {"type": "image_url", "image_url": {"url": _TINY_IMAGE_DATA_URI}},
            ],
        }
    ]
    try:
        provider.complete(model=model, messages=messages, max_tokens=64)
    except Exception as exc:
        text = str(exc).lower()
        if any(marker in text for marker in _IMAGE_REJECT_MARKERS):
            record_result(model, False)
            logger.info("vision probe: %s rejected images — vision=False recorded", model)
        else:
            logger.info("vision probe: %s errored transiently, not recorded: %s", model, exc)
        return
    record_result(model, True)
    logger.info("vision probe: %s accepted the test image — vision=True recorded", model)
