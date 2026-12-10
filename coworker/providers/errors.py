"""Friendly translation of model access + quota failures.

The picker now defaults to brand-new flagships (GPT-5.6 Sol, Claude Fable 5), and not every
account can use them: OpenAI is still rolling GPT-5.6 out per-organization, and both vendors
reject calls once quota/credits run out. Those failures arrive as terse SDK exceptions
wrapping JSON error bodies; this maps the well-known shapes to one actionable sentence.
Anything unrecognized returns None and the caller surfaces the raw error unchanged.

Matching is on the error BODY text (error codes/types), not just HTTP status — a 404 also
means "wrong base_url" and a 429 also means "slow down", and neither of those should be
dressed up as an access problem.
"""

from __future__ import annotations

from typing import Optional

# Error-body markers, verbatim from the vendors' error codes/messages:
# OpenAI: {"error": {"code": "model_not_found", "message": "The model `X` does not exist or
#   you do not have access to it."}} (404/403) and {"code": "insufficient_quota"} (429).
# Anthropic: {"type": "not_found_error", "message": "model: X"} (404),
#   {"type": "permission_error"} (403), and "credit balance is too low" (400).
_NO_ACCESS = (
    "model_not_found",
    "does not exist or you do not have access",
    "does not have access to model",
    "permission_error",
    "permission denied",
)
_NO_QUOTA = (
    "insufficient_quota",
    "exceeded your current quota",
    "credit balance is too low",
    "billing hard limit",
)

# Relay-channel (new-api / one-api 中转站) error bodies, P2 2026-12-10: the GUI's
# target users read Chinese, and these bodies are distinctly the relay's own (not a
# vendor's) — so the actionable sentence goes out in Chinese, with the raw body kept
# on the error payload's `raw` field as usual. Matched case-insensitively on body
# text; checked BEFORE the vendor tables so a relay's "insufficient user quota" reads
# as the channel's balance, not OpenAI's quota copy.
#   402: {"error":{"message":"当前令牌额度已用尽"...}} / "insufficient user quota"
#   429: "请求过于频繁" / "当前分组上游负载已饱和" / rate_limit_error
#   404/503: "无可用渠道" / "该模型不存在" / "当前分组 … 下对于模型 … 无可用渠道"
#   401/403: "无效的令牌" / "令牌验证失败" / "令牌状态不可用"
_CHANNEL: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("余额不足", "额度已用尽", "insufficient user quota", "欠费", "account balance"),
        "中转站账户余额不足（{model}）——请到中转站后台充值，或换用其他模型/渠道。",
    ),
    (
        (
            "请求过于频繁",
            "负载已饱和",
            "请求频率超限",
            "rate limit exceeded",
            "too many requests",
        ),
        "中转站限流或上游负载饱和（{model}）——请稍等几秒重试，或降低请求频率、更换渠道分组。",
    ),
    (
        ("无可用渠道", "模型不存在", "无可用渠道能够提供", "channel not available", "no available channel"),
        "中转站没有可用渠道服务 {model} ——可能未上架、已下线，或当前分组无权限；请确认模型名（在设置里点击该渠道可刷新模型列表），或联系中转站开通。",
    ),
    (
        ("无效的令牌", "令牌验证失败", "令牌状态不可用", "无效的token", "invalid api key", "invalid token", "access denied"),
        "中转站 API Key 无效或已被禁用——请在 设置 ▸ 模型 里核对该渠道的密钥。",
    ),
)


def _channel_error(model: str, text: str) -> Optional[str]:
    """The relay-channel sentence when the body reads as new-api/one-api output."""
    for markers, template in _CHANNEL:
        if any(marker in text for marker in markers):
            return template.format(model=model)
    return None


def friendly_model_error(model: str, exc: Exception) -> Optional[str]:
    """One actionable sentence for "your account can't use this model" failures, or None."""
    text = str(exc).lower()
    channel = _channel_error(model, text)
    if channel:
        return channel
    no_access = (
        f"Your account doesn't have access to {model} — new models can roll out "
        "gradually or require a plan upgrade. Pick a different model, or check "
        "the provider's console for availability."
    )
    if any(marker in text for marker in _NO_QUOTA):
        return (
            f"Your account is out of quota for {model} — add credits or raise the limit "
            "in the provider's billing console, or pick a different model."
        )
    if any(marker in text for marker in _NO_ACCESS):
        return no_access
    # Anthropic's 404 body is just "model: <id>" under type not_found_error; require both
    # halves so unrelated 404s (bad base_url, deleted resource) keep their raw message.
    if "not_found_error" in text and f"model: {model.split(':')[-1].lower()}" in text:
        return no_access
    return None
