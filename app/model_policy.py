"""Server-owned, model-specific reasoning protocols (Router 2.4).

Profiles describe API compatibility, not vendor benchmarks. Unknown model IDs
use provider defaults rather than guesses. The administrator may select a
documented protocol on a new model, verify it, and only then activate it.
"""
from types import SimpleNamespace

PROFILE_LABELS = {
    "auto": "Automaticky podle modelu",
    "provider_default": "Výchozí nastavení poskytovatele",
    "openai_optional": "OpenAI – none / low / medium / high",
    "openai_required": "OpenAI – low / medium / high (povinné)",
    "deepseek": "DeepSeek – thinking + effort",
    "gemini_minimal": "Gemini – minimal / low / medium / high",
    "gemini_low": "Gemini – low / medium / high",
    "anthropic_budget": "Claude – rozpočet thinking tokenů",
    "anthropic_adaptive": "Claude – adaptivní effort",
}
PROFILES_BY_PROVIDER = {
    "openai": ("openai_optional", "openai_required"),
    "deepseek": ("deepseek",),
    "gemini": ("gemini_minimal", "gemini_low"),
    "anthropic": ("anthropic_budget", "anthropic_adaptive"),
    "mock": (),
}

# Exact IDs (and documented versioned Claude 4.5 IDs). Do not infer access
# from a name or send an OpenAI option to a different API.
KNOWN_PROFILES = {
    "openai": {
        "gpt-5.6-luna": "openai_optional",
        "gpt-6-luna": "openai_optional",
        "gpt-6.1-terra": "openai_optional",
        "gpt-6.2-sol": "openai_required",
        "gpt-6-astra": "openai_required",
        "gpt-6.2-astra": "openai_required",
        "gpt-6.3-astra": "openai_required",
    },
    "deepseek": {"deepseek-flash": "deepseek", "deepseek-v4-pro": "deepseek"},
    "gemini": {
        "gemini-3.5-flash-lite": "gemini_minimal",
        "gemini-3.6-flash": "gemini_minimal",
        "gemini-3.1-flash-lite": "gemini_minimal",
        "gemini-3.8-flash": "gemini_low",
        "gemini-4-carbon": "gemini_low",
        "gemini-4-neon": "gemini_low",
        "gemini-4-hydrogen": "gemini_low",
    },
    "anthropic": {
        "claude-sonnet-4-5": "anthropic_budget",
        "claude-sonnet-4-5-20250929": "anthropic_budget",
        "claude-haiku-4-5": "anthropic_budget",
        "claude-haiku-4-5-20251001": "anthropic_budget",
        "claude-sonnet-5-5": "anthropic_adaptive",
        "claude-haiku-5-5": "anthropic_adaptive",
        "claude-opus-5-5": "anthropic_adaptive",
        "claude-fable-5-2": "anthropic_adaptive",
    },
}

# Optional operator presets, never an automatic production migration. Base
# standard short-context USD / 1M tokens in published model docs 2026-12-17.
MODEL_PRESETS = [
    dict(provider="openai", model_name="gpt-6-luna", quality=3, input_price=0.10, output_price=0.50,
         capabilities="text,general,chat,marketing,seo", label="GPT-6 Luna · úsporný"),
    dict(provider="openai", model_name="gpt-6.1-terra", quality=4, input_price=1.00, output_price=5.00,
         capabilities="text,general,chat,analysis,marketing,seo,coding", label="GPT-6.1 Terra · vyvážený"),
    dict(provider="openai", model_name="gpt-6.2-sol", quality=5, input_price=2.00, output_price=10.00,
         capabilities="text,general,chat,analysis,marketing,seo,coding", label="GPT-6.2 Sol · pokročilý"),
    dict(provider="openai", model_name="gpt-6.3-astra", quality=5, input_price=8.00, output_price=40.00,
         capabilities="text,general,chat,analysis,coding", label="GPT-6.3 Astra · náročný"),
    dict(provider="anthropic", model_name="claude-sonnet-5-5", quality=5, input_price=2.00, output_price=10.00,
         capabilities="text,general,chat,analysis,marketing,seo,coding", label="Claude Sonnet 5.5 · alternativa"),
    dict(provider="anthropic", model_name="claude-opus-5-5", quality=5, input_price=4.00, output_price=20.00,
         capabilities="text,general,chat,analysis,coding", label="Claude Opus 5.5 · náročný"),
]


def effective_reasoning_profile(provider, model, configured="auto"):
    configured = configured or "auto"
    if configured == "auto":
        return KNOWN_PROFILES.get(provider, {}).get(model, "provider_default")
    if configured in PROFILES_BY_PROVIDER.get(provider, ()):
        return configured
    return "provider_default"


def reasoning_plan(route, execution, max_tokens, structured=False):
    """Choose one supported effort, within the caller's existing token limit.

    The token limit is never increased: reasoning and answer share it. Small
    limits and structured outputs favour preserving room for the visible result.
    The effort is guidance, not a guarantee of how many reasoning tokens are used.
    """
    profile = effective_reasoning_profile(route.provider, route.model_name,
                                          getattr(route, "reasoning_profile", None))
    mode = execution.get("mode", "economy")
    complexity = execution.get("complexity", 1)
    if mode == "economy":
        effort = "low" if complexity >= 4 and max_tokens >= 1800 else "none"
    elif mode == "balanced":
        effort = "medium" if complexity >= 4 else "low" if complexity >= 2 else "none"
    else:
        effort = "high" if complexity >= 3 else "medium"
    desired = effort
    if max_tokens < 800 or (structured and max_tokens < 1400):
        effort = "none"
    elif max_tokens < 1800 and effort in ("medium", "high"):
        effort = "low"
    elif max_tokens < 4000 and effort == "high":
        effort = "medium"
    if profile == "provider_default":
        effort = "default"
    elif profile in ("openai_required", "gemini_low", "anthropic_adaptive") and effort == "none":
        effort = "low"
    elif profile == "gemini_minimal" and effort == "none":
        effort = "minimal"
    elif profile == "deepseek" and effort == "medium":
        effort = "low"
    elif profile == "anthropic_budget" and (max_tokens < 2048 or effort == "none"):
        effort = "none"
    plan = {"profile": profile, "effort": effort, "requested_effort": desired,
            "token_limit": max_tokens}
    if profile == "anthropic_budget" and effort != "none":
        target = {"low": 1024, "medium": 2048, "high": 4096}[effort]
        plan["thinking_budget"] = max(1024, min(target, max_tokens // 2, max_tokens - 1))
    return plan


def provider_reasoning_params(provider, model, context, max_tokens):
    # Direct internal callers (e.g. private News) retain a cheap default.
    # Engine replaces the reserved plan on every actual attempt.
    plan = context.get("_engine_reasoning_plan")
    if not isinstance(plan, dict):
        plan = reasoning_plan(SimpleNamespace(provider=provider, model_name=model,
                           reasoning_profile="auto"), {"mode": "economy", "complexity": 1}, max_tokens)
    profile, effort = plan.get("profile"), plan.get("effort")
    if profile not in PROFILES_BY_PROVIDER.get(provider, ()):
        return {}
    if profile in ("openai_optional", "openai_required"):
        choices = {"low", "medium", "high"} | ({"none"} if profile == "openai_optional" else set())
        return {"reasoning_effort": effort} if effort in choices else {}
    if profile == "deepseek":
        if effort == "none":
            return {"thinking": {"type": "disabled"}}
        if effort in ("low", "high"):
            return {"thinking": {"type": "enabled"}, "reasoning_effort": effort}
    if profile in ("gemini_minimal", "gemini_low"):
        choices = {"low", "medium", "high"} | ({"minimal"} if profile == "gemini_minimal" else set())
        if effort in choices:
            return {"thinkingConfig": {"thinkingLevel": effort.upper()}}
    if profile == "anthropic_adaptive" and effort in ("low", "medium", "high"):
        # New Claude models have adaptive thinking on by default.
        return {"output_config": {"effort": effort}}
    if profile == "anthropic_budget" and effort in ("low", "medium", "high"):
        budget = plan.get("thinking_budget")
        if isinstance(budget, int) and 1024 <= budget < max_tokens:
            return {"thinking": {"type": "enabled", "budget_tokens": budget}}
    return {}
