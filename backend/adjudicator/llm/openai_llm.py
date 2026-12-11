"""OpenAI through the Responses API, and any server with an OpenAI-compatible API: other vendors (Azure OpenAI,
Mistral, Groq, DeepSeek, xAI, OpenRouter...), local servers (Ollama, vLLM, LM Studio), AI gateways and in-house
endpoints. Those use Chat Completions, or the Responses API if the model's api_style says so.

OpenAI's current reasoning models accept function tools with reasoning effort only on the Responses API. Requests
use store=False, so OpenAI keeps no conversation state; reasoning is carried between turns in encrypted form."""

from __future__ import annotations

import json

import openai

from .base import Conversation, LLMError, Provider, Reply, ToolCall, ToolSpec, Usage, redact

MAX_TOKENS = 16000


class OpenAIProvider(Provider):
    def __init__(self, profile: dict, settings):
        super().__init__(profile)
        headers: dict[str, str] = {}
        query: dict[str, str] = {}
        auth_header = ""
        if profile["provider"] == "openai":
            self.family = "openai"
            key = self.key(settings, "OPENAI_API_KEY")
            if not key:
                raise LLMError("OpenAI isn't set up: add OPENAI_API_KEY to .env and restart, or give this model "
                               "its own key")
            # The key only ever goes to OpenAI (or the OPENAI_BASE_URL you set), never to a per-model address.
            base_url = settings.get("OPENAI_BASE_URL") or None
            self.strict = True
            self.responses = True
        else:
            base_url = (self.options.get("base_url") or "").strip()
            if not base_url.lower().startswith(("http://", "https://")):
                raise LLMError("This model needs a base URL, for example http://localhost:11434/v1")
            # Only this model's own key (or OPENAI_COMPATIBLE_API_KEY) is ever sent to this address.
            key = self.key(settings, "OPENAI_COMPATIBLE_API_KEY")
            self.family = ""  # set by family_of in the app; unused here
            self.strict = bool(self.options.get("strict", False))
            self.responses = self.options.get("api_style") == "responses"
            headers, query = self.http_extras()
            auth_header = (self.options.get("auth_header") or "").strip()
        self.request_headers: dict = {}
        common = {"base_url": base_url, "max_retries": 3, "timeout": 600,
                  "default_headers": headers or None, "default_query": query or None}
        if key and auth_header and auth_header.lower() != "authorization":
            # The key goes in the server's own header (Azure's api-key, a gateway's X-API-Key), and the SDK's
            # Authorization header is left out, so the key is sent once, where the server expects it.
            common["default_headers"] = {**headers, auth_header: key}
            self.client = openai.AsyncOpenAI(api_key="unused", **common)
            self.request_headers = {"Authorization": openai.Omit()}
        else:
            self.client = openai.AsyncOpenAI(api_key=key or "not-needed", **common)
        self.effort = self.options.get("effort", "high" if profile["provider"] == "openai" else "")

    def conversation(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation:
        if self.responses:
            return ResponsesConversation(self, system, user, tools)
        return OpenAIConversation(self, system, user, tools)


def _api_error(e: Exception, model: str) -> LLMError:
    if isinstance(e, openai.AuthenticationError):
        return LLMError("The model server rejected the API key. Check the model's key on the Models page, or "
                        "OPENAI_API_KEY / OPENAI_COMPATIBLE_API_KEY in .env.")
    if isinstance(e, openai.NotFoundError):
        return LLMError(f"The model server doesn't recognise the model '{model}'")
    if isinstance(e, openai.RateLimitError):
        return LLMError(f"Rate limit or quota reached: {redact(e.message)}")
    if isinstance(e, openai.BadRequestError):
        return LLMError(f"The model server rejected the request: {redact(e.message)}")
    if isinstance(e, openai.APIStatusError):
        return LLMError(f"Model server error {e.status_code}: {redact(e.message)}")
    return LLMError("Couldn't reach the model server. Check the network connection or base URL.")


def _parse_args(call_id: str, name: str, raw: str | None) -> ToolCall:
    try:
        args = json.loads(raw or "{}")
    except ValueError as e:
        return ToolCall(call_id, name, {}, f"invalid JSON ({e})")
    if not isinstance(args, dict):
        return ToolCall(call_id, name, {}, "input must be a JSON object")
    return ToolCall(call_id, name, args)


class ResponsesConversation(Conversation):
    """OpenAI's Responses API: the model's output items (reasoning, function calls, messages) go back unchanged."""

    def __init__(self, provider: OpenAIProvider, system: str, user: str, tools: list[ToolSpec]):
        self.p = provider
        self.system = system
        self.tools = [{"type": "function", "name": t.name, "description": t.description, "parameters": t.parameters,
                       "strict": provider.strict} for t in tools]
        self.input: list[dict] = [{"role": "user", "content": user}]

    async def send(self) -> Reply:
        p = self.p
        kwargs: dict = {"model": p.model, "instructions": self.system, "input": self.input, "tools": self.tools,
                        "max_output_tokens": MAX_TOKENS, "store": False}
        if p.effort:
            kwargs["reasoning"] = {"effort": p.effort}
            kwargs["include"] = ["reasoning.encrypted_content"]
        try:
            resp = await p.client.responses.create(**kwargs, extra_headers=p.request_headers or None)
        except (openai.APIStatusError, openai.APIConnectionError) as e:
            raise _api_error(e, p.model) from None
        u = resp.usage
        cached = getattr(getattr(u, "input_tokens_details", None), "cached_tokens", 0) or 0 if u else 0
        usage = Usage(getattr(u, "input_tokens", 0) or 0, getattr(u, "output_tokens", 0) or 0, cached)
        if resp.error:
            raise LLMError(f"The model server returned an error: {redact(resp.error.message)}")
        calls, texts, refusal = [], [], ""
        for item in resp.output or []:
            self.input.append(item.model_dump(mode="json", exclude_none=True, by_alias=True))
            if item.type == "function_call":
                calls.append(_parse_args(item.call_id, item.name, item.arguments))
            elif item.type == "message":
                for c in item.content or []:
                    if c.type == "output_text":
                        texts.append(c.text)
                    elif c.type == "refusal":
                        refusal = c.refusal or "refused"
        reason = getattr(resp.incomplete_details, "reason", "") if resp.incomplete_details else ""
        if refusal or reason == "content_filter":
            return Reply("refusal", usage=usage, note=redact(refusal or "content filter"))
        stop = "tool" if calls else "length" if reason == "max_output_tokens" else "end"
        return Reply(stop, calls, "\n".join(texts), usage)

    def add_tool_results(self, results: list[tuple[ToolCall, str, bool]]) -> None:
        for call, out, _err in results:
            self.input.append({"type": "function_call_output", "call_id": call.id, "output": out})

    def add_user(self, text: str) -> None:
        self.input.append({"role": "user", "content": text})


class OpenAIConversation(Conversation):
    def __init__(self, provider: OpenAIProvider, system: str, user: str, tools: list[ToolSpec]):
        self.p = provider
        self.tools = [{"type": "function", "function": {
            "name": t.name, "description": t.description, "parameters": t.parameters,
            **({"strict": True} if provider.strict else {})}} for t in tools]
        self.messages: list[dict] = [{"role": "system", "content": system}, {"role": "user", "content": user}]

    async def send(self) -> Reply:
        p = self.p
        kwargs: dict = {"model": p.model, "messages": self.messages, "tools": self.tools,
                        "max_completion_tokens": MAX_TOKENS}
        if p.effort:
            kwargs["reasoning_effort"] = p.effort
        try:
            resp = await p.client.chat.completions.create(**kwargs, extra_headers=p.request_headers or None)
        except (openai.APIStatusError, openai.APIConnectionError) as e:
            raise _api_error(e, p.model) from None
        if not resp.choices:
            raise LLMError("The model server returned no answer")
        choice = resp.choices[0]
        msg = choice.message
        u = resp.usage
        cached = getattr(getattr(u, "prompt_tokens_details", None), "cached_tokens", 0) or 0 if u else 0
        usage = Usage(getattr(u, "prompt_tokens", 0) or 0, getattr(u, "completion_tokens", 0) or 0, cached)
        if getattr(msg, "refusal", None) or choice.finish_reason == "content_filter":
            return Reply("refusal", usage=usage, note=redact(getattr(msg, "refusal", "") or "content filter"))
        assistant: dict = {"role": "assistant", "content": msg.content or ""}
        calls = []
        if msg.tool_calls:
            assistant["tool_calls"] = []
            for tc in msg.tool_calls:
                fn = getattr(tc, "function", None)
                if fn is None:
                    continue
                assistant["tool_calls"].append({"id": tc.id, "type": "function",
                                                "function": {"name": fn.name, "arguments": fn.arguments}})
                try:
                    args = json.loads(fn.arguments or "{}")
                    calls.append(ToolCall(tc.id, fn.name, args if isinstance(args, dict) else {},
                                          "" if isinstance(args, dict) else "input must be a JSON object"))
                except ValueError as e:
                    calls.append(ToolCall(tc.id, fn.name, {}, f"invalid JSON ({e})"))
        self.messages.append(assistant)
        stop = "tool" if calls else "length" if choice.finish_reason == "length" else "end"
        return Reply(stop, calls, msg.content or "", usage)

    def add_tool_results(self, results: list[tuple[ToolCall, str, bool]]) -> None:
        for call, out, _err in results:
            self.messages.append({"role": "tool", "tool_call_id": call.id, "content": out})

    def add_user(self, text: str) -> None:
        self.messages.append({"role": "user", "content": text})
