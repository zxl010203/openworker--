"""Per-model capability probe.

Resolution order (highest wins):
1. User overrides saved per model in `model_config.json` (`vision` / `tools` / `pdf`
   boolean keys — the Settings dialog writes them; lets a user force the right answer
   for relay-served models whose names defeat every heuristic).
2. The one-shot vision probe's verdict (providers/vision_probe.py): what the endpoint
   itself answered when sent a 1×1 px test image.
3. The curated matrix (exact full-id match).
4. Name heuristics (see `_heuristic_capabilities`).

Accepts either bare model names (`gpt-5.5`) or provider-qualified ones
(`openai:gpt-5.5`). Overrides are looked up under both the id as given and its
bare form, so `deepseek:claude-sonnet-4-5` finds a record saved for either key.
"""

from __future__ import annotations

from dataclasses import replace

from .base import ModelCapabilities


def _user_overrides(model: str) -> dict[str, bool]:
    """Capability booleans the user saved for this model (empty dict when none)."""
    from ..model_config import get as saved_model_config

    candidates = [model]
    if ":" in model:
        candidates.append(model.split(":", 1)[-1])
    for key in candidates:
        record = saved_model_config(key)
        overrides = {
            name: bool(record[name]) for name in ("vision", "tools", "pdf") if name in record
        }
        if overrides:
            return overrides
    return {}


def capabilities_for(model: str) -> ModelCapabilities:
    # Curated models answer from the matrix (exact full-id match — including reseller ids
    # like `together:zai-org/GLM-5.2`, whose names defeat the prefix heuristics below).
    # Custom user-added models fall through to the heuristics, at their own risk.
    from .matrix import entry_for

    entry = entry_for(model)
    caps = entry.caps if entry is not None else _heuristic_capabilities(model)

    # The one-shot vision probe's verdict (P2 2026-12-10) sits between the user's
    # explicit override and the guesses: an endpoint that accepted (or rejected) the
    # test image knows better than any name pattern.
    from .vision_probe import probe_result

    probed = probe_result(model)
    if probed is not None:
        caps = replace(caps, vision=probed)

    overrides = _user_overrides(model)
    if overrides:
        caps = replace(caps, **overrides)
    return caps


def _heuristic_capabilities(model: str) -> ModelCapabilities:
    provider = model.split(":", 1)[0].lower() if ":" in model else ""
    name = model.split(":", 1)[-1].lower()  # strip a provider prefix if present

    # Ollama (local) models vary widely and many fake/mishandle parallel tool calls — assume
    # tools work (we only point at tool-capable models) but stay conservative otherwise.
    # Vision is detected from common model naming conventions (-vl, vision, llava, etc.).
    if provider in ("ollama", "llamacpp", "vllm"):
        _vision_patterns = ("-vl", "vision", "llava", "bakllava", "cogvlm", "minicpm-v")
        has_vision = any(p in name for p in _vision_patterns)
        return ModelCapabilities(
            tools=True, vision=has_vision, parallel_tool_calls=False, streaming=True
        )

    # Cloud-account providers (custom-added ids; curated ones answered from the matrix).
    # The family segment decides: Claude keeps its native capabilities; everything else
    # stays conservative until probed (Converse tool calling works across families, but
    # parallel calls and vision vary per model).
    if provider in ("bedrock", "vertex"):
        if name.startswith(("claude/", "gemini/")):
            return ModelCapabilities(
                tools=True, vision=True, pdf=True, parallel_tool_calls=True, streaming=True
            )
        return ModelCapabilities(
            tools=True, vision=False, parallel_tool_calls=False, streaming=True
        )

    # Claude / Gemini (both native): tools + vision + parallel tool calls + streaming. The
    # engine executes parallel calls sequentially and each converter folds the results into
    # the single next user message — exactly what both APIs require.
    if provider in ("anthropic", "gemini"):
        return ModelCapabilities(
            tools=True, vision=True, pdf=True, parallel_tool_calls=True, streaming=True
        )

    # Modern OpenAI GPT models: tools + vision + parallel tool calls + streaming.
    if name.startswith(("gpt-5", "gpt-4")):
        return ModelCapabilities(
            tools=True, vision=True, pdf=True, parallel_tool_calls=True, streaming=True
        )

    # OpenAI reasoning models: tools yes, parallel tool calls constrained.
    if name.startswith(("o1", "o3", "o4")):
        return ModelCapabilities(
            tools=True, vision=False, parallel_tool_calls=False, streaming=True
        )

    # Claude / Gemini bare ids served through OpenAI-compatible endpoints (relays,
    # resellers, self-hosted proxies): native vision + tools + streaming. Without this,
    # the conservative default below marked them vision=False and the engine replaced
    # image attachments with a placeholder — the model received "[image attachment …]"
    # and reported it could not read images (observed on relay setups, 2026-12-10).
    if name.startswith(("claude", "gemini")):
        return ModelCapabilities(
            tools=True, vision=True, pdf=True, parallel_tool_calls=True, streaming=True
        )

    # OpenAI-compatible vendors (DeepSeek, Z AI/GLM, Kimi, MiniMax, Qwen, xAI/Grok, Mistral):
    # tool calling + streaming across their current lineups; vision left off until probed
    # per-model — EXCEPT explicit vision variants (-vl / vision / V-suffixed id chunks),
    # which are vision-first models and must not lose their images to the default.
    if name.startswith(
        ("deepseek", "glm", "kimi", "minimax", "qwen", "grok", "mistral", "magistral")
    ):
        _compat_vision_patterns = ("-vl", "vision", "-4v", "-4.5v", "-v.")
        has_vision = any(p in name for p in _compat_vision_patterns)
        return ModelCapabilities(
            tools=True, vision=has_vision, parallel_tool_calls=True, streaming=True
        )

    # Conservative default for unknown models.
    return ModelCapabilities(
        tools=True, vision=False, parallel_tool_calls=False, streaming=True
    )
