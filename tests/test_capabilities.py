"""Unit tests for providers/capabilities.py — per-model capability heuristics.

Regression coverage for the relay-vision fix (2026-12-10): bare claude/gemini ids and
compat-vendor vision variants previously fell through to the conservative default
(vision=False), and the engine replaced image attachments with a placeholder — the
model received "[image attachment …]" and reported it could not read images.
"""

import pytest

from coworker.providers.capabilities import capabilities_for


class TestRelayBareVisionModels:
    """Bare model ids served through OpenAI-compatible relays must keep vision."""

    @pytest.mark.parametrize(
        "model",
        [
            "claude-sonnet-4-5",
            "claude-opus-4-6",
            "gemini-2.5-pro",
            "gemini-3-flash",
        ],
    )
    def test_bare_claude_gemini_have_vision(self, model: str) -> None:
        caps = capabilities_for(model)
        assert caps.vision is True
        assert caps.tools is True
        assert caps.streaming is True

    def test_bare_claude_has_pdf(self) -> None:
        assert capabilities_for("claude-sonnet-4-5").pdf is True

    def test_prefixed_claude_keeps_native_path(self) -> None:
        caps = capabilities_for("anthropic:claude-sonnet-4-6")
        assert caps.vision is True

    def test_relay_prefixed_claude_via_custom_provider(self) -> None:
        # e.g. a relay profile named "deepseek" serving a claude model.
        caps = capabilities_for("deepseek:claude-sonnet-4-5")
        assert caps.vision is True


class TestCompatVendorVisionVariants:
    """Explicit vision variants of compat vendors are detected by name."""

    @pytest.mark.parametrize(
        "model",
        [
            "qwen2.5-vl-72b-instruct",
            "kimi-vl-a3b",
            "glm-4v",
            "glm-4.5v",
        ],
    )
    def test_vision_variants_have_vision(self, model: str) -> None:
        assert capabilities_for(model).vision is True

    @pytest.mark.parametrize(
        "model",
        [
            "deepseek-chat",
            "deepseek-reasoner",
            "qwen-max",
            "glm-4.6",
            "kimi-k2",
        ],
    )
    def test_text_flagships_stay_conservative(self, model: str) -> None:
        # Upstream decision: unknown/unevidenced vision stays off until probed.
        assert capabilities_for(model).vision is False


class TestExistingHeuristicsUnchanged:
    """Guard the pre-existing rows so the fix does not regress them."""

    def test_gpt4_still_vision(self) -> None:
        caps = capabilities_for("gpt-4o")
        assert (caps.vision, caps.tools, caps.pdf, caps.parallel_tool_calls) == (
            True,
            True,
            True,
            True,
        )

    def test_unknown_model_conservative(self) -> None:
        caps = capabilities_for("totally-unknown-model-x")
        assert caps.vision is False
        assert caps.tools is True

    def test_ollama_vision_naming(self) -> None:
        assert capabilities_for("ollama:qwen2.5vl:7b").vision is False  # "vl" needs the dash
        assert capabilities_for("ollama:llava:13b").vision is True

    def test_ollama_text_model(self) -> None:
        caps = capabilities_for("ollama:qwen3-coder:30b")
        assert caps.vision is False
        assert caps.tools is True


class TestUserOverrides:
    """P1: saved per-model capability overrides win over matrix and heuristics."""

    def test_vision_override_forces_vision_on(self, tmp_path) -> None:
        from coworker.model_config import set as set_model_config

        set_model_config("totally-unknown-model-x", {"vision": True})
        caps = capabilities_for("totally-unknown-model-x")
        assert caps.vision is True
        # Unset capabilities keep their detected values.
        assert caps.tools is True
        assert caps.pdf is False

    def test_vision_override_forces_vision_off(self, tmp_path) -> None:
        from coworker.model_config import set as set_model_config

        set_model_config("claude-sonnet-4-5", {"vision": False})
        assert capabilities_for("claude-sonnet-4-5").vision is False

    def test_override_on_bare_key_matches_prefixed_model(self, tmp_path) -> None:
        from coworker.model_config import set as set_model_config

        # Saved under the bare name; looked up through the provider-qualified id.
        set_model_config("claude-haiku-4", {"vision": False})
        assert capabilities_for("deepseek:claude-haiku-4").vision is False

    def test_override_on_prefixed_key_matches_bare_model(self, tmp_path) -> None:
        from coworker.model_config import set as set_model_config

        set_model_config("deepseek:claude-haiku-4", {"pdf": True})
        caps = capabilities_for("claude-haiku-4")
        assert caps.pdf is True

    def test_override_wins_over_the_matrix(self, tmp_path) -> None:
        from coworker.model_config import set as set_model_config

        model = "ollama:qwen3-coder:30b"  # matrix/heuristic answer: tools=True
        set_model_config(model, {"tools": False})
        assert capabilities_for(model).tools is False

    def test_override_wins_over_the_vision_probe(self, tmp_path, monkeypatch) -> None:
        # Priority contract (P1): user saved > probe verdict > matrix > heuristic.
        from coworker.model_config import set as set_model_config
        from coworker.providers import vision_probe

        monkeypatch.setattr(
            vision_probe, "_cache", {"relay-only-model-z": True}
        )
        set_model_config("relay-only-model-z", {"vision": False})
        assert capabilities_for("relay-only-model-z").vision is False

    def test_invalid_override_key_is_rejected(self, tmp_path) -> None:
        from coworker.model_config import clean

        record, error = clean({"vision": True, "bogus_key": 1})
        assert error is not None
        assert "unknown setting" in error
        assert record == {}
