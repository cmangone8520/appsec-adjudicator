"""Google Gemini through the official google-genai SDK, with function calling."""

from __future__ import annotations

from google import genai
from google.genai import errors as genai_errors
from google.genai import types

from .base import Conversation, LLMError, Provider, Reply, ToolCall, ToolSpec, Usage, redact

MAX_TOKENS = 16000
REFUSALS = {"SAFETY", "RECITATION", "BLOCKLIST", "PROHIBITED_CONTENT", "SPII"}


class GeminiProvider(Provider):
    family = "google"

    def __init__(self, profile: dict, settings):
        super().__init__(profile)
        key = self.key(settings, "GEMINI_API_KEY")
        if not key:
            raise LLMError("Gemini isn't set up: add GEMINI_API_KEY to .env and restart, or give this model its own "
                           "key")
        self.client = genai.Client(api_key=key)
        self.effort = self.options.get("effort", "high")

    def conversation(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation:
        return GeminiConversation(self, system, user, tools)


class GeminiConversation(Conversation):
    def __init__(self, provider: GeminiProvider, system: str, user: str, tools: list[ToolSpec]):
        self.p = provider
        config = {
            "system_instruction": system,
            "tools": [types.Tool(function_declarations=[
                types.FunctionDeclaration(name=t.name, description=t.description, parameters_json_schema=t.parameters)
                for t in tools])],
            "automatic_function_calling": types.AutomaticFunctionCallingConfig(disable=True),
            "max_output_tokens": MAX_TOKENS,
        }
        if provider.effort:
            level = {"minimal": "MINIMAL", "low": "LOW", "medium": "MEDIUM", "high": "HIGH", "xhigh": "XHIGH",
                     "max": "XHIGH"}.get(provider.effort.lower(), "HIGH")
            config["thinking_config"] = types.ThinkingConfig(thinking_level=level)
        self.config = types.GenerateContentConfig(**config)
        self.contents: list[types.Content] = [types.Content(role="user", parts=[types.Part(text=user)])]

    async def send(self) -> Reply:
        p = self.p
        try:
            resp = await p.client.aio.models.generate_content(model=p.model, contents=self.contents,
                                                              config=self.config)
        except genai_errors.ClientError as e:
            if e.code in (401, 403):
                raise LLMError("Google rejected the API key. Check GEMINI_API_KEY in .env.") from None
            if e.code == 404:
                raise LLMError(f"Google doesn't recognise the model '{p.model}'") from None
            if e.code == 429:
                raise LLMError("Gemini rate limit or quota reached. Try again later.") from None
            raise LLMError(f"Gemini rejected the request: {redact(e.message)}") from None
        except genai_errors.APIError as e:
            raise LLMError(f"Gemini error {e.code}: {redact(e.message)}") from None
        except OSError:
            raise LLMError("Couldn't reach Gemini. Check the network connection.") from None
        m = resp.usage_metadata
        usage = Usage(getattr(m, "prompt_token_count", 0) or 0,
                      (getattr(m, "candidates_token_count", 0) or 0) + (getattr(m, "thoughts_token_count", 0) or 0),
                      getattr(m, "cached_content_token_count", 0) or 0) if m else Usage()
        cand = resp.candidates[0] if resp.candidates else None
        reason = str(getattr(getattr(cand, "finish_reason", None), "name", "") or "")
        if cand is None or cand.content is None:
            block = getattr(getattr(resp, "prompt_feedback", None), "block_reason", None)
            if block or reason in REFUSALS:
                return Reply("refusal", usage=usage, note=str(getattr(block, "name", block) or reason))
            raise LLMError(f"Gemini returned no answer ({reason or 'no reason given'})")
        # Appending the model's own Content keeps its thought signatures, which later turns need.
        self.contents.append(cand.content)
        if reason in REFUSALS:
            return Reply("refusal", usage=usage, note=reason)
        calls, texts = [], []
        for i, part in enumerate(cand.content.parts or []):
            if part.function_call:
                fc = part.function_call
                calls.append(ToolCall(fc.id or f"call_{len(self.contents)}_{i}", fc.name or "", dict(fc.args or {})))
            elif part.text and not part.thought:
                texts.append(part.text)
        stop = "tool" if calls else "length" if reason == "MAX_TOKENS" else "end"
        return Reply(stop, calls, "\n".join(texts), usage)

    def add_tool_results(self, results: list[tuple[ToolCall, str, bool]]) -> None:
        self.contents.append(types.Content(role="user", parts=[
            types.Part.from_function_response(name=c.name, response={"error" if err else "result": out},
                                              id=c.id if not c.id.startswith("call_") else None)
            for c, out, err in results]))

    def add_user(self, text: str) -> None:
        self.contents.append(types.Content(role="user", parts=[types.Part(text=text)]))
