"""P0 (2026-12-11): multi-channel failover — channel extraction from a provider
profile, switchable-error classification, the FailoverClient retry loop (402/429
switch, 400 no), served_by tagging on failover wins, stream semantics (failover
only before the first chunk), and router wiring."""

import pytest

from coworker.providers.base import AssistantTurn, ModelCapabilities, StreamChunk
from coworker.providers.failover import (
    FailoverClient,
    channels_from_profile,
    channel_label,
    is_switchable,
)
from coworker.providers.router import ProviderRouter


# -- helpers -------------------------------------------------------------------

class _FakeError(Exception):
    def __init__(self, status_code=None, message="boom"):
        super().__init__(message)
        if status_code is not None:
            self.status_code = status_code


class _StubClient:
    """Scripted per-channel client: each call pops one behavior from a queue.

    A script item is either an Exception (raise it) or, for complete(), a text;
    for stream(), a list of StreamChunk (an exception inside the list fails
    mid-stream, after earlier chunks were yielded)."""

    def __init__(self, script):
        self.script = list(script)
        self.calls = 0

    def complete(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        return AssistantTurn(text=item)

    def stream(self, *, model, messages, tools=None, **settings):
        self.calls += 1
        item = self.script.pop(0)
        if isinstance(item, Exception):
            raise item
        for chunk in item:
            if isinstance(chunk, Exception):
                raise chunk  # a mid-stream failure, after earlier chunks were yielded
            yield chunk

    def capabilities(self, model):
        return ModelCapabilities()


@pytest.fixture
def patched_build(monkeypatch):
    """Patch failover.build_provider_client with a stub factory. Scripts are keyed
    by the api_key the FailoverClient overlay carries, so a channel's identity
    survives the lazy rebuild. install(scripts) → {api_key: _StubClient}."""
    holder: dict = {}

    def install(scripts: dict):
        built: dict = {}

        def factory(name, profile, secrets):
            key = (profile or {}).get("api_key") or ""
            client = _StubClient(scripts.get(key, []))
            built[key] = client
            return client

        monkeypatch.setattr(
            "coworker.providers.failover.build_provider_client", factory
        )
        holder["built"] = built
        return built

    holder["install"] = install
    yield holder


# -- channels_from_profile ------------------------------------------------------

def test_legacy_fields_are_channel_one():
    chs = channels_from_profile({"api_key": "sk-1", "base_url": "https://a/v1"})
    assert chs == [{"base_url": "https://a/v1", "api_key": "sk-1"}]


def test_extra_channels_follow_in_order_and_dedupe():
    profile = {
        "api_key": "sk-1",
        "base_url": "https://a/v1",
        "channels": [
            {"api_key": "sk-2", "base_url": "https://b/v1"},
            {"api_key": "sk-2", "base_url": "https://b/v1"},  # exact dup → dropped
            {"api_key": "", "base_url": ""},  # blank → dropped
            "garbage",  # non-dict → dropped
            {"api_key": "sk-3"},  # key-only channel is legal
        ],
    }
    chs = channels_from_profile(profile)
    assert chs == [
        {"base_url": "https://a/v1", "api_key": "sk-1"},
        {"base_url": "https://b/v1", "api_key": "sk-2"},
        {"base_url": "", "api_key": "sk-3"},
    ]


def test_empty_profile_has_no_channels():
    assert channels_from_profile({}) == []
    assert channels_from_profile(None) == []


def test_channel_label_masks_the_key():
    label = channel_label(
        1, {"base_url": "https://backup.example/v1", "api_key": "sk-abcdefghij1234"}
    )
    assert "backup.example" in label
    assert "sk-abcdefghij1234" not in label
    assert label.startswith("channel 2")


# -- is_switchable ---------------------------------------------------------------

def test_switchable_status_codes():
    assert is_switchable(_FakeError(402))
    assert is_switchable(_FakeError(429))
    assert is_switchable(_FakeError(401))


def test_balance_and_rate_limit_bodies_switch_even_on_400():
    # Anthropic's billing failure rides a 400 — still a channel problem.
    assert is_switchable(_FakeError(message="credit balance is too low"))
    assert is_switchable(_FakeError(400, "当前令牌额度已用尽"))
    assert is_switchable(_FakeError(400, "请求过于频繁"))


def test_no_available_channel_switches():
    """Real-world shape: relay A doesn't stock the model, relay B does."""
    assert is_switchable(_FakeError(404, "当前分组无可用渠道"))
    assert is_switchable(_FakeError(404, "该模型不存在或已下线"))
    assert is_switchable(_FakeError(message="no available channel"))


def test_request_errors_and_network_failures_do_not_switch():
    assert not is_switchable(_FakeError(400, "invalid_request_error: bad tool schema"))
    assert not is_switchable(_FakeError(500, "internal server error"))
    assert not is_switchable(_FakeError(message="connection timed out"))


# -- FailoverClient.complete ------------------------------------------------------

def test_complete_falls_over_on_429_and_tags_served_by(patched_build):
    built = patched_build["install"](
        {"sk-1": [_FakeError(429, "rate limit exceeded")], "sk-2": ["ok from backup"]}
    )
    client = FailoverClient(
        "openai",
        {"api_key": "sk-1", "channels": [{"api_key": "sk-2"}]},
        secrets=None,
    )
    turn = client.complete(model="gpt-x", messages=[])
    assert turn.text == "ok from backup"
    # Failover happened → the winner is stamped; a primary win keeps its tag (below).
    assert turn.served_by and "channel 2" in turn.served_by
    assert built["sk-1"].calls == 1 and built["sk-2"].calls == 1
    assert len(client.last_trace) == 1
    assert "rate" in client.last_trace[0]["error"].lower()


def test_complete_primary_success_keeps_provider_served_by(patched_build):
    patched_build["install"]({"sk-1": ["ok"]})
    client = FailoverClient("openai", {"api_key": "sk-1"}, secrets=None)
    turn = client.complete(model="gpt-x", messages=[])
    assert turn.text == "ok"
    assert turn.served_by is None  # no failover → tag untouched


def test_complete_400_does_not_switch(patched_build):
    built = patched_build["install"](
        {"sk-1": [_FakeError(400, "bad request")], "sk-2": ["nope"]}
    )
    client = FailoverClient(
        "openai",
        {"api_key": "sk-1", "channels": [{"api_key": "sk-2"}]},
        secrets=None,
    )
    with pytest.raises(_FakeError):
        client.complete(model="gpt-x", messages=[])
    assert built["sk-1"].calls == 1 and "sk-2" not in built  # backup never built


def test_complete_exhausted_channels_raise_last_error(patched_build):
    patched_build["install"](
        {"sk-1": [_FakeError(429, "one")], "sk-2": [_FakeError(402, "two")]}
    )
    client = FailoverClient(
        "openai",
        {"api_key": "sk-1", "channels": [{"api_key": "sk-2"}]},
        secrets=None,
    )
    with pytest.raises(_FakeError) as excinfo:
        client.complete(model="gpt-x", messages=[])
    assert "two" in str(excinfo.value)  # the LAST channel's error, not the first
    assert len(client.last_trace) == 1


# -- FailoverClient.stream ---------------------------------------------------------

def _stream_chunks(text):
    return [StreamChunk(text_delta=text)]


def test_stream_falls_over_before_first_chunk(patched_build):
    built = patched_build["install"](
        {
            "sk-1": [_FakeError(429, "too many requests")],
            "sk-2": [_stream_chunks("backup chunk")],
        }
    )
    client = FailoverClient(
        "openai",
        {"api_key": "sk-1", "channels": [{"api_key": "sk-2"}]},
        secrets=None,
    )
    chunks = list(client.stream(model="gpt-x", messages=[]))
    assert [c.text_delta for c in chunks] == ["backup chunk"]
    assert built["sk-1"].calls == 1 and built["sk-2"].calls == 1


def test_stream_mid_stream_failure_does_not_switch(patched_build):
    # The primary channel fails AFTER its first chunk — committed, not retried
    # (partial output may already be on screen; a retry would duplicate it).
    built = patched_build["install"](
        {
            "sk-1": [
                [StreamChunk(text_delta="partial"), _FakeError(429, "too many requests")]
            ],
            "sk-2": [_stream_chunks("should not run")],
        }
    )
    client = FailoverClient(
        "openai",
        {"api_key": "sk-1", "channels": [{"api_key": "sk-2"}]},
        secrets=None,
    )
    with pytest.raises(_FakeError):
        list(client.stream(model="gpt-x", messages=[]))
    assert "sk-2" not in patched_build["built"]


def test_stream_tags_turn_on_final_chunk(patched_build):
    """Real-run bug (2026-12-11): the turn rides the FINAL stream chunk — the tag
    must land there, not only on the first chunk (audit showed served_by=None)."""
    built = patched_build["install"](
        {
            "sk-1": [_FakeError(429, "too many requests")],
            "sk-2": [
                [
                    StreamChunk(text_delta="hel"),
                    StreamChunk(text_delta="lo", turn=AssistantTurn(text="hello")),
                ]
            ],
        }
    )
    client = FailoverClient(
        "openai",
        {"api_key": "sk-1", "channels": [{"api_key": "sk-2"}]},
        secrets=None,
    )
    chunks = list(client.stream(model="gpt-x", messages=[]))
    final = next(c for c in chunks if c.turn is not None)
    assert final.turn.served_by and "channel 2" in final.turn.served_by
    assert built["sk-1"].calls == 1 and built["sk-2"].calls == 1


# -- router wiring -------------------------------------------------------------------

class _Secrets:
    def __init__(self, profiles):
        self._profiles = profiles

    def get(self, key):
        return self._profiles.get(key)


def test_router_wraps_multichannel_profile(monkeypatch):
    seen = []

    def factory(name, profile, secrets):
        seen.append(dict(profile))
        return _StubClient([])

    monkeypatch.setattr(
        "coworker.providers.failover.build_provider_client", factory
    )
    monkeypatch.setattr(
        "coworker.providers.router.build_provider_client", factory
    )
    secrets = _Secrets(
        {
            "provider:openai": {
                "api_key": "sk-1",
                "channels": [{"base_url": "https://b.example/v1", "api_key": "sk-2"}],
            }
        }
    )
    router = ProviderRouter(secrets)
    from coworker.providers.failover import FailoverClient as FC

    client = router._client_for("gpt-x")
    assert isinstance(client, FC)
    assert len(client._channels) == 2
    # Overlay contract: the backup channel's rebuilt profile swaps in its endpoint+key.
    client._client(1)
    assert any(
        p.get("api_key") == "sk-2" and p.get("base_url") == "https://b.example/v1"
        for p in seen
    )
    # Single-channel profiles keep the plain path — no wrapper overhead.
    plain = ProviderRouter(_Secrets({"provider:openai": {"api_key": "sk-1"}}))._client_for(
        "gpt-x"
    )
    assert not isinstance(plain, FC)


def test_router_invalidates_failover_wrapper(monkeypatch):
    monkeypatch.setattr(
        "coworker.providers.failover.build_provider_client",
        lambda name, profile, secrets: _StubClient([]),
    )
    secrets = _Secrets(
        {"provider:openai": {"api_key": "sk-1", "channels": [{"api_key": "sk-2"}]}}
    )
    router = ProviderRouter(secrets)
    from coworker.providers.failover import FailoverClient as FC

    client = router._client_for("gpt-x")
    assert isinstance(client, FC)
    router.invalidate("openai")
    assert router._client_for("gpt-x") is not client


def test_key_only_channel_inherits_profile_base_url(monkeypatch):
    """Real-run bug (2026-12-11): a backup channel with only a key must inherit the
    profile's base_url — blanking it sent a relay key to the vendor's default host."""
    captured = []

    def factory(name, profile, secrets):
        captured.append(dict(profile))
        return _StubClient([])

    monkeypatch.setattr(
        "coworker.providers.failover.build_provider_client", factory
    )
    client = FailoverClient(
        "openai",
        {
            "api_key": "sk-1",
            "base_url": "https://relay.example/v1",
            "channels": [{"api_key": "sk-2"}],
        },
        secrets=None,
    )
    client._client(1)
    assert captured[-1]["api_key"] == "sk-2"
    assert captured[-1]["base_url"] == "https://relay.example/v1"  # inherited, not dropped


def test_endpoint_only_channel_inherits_profile_key(monkeypatch):
    captured = []

    def factory(name, profile, secrets):
        captured.append(dict(profile))
        return _StubClient([])

    monkeypatch.setattr(
        "coworker.providers.failover.build_provider_client", factory
    )
    client = FailoverClient(
        "openai",
        {
            "api_key": "sk-1",
            "base_url": "https://a.example/v1",
            "channels": [{"base_url": "https://b.example/v1"}],
        },
        secrets=None,
    )
    client._client(1)
    assert captured[-1]["base_url"] == "https://b.example/v1"
    assert captured[-1]["api_key"] == "sk-1"  # inherited


# -- manager set_provider: channels persistence -------------------------------------

def _fresh_manager(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    from coworker.server.manager import SessionManager

    return SessionManager(data_dir=tmp_path)


def test_manager_stores_and_reports_channels(tmp_path, monkeypatch):
    mgr = _fresh_manager(tmp_path, monkeypatch)
    res = mgr.set_provider(
        "openai",
        {
            "api_key": "sk-primary",
            "channels": [
                {"base_url": "https://b.example/v1", "api_key": "sk-backup"},
                {"api_key": "", "base_url": ""},  # blank row dropped
                "garbage",  # non-dict dropped
            ],
        },
    )
    assert res["ok"] is True
    stored = mgr.secrets.get("provider:openai")
    assert stored["channels"] == [{"base_url": "https://b.example/v1", "api_key": "sk-backup"}]
    row = next(p for p in mgr.get_providers() if p["name"] == "openai")
    # Masked only — the key itself never leaves the SecretStore.
    assert row["channels"] == [{"base_url": "https://b.example/v1", "key_tail": "backup"[-4:]}]
    assert "sk-backup" not in str(row)


def test_manager_channel_save_inherits_stored_key(tmp_path, monkeypatch):
    mgr = _fresh_manager(tmp_path, monkeypatch)
    mgr.set_provider(
        "openai",
        {"api_key": "sk-primary", "channels": [{"base_url": "https://b.example/v1", "api_key": "sk-backup"}]},
    )
    # Editor round-trip: same endpoint, blank key (the GET never returns keys).
    mgr.set_provider(
        "openai",
        {"channels": [{"base_url": "https://b.example/v1", "api_key": ""}]},
    )
    stored = mgr.secrets.get("provider:openai")
    assert stored["channels"] == [{"base_url": "https://b.example/v1", "api_key": "sk-backup"}]
    # A NEW endpoint with a blank key inherits nothing — it stays keyless until typed.
    mgr.set_provider(
        "openai",
        {"channels": [{"base_url": "https://c.example/v1", "api_key": ""}]},
    )
    stored = mgr.secrets.get("provider:openai")
    assert stored["channels"] == [{"base_url": "https://c.example/v1", "api_key": ""}]


def test_manager_empty_channels_clears(tmp_path, monkeypatch):
    mgr = _fresh_manager(tmp_path, monkeypatch)
    mgr.set_provider(
        "openai",
        {"api_key": "sk-primary", "channels": [{"api_key": "sk-backup"}]},
    )
    assert mgr.secrets.get("provider:openai").get("channels")
    mgr.set_provider("openai", {"channels": []})
    assert "channels" not in mgr.secrets.get("provider:openai")
