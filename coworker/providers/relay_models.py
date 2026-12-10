"""Live model discovery for OpenAI-compatible endpoints (relay/中转站 P2-1).

A keyed provider whose descriptor carries a `base_url` field speaks the OpenAI
vocabulary, so `GET {base}/models` lists everything the channel can serve — far
more than the curated matrix + COMPAT_MODELS ever know about. The list is cached
per provider (TTL, in-memory) and refreshed on demand (`fresh=True` from the
GUI's refresh button); `suggested_models` merges whatever the cache holds so the
picker shows relay models even before any explicit refresh.

Failures are reported, never raised: a dead channel degrades to the static
suggestions, with the last error kept for the GUI to show.
"""

from __future__ import annotations

import threading
import time
from typing import Any, Optional

import httpx

TTL_SECONDS = 300.0
_TIMEOUT = 10.0

_lock = threading.Lock()
# provider name -> {"models": [bare ids], "fetched_at": epoch, "error": str|None,
#                    "base_url": str}  (the base_url records what the cache answers for)
_cache: dict[str, dict[str, Any]] = {}
# Provider names with a refresh in flight — background kickers and a user clicking
# refresh repeatedly must not pile up concurrent fetches for the same channel.
_refreshing: set[str] = set()


def models_url(base_url: str) -> str:
    """`https://relay.example/v1` → `https://relay.example/v1/models`; tolerates a
    missing `/v1` (the OpenAI SDK adds it per-request, a raw httpx call must not)."""
    base = (base_url or "").strip().rstrip("/")
    if base and not base.endswith("/v1"):
        base = f"{base}/v1"
    return f"{base}/models"


def relay_models(
    name: str, base_url: str, api_key: Optional[str], *, fresh: bool = False
) -> dict[str, Any]:
    """The channel's model list for `name`, from the TTL cache unless `fresh`.
    Returns {"ok", "models", "fetched_at", "error"} — ok False carries the reason
    and keeps the previous cache untouched."""
    base = (base_url or "").strip()
    if not base:
        return {"ok": False, "models": [], "fetched_at": None, "error": "no endpoint configured"}
    with _lock:
        cached = _cache.get(name)
        if cached and not fresh and cached.get("base_url") == base:
            age = time.time() - float(cached.get("fetched_at") or 0)
            if age < TTL_SECONDS:
                return {"ok": True, **cached, "cached": True}
        if name in _refreshing:
            # Another thread is already on it: serve what we have (possibly nothing).
            return {
                "ok": bool(cached and cached.get("models")),
                "models": list((cached or {}).get("models") or []),
                "fetched_at": (cached or {}).get("fetched_at"),
                "error": (cached or {}).get("error"),
            }
        _refreshing.add(name)
    try:
        headers = {"Authorization": f"Bearer {api_key}"} if api_key else {}
        try:
            response = httpx.get(models_url(base), headers=headers, timeout=_TIMEOUT)
            response.raise_for_status()
            payload = response.json()
            ids = [
                str(item.get("id") or "").strip()
                for item in (payload.get("data") or [])
                if isinstance(item, dict) and item.get("id")
            ]
            if not ids:
                raise ValueError("the endpoint returned no models")
            entry = {
                "models": sorted(dict.fromkeys(ids)),
                "fetched_at": time.time(),
                "error": None,
                "base_url": base,
            }
        except (httpx.HTTPError, ValueError) as exc:
            detail = str(exc) or type(exc).__name__
            with _lock:
                # Keep serving the previous list (if any); only the error line moves.
                previous = dict(_cache.get(name) or {})
                previous["error"] = detail
                _cache[name] = previous
            return {
                "ok": False,
                "models": previous.get("models") or [],
                "fetched_at": previous.get("fetched_at"),
                "error": detail,
            }
        with _lock:
            _cache[name] = entry
        return {"ok": True, **entry}
    finally:
        with _lock:
            _refreshing.discard(name)


def cached_models(name: str) -> list[str]:
    """Whatever the cache holds for `name` right now (empty when none) — the
    zero-latency read `suggested_models` merges without touching the network."""
    with _lock:
        return list((_cache.get(name) or {}).get("models") or [])


def last_error(name: str) -> Optional[str]:
    with _lock:
        return (_cache.get(name) or {}).get("error")
