"""P2-1 (2026-12-10): live model discovery for OpenAI-compatible channels — URL
normalization, response parsing, TTL cache + fresh bypass, and the error path that
keeps the previous list instead of raising."""

import time

import httpx
import pytest

from coworker.providers import relay_models


@pytest.fixture(autouse=True)
def _clean_cache(monkeypatch):
    relay_models._cache.clear()
    relay_models._refreshing.clear()
    yield
    relay_models._cache.clear()
    relay_models._refreshing.clear()


class _FakeChannel:
    """Replaces httpx.get with a canned channel: statuses/payloads pop from the end."""

    def __init__(self):
        self.calls: list[httpx.Request | None] = []
        self.payload = {"data": [{"id": "b-model"}, {"id": "a-model"}, {"id": "a-model"}, {"id": ""}]}
        self.status = 200

    def install(self, monkeypatch):
        channel = self

        def fake_get(url, headers=None, timeout=None):
            channel.calls.append(
                httpx.Request("GET", url, headers=headers or {})
                if url.startswith("http")
                else None
            )
            if channel.status != 200:
                return httpx.Response(channel.status, json={"error": {"message": "boom"}}, request=httpx.Request("GET", url))
            return httpx.Response(200, json=channel.payload, request=httpx.Request("GET", url))

        monkeypatch.setattr(relay_models.httpx, "get", fake_get)


def test_models_url_appends_v1_only_when_missing():
    assert relay_models.models_url("https://relay.example/v1") == "https://relay.example/v1/models"
    assert relay_models.models_url("https://relay.example") == "https://relay.example/v1/models"
    assert relay_models.models_url("https://relay.example/") == "https://relay.example/v1/models"


def test_list_parses_sorted_and_deduped(monkeypatch):
    channel = _FakeChannel()
    channel.install(monkeypatch)
    out = relay_models.relay_models("relay", "https://relay.example/v1", "sk-test")
    assert out["ok"] and out["models"] == ["a-model", "b-model"]
    assert relay_models.cached_models("relay") == ["a-model", "b-model"]
    request = channel.calls[0]
    assert request.url.path.endswith("/v1/models")
    assert request.headers["authorization"] == "Bearer sk-test"


def test_cache_ttl_and_fresh_bypass(monkeypatch):
    relay_models._cache["relay"] = {
        "models": ["cached"], "fetched_at": time.time(), "error": None, "base_url": "https://x/v1",
    }
    # within TTL: served from cache, no network
    channel = _FakeChannel()
    channel.install(monkeypatch)
    assert relay_models.relay_models("relay", "https://x/v1", None)["models"] == ["cached"]
    assert channel.calls == []
    # fresh bypasses the cache — the fetch runs, fails, and the old list survives
    channel.status = 500
    out = relay_models.relay_models("relay", "https://x/v1", None, fresh=True)
    assert out["ok"] is False and out["models"] == ["cached"] and out["error"]
    assert relay_models.cached_models("relay") == ["cached"]
    # a DIFFERENT base_url invalidates the cached entry (fresh fetch, no stale copy)
    channel.status = 200
    channel.payload = {"data": [{"id": "moved"}]}
    assert relay_models.relay_models("relay", "https://other/v1", None)["models"] == ["moved"]


def test_error_shape_and_no_endpoint(monkeypatch):
    channel = _FakeChannel()
    channel.status = 401
    channel.install(monkeypatch)
    out = relay_models.relay_models("relay", "https://x/v1", None, fresh=True)
    assert out["ok"] is False and out["error"] and out["models"] == []
    assert relay_models.relay_models("relay", "", None)["error"] == "no endpoint configured"
