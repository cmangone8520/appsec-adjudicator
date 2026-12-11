"""Model providers. `build` turns a saved model profile into a provider."""

from __future__ import annotations

from .base import Declined, LLMError, Provider, ToolSpec, redact, run_loop  # noqa: F401

PROVIDERS = {
    "anthropic": "Claude API (Anthropic)",
    "anthropic-bedrock": "Claude on Amazon Bedrock",
    "anthropic-vertex": "Claude on Google Vertex AI",
    "anthropic-foundry": "Claude on Microsoft Foundry",
    "openai": "OpenAI",
    "openai-compatible": "Any OpenAI-compatible API (other vendors, gateways, local or in-house servers)",
    "anthropic-compatible": "Any Anthropic-compatible API (gateways, proxies, in-house services)",
    "gemini": "Google Gemini",
    "mock": "Mock model (tests and demos)",
}


# Who made a model, guessed from its name, for endpoints that serve other vendors' models (gateways, OpenRouter).
_MAKERS = (("claude", "anthropic"), ("gpt-", "openai"), ("o1", "openai"), ("o3", "openai"), ("o4", "openai"),
           ("gemini", "google"), ("gemma", "google"), ("llama", "meta"), ("mistral", "mistral"),
           ("mixtral", "mistral"), ("codestral", "mistral"), ("devstral", "mistral"), ("qwen", "alibaba"),
           ("deepseek", "deepseek"), ("grok", "xai"), ("command", "cohere"), ("phi-", "microsoft"),
           ("kimi", "moonshot"), ("glm", "zhipu"))


def family_of(profile: dict) -> str:
    """The vendor family, so the app can warn when champion and challenger may share blind spots."""
    p = profile["provider"]
    if p in ("openai-compatible", "anthropic-compatible"):
        vendor = ((profile.get("options") or {}).get("vendor") or "").strip().lower()
        if vendor:
            return vendor
        name = profile["model"].lower().split("/")[-1]
        for prefix, maker in _MAKERS:
            if name.startswith(prefix):
                return maker
        return "local:" + name.split(":")[0]
    if p.startswith("anthropic"):
        return "anthropic"
    if p == "openai":
        return "openai"
    if p == "gemini":
        return "google"
    if p == "mock":
        return "mock:" + (profile.get("options") or {}).get("persona", "careful")
    return "local:" + profile["model"].split(":")[0].split("/")[-1].lower()


def build(profile: dict, settings) -> Provider:
    p = profile["provider"]
    if p.startswith("anthropic"):
        from .anthropic_llm import AnthropicProvider
        return AnthropicProvider(profile, settings)
    if p in ("openai", "openai-compatible"):
        from .openai_llm import OpenAIProvider
        return OpenAIProvider(profile, settings)
    if p == "gemini":
        from .gemini_llm import GeminiProvider
        return GeminiProvider(profile, settings)
    if p == "mock":
        if not settings.enable_mock:
            raise LLMError("Mock models are off. Set ENABLE_MOCK_MODELS=1 in .env to use them.")
        from .mock_llm import MockProvider
        return MockProvider(profile, settings)
    raise LLMError(f"Unknown provider '{p}'")


def credentials_status(settings) -> dict[str, bool]:
    """Which providers have credentials configured (never the values)."""
    import os
    from pathlib import Path
    ant_profile = Path(os.path.expanduser("~/.config/anthropic")).exists()
    return {
        "anthropic": bool(settings.secret("ANTHROPIC_API_KEY") or settings.secret("ANTHROPIC_AUTH_TOKEN")
                          or ant_profile),
        "anthropic-bedrock": bool(settings.get("AWS_REGION")),
        "anthropic-vertex": bool(settings.get("GOOGLE_CLOUD_PROJECT")),
        "anthropic-foundry": bool(settings.secret("ANTHROPIC_FOUNDRY_API_KEY")),
        "openai": bool(settings.secret("OPENAI_API_KEY")),
        "openai-compatible": True,
        "anthropic-compatible": True,
        "gemini": bool(settings.secret("GEMINI_API_KEY")),
        "mock": settings.enable_mock,
    }
