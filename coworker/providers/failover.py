"""Multi-channel failover (P0 2026-12-11, ROADMAP v0.3.5).

A relay ("中转站") account often isn't enough — channels run out of balance (402),
hit rate limits (429), or their token gets disabled. A provider profile may now hold
an ordered list of channels; when the primary channel fails with a SWITCHABLE error
(balance / rate-limit / invalid-token), the call retries transparently on the next
channel of the same provider. Parameter errors (400) are never retried: switching
channels cannot fix a malformed request, and retrying it would just burn the
backup channels (and, on relays, their money).

A channel is `{base_url, api_key}` overlaid onto the provider's stored profile.
The legacy top-level `api_key`/`base_url` fields are always channel 1; extra
channels live in `profile["channels"]` (list, in priority order). On success the
winning channel is stamped on the turn's `served_by` sidecar (only when a
failover actually happened — a primary-channel reply keeps whatever `served_by`
the provider itself reported, e.g. OpenRouter's upstream host), so the run record
proves which channel served it.
"""

from __future__ import annotations

import threading
from typing import Any, Optional

from .base import AssistantTurn, ProviderClient
from .registry import build_provider_client

# Body-text markers (lowercase) that mean "this channel can't serve right now" —
# mirroring the relay/vendor tables in errors.py. A 400 carrying a billing body
# (Anthropic's "credit balance is too low") IS switchable: it's a balance failure
# wearing a 400, not a request problem.
_SWITCHABLE_BODY = (
    # balance / quota (relays + vendors)
    "余额不足",
    "额度已用尽",
    "欠费",
    "insufficient user quota",
    "insufficient_quota",
    "exceeded your current quota",
    "credit balance is too low",
    "billing hard limit",
    "account balance",
    # rate limits / saturation
    "请求过于频繁",
    "负载已饱和",
    "请求频率超限",
    "rate limit exceeded",
    "too many requests",
    # dead tokens — the NEXT channel carries its own key, so switching helps
    "无效的令牌",
    "令牌验证失败",
    "令牌状态不可用",
    "invalid api key",
    "invalid token",
    "authentication fails",
    # no channel serves this model on THIS relay — another channel might (the
    # most common multi-relay shape: different relays stock different models)
    "无可用渠道",
    "模型不存在",
    "channel not available",
    "no available channel",
)


def channels_from_profile(profile: Optional[dict[str, Any]]) -> list[dict[str, str]]:
    """Ordered failover channels for a provider profile, primary first.

    Channel 1 is the legacy top-level `api_key`/`base_url`; entries from
    `profile["channels"]` follow in stored order. Blank entries are dropped and
    exact duplicates (same base_url + api_key) collapse — retrying an identical
    channel can only replay the same failure.
    """
    profile = profile or {}
    out: list[dict[str, str]] = []
    legacy = {
        "base_url": str(profile.get("base_url") or "").strip(),
        "api_key": str(profile.get("api_key") or "").strip(),
    }
    if legacy["base_url"] or legacy["api_key"]:
        out.append(legacy)
    raw = profile.get("channels")
    if isinstance(raw, list):
        for entry in raw:
            if not isinstance(entry, dict):
                continue
            ch = {
                "base_url": str(entry.get("base_url") or "").strip(),
                "api_key": str(entry.get("api_key") or "").strip(),
            }
            if (ch["base_url"] or ch["api_key"]) and ch not in out:
                out.append(ch)
    return out


def channel_label(index: int, channel: dict[str, str]) -> str:
    """A human-readable, secret-free channel tag for run records and logs."""
    host = ""
    base = channel.get("base_url") or ""
    if "://" in base:
        host = base.split("://", 1)[1].split("/", 1)[0]
    key = channel.get("api_key") or ""
    tail = f"…{key[-4:]}" if len(key) > 8 else ""
    return f"channel {index + 1}" + (f" ({host})" if host else "") + (f" {tail}" if tail else "")


def is_switchable(exc: Exception) -> bool:
    """Whether failing over to the next channel could plausibly fix this error.

    Switchable: HTTP 402 (balance) / 429 (rate limit) / 401 (this channel's own
    token dead) — and any body text that reads as balance / rate-limit /
    invalid-token regardless of status (relay bodies and vendors' billing 400s).
    Everything else (400 bad request, timeouts, DNS…) is NOT switchable: the
    request itself is the problem or the network is down for every channel alike.
    """
    status = getattr(exc, "status_code", None)
    if status in (401, 402, 429):
        return True
    text = str(exc).lower()
    return any(marker in text for marker in _SWITCHABLE_BODY)


class FailoverClient(ProviderClient):
    """Wraps one provider's ordered channels: retry SWITCHABLE failures on the
    next channel, tag the winner on `served_by`, and surface the last error when
    every channel is exhausted (raw exception preserved for the translation layer).
    """

    def __init__(
        self,
        name: str,
        profile: dict[str, Any],
        secrets: Any,
        *,
        channels: Optional[list[dict[str, str]]] = None,
    ) -> None:
        self._name = name
        self._profile = dict(profile or {})
        self._secrets = secrets
        self._channels = channels or channels_from_profile(self._profile)
        self._clients: dict[int, ProviderClient] = {}
        self._lock = threading.Lock()
        # The most recent failover trace: [{"from": label, "error": "..."}] — reset
        # per call, surfaced in tests and (later) the run-record UI.
        self.last_trace: list[dict[str, str]] = []

    def _client(self, index: int) -> ProviderClient:
        with self._lock:
            client = self._clients.get(index)
            if client is None:
                overlay = dict(self._profile)
                ch = self._channels[index]
                # A channel overrides ONLY what it declares: a key-only entry
                # inherits the profile's base_url (the dominant real shape — same
                # relay, rotated key), and an endpoint-only entry inherits the
                # profile's key. Blanking both would silently drop the endpoint
                # and land the call on the provider's default host (real-run bug
                # caught 2026-12-11: a backup relay key sent to api.deepseek.com).
                if ch.get("base_url"):
                    overlay["base_url"] = ch["base_url"]
                if ch.get("api_key"):
                    overlay["api_key"] = ch["api_key"]
                client = build_provider_client(self._name, overlay, self._secrets)
                self._clients[index] = client
            return client

    def _tag(self, turn: AssistantTurn, index: int) -> None:
        """Stamp the winning channel on the sidecar — but only when a failover
        actually happened: a primary-channel reply keeps the provider's own
        `served_by` (e.g. OpenRouter's upstream host). A provider-reported host on
        a failover win is appended, never overwritten."""
        if index == 0 or turn is None:
            return
        tag = channel_label(index, self._channels[index])
        turn.served_by = f"{turn.served_by} via {tag}" if turn.served_by else tag

    def complete(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        **settings: Any,
    ) -> AssistantTurn:
        self.last_trace = []
        last_exc: Optional[Exception] = None
        for index in range(len(self._channels)):
            try:
                turn = self._client(index).complete(
                    model=model, messages=messages, tools=tools, **settings
                )
            except Exception as exc:
                last_exc = exc
                if index + 1 < len(self._channels) and is_switchable(exc):
                    self.last_trace.append(
                        {
                            "from": channel_label(index, self._channels[index]),
                            "error": str(exc)[:300],
                        }
                    )
                    continue
                raise
            self._tag(turn, index)
            return turn
        raise last_exc or RuntimeError("no failover channels configured")

    def stream(
        self,
        *,
        model: str,
        messages: list[dict[str, Any]],
        tools: Optional[list[dict[str, Any]]] = None,
        **settings: Any,
    ):
        # Mid-stream failover is unsafe (partial output may already be shown), so
        # the failover window closes the moment the first chunk arrives: the first
        # chunk is pulled inside the try, and once it exists this channel is
        # committed.
        self.last_trace = []
        last_exc: Optional[Exception] = None
        for index in range(len(self._channels)):
            try:
                chunks = self._client(index).stream(
                    model=model, messages=messages, tools=tools, **settings
                )
                first = next(chunks)  # force the request now
            except StopIteration:
                first = None  # a stream that ends empty — still a success
            except Exception as exc:
                last_exc = exc
                if index + 1 < len(self._channels) and is_switchable(exc):
                    self.last_trace.append(
                        {
                            "from": channel_label(index, self._channels[index]),
                            "error": str(exc)[:300],
                        }
                    )
                    continue
                raise
            self._tag_gen(index, first)
            if first is not None:
                yield first
            if chunks is not None:
                # The turn usually rides the FINAL chunk, not the first (real-run
                # audit showed served_by=None on streamed wins) — tag whichever
                # later chunk carries it.
                tagged = first is not None and getattr(first, "turn", None) is not None
                for chunk in chunks:
                    if not tagged and getattr(chunk, "turn", None) is not None:
                        self._tag(chunk.turn, index)
                        tagged = True
                    yield chunk
            return
        raise last_exc or RuntimeError("no failover channels configured")

    def _tag_gen(self, index: int, first: Any) -> None:
        if first is not None and getattr(first, "turn", None) is not None:
            self._tag(first.turn, index)

    def capabilities(self, model: str):
        return self._client(0).capabilities(model)
