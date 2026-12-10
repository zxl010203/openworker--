"""P2-2 (2026-12-10): the one-shot vision probe — verdict cache, merge order in
capabilities_for, the probe trigger's gating rules, and the worker's outcome
interpretation through a fake provider client."""

import pytest

from coworker import model_config
from coworker.providers import vision_probe
from coworker.providers.base import AssistantTurn


@pytest.fixture(autouse=True)
def _clean(tmp_path, monkeypatch):
    monkeypatch.setenv("COWORKER_STATE_DIR", str(tmp_path / "state"))
    vision_probe._cache.clear()
    vision_probe._attempts.clear()
    vision_probe._loaded = False
    yield
    vision_probe._cache.clear()
    vision_probe._attempts.clear()
    vision_probe._loaded = False


class _FakeProvider:
    """ProviderClient stand-in: records the probe call, fails on demand."""

    def __init__(self, *, raise_for: str | None = None):
        self.calls: list[dict] = []
        self.raise_for = raise_for

    def complete(self, *, model, messages, **settings):
        self.calls.append({"model": model, "messages": messages, **settings})
        if self.raise_for:
            raise RuntimeError(self.raise_for)
        return AssistantTurn(text="circle", tool_calls=[])


def _probe_messages(provider):
    return provider.calls[0]["messages"]


def test_verdict_persists_and_capabilities_merge(monkeypatch):
    # heuristic says a made-up relay model has no vision
    from coworker.providers.capabilities import capabilities_for

    assert capabilities_for("relayx:made-up-model").vision is False

    vision_probe.record_result("relayx:made-up-model", True)
    assert capabilities_for("relayx:made-up-model").vision is True
    # a rejection verdict also sticks
    vision_probe.record_result("relayx:other-model", False)
    assert capabilities_for("relayx:other-model").vision is False

    # persistence: a fresh module state reads the file back
    vision_probe._cache.clear()
    vision_probe._loaded = False
    assert vision_probe.probe_result("relayx:made-up-model") is True


def test_user_override_beats_the_probe():
    from coworker.providers.capabilities import capabilities_for

    vision_probe.record_result("relayx:made-up-model", True)
    model_config.set("relayx:made-up-model", {"vision": False})
    assert capabilities_for("relayx:made-up-model").vision is False


def test_maybe_probe_gating(monkeypatch):
    import time

    # local models never probe
    assert vision_probe.maybe_probe(_FakeProvider(), "ollama:llama3.1:8b") is False
    # an explicit user override is never second-guessed
    model_config.set("relayx:forced", {"vision": True})
    assert vision_probe.maybe_probe(_FakeProvider(), "relayx:forced") is False
    # a cloud model judged non-vision: exactly one probe fires; once the worker lands
    # the verdict, every later call reads the cache instead of probing again
    provider = _FakeProvider()
    assert vision_probe.maybe_probe(provider, "relayx:unknown-model") is True
    deadline = time.time() + 5
    while vision_probe.probe_result("relayx:unknown-model") is None and time.time() < deadline:
        time.sleep(0.01)
    assert vision_probe.probe_result("relayx:unknown-model") is True
    assert vision_probe.maybe_probe(provider, "relayx:unknown-model") is True  # verdict stands
    assert len(provider.calls) == 1
    # a transient failure records nothing; the retry gate suppresses re-probes for
    # _RETRY_INTERVAL (a 429 must not become a probe storm)
    flaky = _FakeProvider(raise_for="Error code: 429 - slow down")
    assert vision_probe.maybe_probe(flaky, "relayx:gated") is True
    assert vision_probe.maybe_probe(flaky, "relayx:gated") is False


def test_worker_records_acceptance_and_rejection():
    # 200 → vision=True
    ok = _FakeProvider()
    vision_probe._probe_worker(ok, "relayx:accepted")
    assert vision_probe.probe_result("relayx:accepted") is True
    messages = _probe_messages(ok)
    assert any(
        isinstance(p, dict) and p.get("type") == "image_url" for p in messages[0]["content"]
    )
    # an image-naming rejection → vision=False
    rejected = _FakeProvider(raise_for="Error code: 400 - this model does not support image input")
    vision_probe._probe_worker(rejected, "relayx:rejected")
    assert vision_probe.probe_result("relayx:rejected") is False
    # a transient error records nothing and can retry after the gate
    flaky = _FakeProvider(raise_for="Error code: 429 - slow down")
    vision_probe._probe_worker(flaky, "relayx:flaky")
    assert vision_probe.probe_result("relayx:flaky") is None
