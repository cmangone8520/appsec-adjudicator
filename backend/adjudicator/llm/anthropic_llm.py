"""Claude through the official Anthropic SDK: the Claude API, Amazon Bedrock (Mantle), Google Vertex AI and
Microsoft Foundry share one conversation implementation."""

from __future__ import annotations

import anthropic

from .base import Conversation, LLMError, Provider, Reply, ToolCall, ToolSpec, Usage, redact

# Models that accept server-side refusal fallbacks (Claude API only).
FALLBACK_MODELS = ("claude-fable-5-2", "claude-fable-5-1", "claude-opus-5-5", "claude-opus-5", "claude-sonnet-5-5",
                   "claude-mythos-5-2", "claude-mythos-5-1")
FALLBACK_BETA = "server-side-fallback-2026-07-01"
MAX_TOKENS = 16000


class _Gateway(anthropic.AsyncAnthropic):
    """An Anthropic-compatible endpoint (a gateway, proxy or in-house service). It sends only the auth header it's
    given: never ANTHROPIC_API_KEY or ANTHROPIC_AUTH_TOKEN, which the SDK would otherwise read from the environment."""

    def __init__(self, *, auth: dict[str, str], **kwargs):
        self._gateway_auth = auth
        super().__init__(api_key="unused", **kwargs)  # an explicit (unsent) key: the SDK then reads no env vars

    @property
    def auth_headers(self) -> dict[str, str]:
        return dict(self._gateway_auth)

    def _validate_headers(self, headers, custom_headers) -> None:  # a keyless endpoint is allowed
        return None


class AnthropicProvider(Provider):
    family = "anthropic"

    def __init__(self, profile: dict, settings):
        super().__init__(profile)
        platform = profile["provider"]
        self.first_party = platform == "anthropic"
        try:
            if platform == "anthropic":
                own = self.key(settings)
                # Without its own key: ANTHROPIC_API_KEY, ANTHROPIC_AUTH_TOKEN or an `ant auth login` profile.
                self.client = (anthropic.AsyncAnthropic(api_key=own, max_retries=3) if own
                               else anthropic.AsyncAnthropic(max_retries=3))
            elif platform == "anthropic-compatible":
                base_url = (self.options.get("base_url") or "").strip()
                if not base_url.lower().startswith(("http://", "https://")):
                    raise LLMError("This model needs a base URL, for example https://llm-gateway.example.com")
                key = self.key(settings)
                header = (self.options.get("auth_header") or "x-api-key").strip()
                auth = {} if not key else ({"Authorization": f"Bearer {key}"} if header.lower() == "authorization"
                                           else {header: key})
                headers, query = self.http_extras()
                self.client = _Gateway(auth=auth, base_url=base_url, max_retries=3,
                                       default_headers=headers or None, default_query=query or None)
            elif platform == "anthropic-bedrock":
                self.client = anthropic.AsyncAnthropicBedrockMantle(
                    aws_region=self.options.get("region") or settings.get("AWS_REGION") or None, max_retries=3)
            elif platform == "anthropic-vertex":
                self.client = anthropic.AsyncAnthropicVertex(
                    project_id=self.options.get("project") or settings.get("GOOGLE_CLOUD_PROJECT") or None,
                    region=self.options.get("region") or settings.get("CLOUD_ML_REGION") or "global", max_retries=3)
            elif platform == "anthropic-foundry":
                self.client = anthropic.AsyncAnthropicFoundry(
                    api_key=self.key(settings, "ANTHROPIC_FOUNDRY_API_KEY") or None,
                    resource=self.options.get("resource") or settings.get("ANTHROPIC_FOUNDRY_RESOURCE") or None,
                    max_retries=3)
            else:
                raise LLMError(f"Unknown Claude platform {platform}")
        except anthropic.AnthropicError as e:
            raise LLMError(f"Claude isn't set up: {redact(e)}") from None
        # Thinking and effort: on by default; an empty effort turns both off for models without them.
        self.effort = self.options.get("effort", "high")

    def conversation(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation:
        return AnthropicConversation(self, system, user, tools)


class AnthropicConversation(Conversation):
    def __init__(self, provider: AnthropicProvider, system: str, user: str, tools: list[ToolSpec]):
        self.p = provider
        self.system = [{"type": "text", "text": system, "cache_control": {"type": "ephemeral"}}]
        self.tools = [{"name": t.name, "description": t.description, "input_schema": t.parameters, "strict": True}
                      for t in tools]
        self.messages: list[dict] = [{"role": "user", "content": user}]

    async def send(self) -> Reply:
        p = self.p
        kwargs: dict = {"model": p.model, "max_tokens": MAX_TOKENS, "system": self.system, "tools": self.tools,
                            "messages": self.messages, "cache_control": {"type": "ephemeral"}}
        if p.effort:
            kwargs["thinking"] = {"type": "adaptive"}
            kwargs["output_config"] = {"effort": p.effort}
        try:
            if p.first_party and p.model.startswith(FALLBACK_MODELS):
                # If a safety classifier declines, the API retries on a suitable model in the same call.
                resp = await p.client.beta.messages.create(**kwargs, betas=[FALLBACK_BETA], fallbacks="default")
            else:
                resp = await p.client.messages.create(**kwargs)
        except anthropic.AuthenticationError:
            raise LLMError("Anthropic rejected the credentials. Set ANTHROPIC_API_KEY in .env, or run "
                           "`ant auth login`.") from None
        except anthropic.PermissionDeniedError as e:
            raise LLMError(f"Anthropic refused access to {p.model}: {redact(e.message)}") from None
        except anthropic.NotFoundError:
            raise LLMError(f"Anthropic doesn't recognise the model '{p.model}'") from None
        except anthropic.RateLimitError:
            raise LLMError("Anthropic rate limit reached, even after retries. Try again later.") from None
        except anthropic.BadRequestError as e:
            raise LLMError(f"Anthropic rejected the request: {redact(e.message)}") from None
        except anthropic.APIStatusError as e:
            raise LLMError(f"Anthropic error {e.status_code}: {redact(e.message)}") from None
        except anthropic.APIConnectionError:
            raise LLMError("Couldn't reach Anthropic. Check the network connection.") from None
        except anthropic.AnthropicError as e:  # e.g. no credentials found
            raise LLMError(f"Claude isn't set up: {redact(e)}") from None

        # Append the full content unchanged: thinking blocks must be sent back exactly as received.
        self.messages.append({"role": "assistant", "content": resp.content})
        u = resp.usage
        usage = Usage(u.input_tokens or 0, u.output_tokens or 0, getattr(u, "cache_read_input_tokens", 0) or 0)
        note = ""
        for block in resp.content:
            if block.type == "fallback":
                note = f"{block.from_.model} declined; {block.to.model} answered instead"
        if resp.stop_reason == "refusal":
            details = getattr(resp, "stop_details", None)
            explanation = getattr(details, "explanation", "") or getattr(details, "category", "") or ""
            return Reply("refusal", usage=usage, note=str(explanation or ""))
        calls = [ToolCall(b.id, b.name, dict(b.input) if isinstance(b.input, dict) else {})
                 for b in resp.content if b.type == "tool_use"]
        text = "\n".join(b.text for b in resp.content if b.type == "text")
        stop = "tool" if calls else "length" if resp.stop_reason == "max_tokens" else "end"
        return Reply(stop, calls, text, usage, note)

    def add_tool_results(self, results: list[tuple[ToolCall, str, bool]]) -> None:
        self.messages.append({"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": c.id, "content": out, "is_error": err} for c, out, err in results]})

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})
