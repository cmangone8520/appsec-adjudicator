"""The provider-neutral part of the harness: a conversation interface each provider implements, and the tool loop
that drives an investigation until the model submits its answer through the finishing tool."""

from __future__ import annotations

import asyncio
import json
import re
import time
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any
from collections.abc import Awaitable, Callable


class LLMError(Exception):
    """A provider failure, with a message safe to show the user."""


class Declined(LLMError):
    """The model refused (safety systems or policy)."""


_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_*.\-]{6,}|sk-ant-[A-Za-z0-9_\-]+|AIza[0-9A-Za-z_\-]{20,}|"
                        r"gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})")


# Every key the app has loaded, so a key in any vendor's format is redacted, not only well-known shapes.
_known_secrets: set[str] = set()


def remember_secret(value: str) -> None:
    if value and len(value) >= 8:
        _known_secrets.add(value)


def redact(text: object) -> str:
    s = str(text)
    for v in sorted(_known_secrets, key=len, reverse=True):
        if v in s:
            s = s.replace(v, "[redacted]")
    return _SECRET_RE.sub("[redacted]", s)


@dataclass
class ToolSpec:
    name: str
    description: str
    parameters: dict  # JSON Schema, written to satisfy strict mode on every provider


@dataclass
class ToolCall:
    id: str
    name: str
    args: dict
    parse_error: str = ""


@dataclass
class Usage:
    input_tokens: int = 0
    output_tokens: int = 0
    cache_read_tokens: int = 0

    def add(self, other: Usage) -> None:
        self.input_tokens += other.input_tokens
        self.output_tokens += other.output_tokens
        self.cache_read_tokens += other.cache_read_tokens

    def as_dict(self) -> dict:
        return {"input_tokens": self.input_tokens, "output_tokens": self.output_tokens,
                "cache_read_tokens": self.cache_read_tokens}


@dataclass
class Reply:
    stop: str                       # tool | end | length | refusal
    calls: list[ToolCall] = field(default_factory=list)
    text: str = ""
    usage: Usage = field(default_factory=Usage)
    note: str = ""                  # e.g. refusal explanation, or that a fallback model answered


class Conversation(ABC):
    """One model's side of an investigation. Implementations keep the provider's own message history, append-only."""

    @abstractmethod
    async def send(self) -> Reply: ...

    @abstractmethod
    def add_tool_results(self, results: list[tuple[ToolCall, str, bool]]) -> None: ...

    @abstractmethod
    def add_user(self, text: str) -> None: ...


class Provider(ABC):
    family: str = ""   # vendor family, used to warn when champion and challenger are too similar

    def __init__(self, profile: dict):
        self.profile = profile
        self.model = profile["model"]
        self.options = profile.get("options") or {}

    @abstractmethod
    def conversation(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation: ...

    def key(self, settings, shared: str = "") -> str:
        """The model's own key (the .env variable it names), else the provider's shared key from .env."""
        name = self.options.get("api_key_env") or ""
        if name:
            from ..keys import RESERVED
            if name in RESERVED:
                raise LLMError(f"{name} is a built-in credential, so this model can't use it as its key. Choose "
                               "another variable on the Models page (Edit).")
            key = settings.model_key(name)
            if not key:
                raise LLMError(f"No API key found in {name}. Add the key on the Models page (Edit), or set {name} "
                               "in .env and restart.")
            return key
        return settings.secret(shared) if shared else ""

    def http_extras(self) -> tuple[dict[str, str], dict[str, str]]:
        """Extra request headers and query parameters for custom endpoints (checked when the model is saved)."""
        return dict(self.options.get("headers") or {}), dict(self.options.get("query") or {})


# ---------- schema checks (strict mode isn't available everywhere, e.g. local servers) ----------

def validate(value: Any, schema: dict, path: str = "$") -> str:
    """Returns the first problem, or '' if value matches the (simple, strict-style) schema."""
    t = schema.get("type")
    if "enum" in schema and value not in schema["enum"]:
        return f"{path} must be one of {schema['enum']}"
    if t == "object":
        if not isinstance(value, dict):
            return f"{path} must be an object"
        for key in schema.get("required", []):
            if key not in value:
                return f"{path}.{key} is missing"
        props = schema.get("properties", {})
        for key, sub in props.items():
            if key in value:
                problem = validate(value[key], sub, f"{path}.{key}")
                if problem:
                    return problem
        return ""
    if t == "array":
        if not isinstance(value, list):
            return f"{path} must be an array"
        for i, item in enumerate(value):
            problem = validate(item, schema.get("items", {}), f"{path}[{i}]")
            if problem:
                return problem
        return ""
    checks = {"string": lambda v: isinstance(v, str), "boolean": lambda v: isinstance(v, bool),
              "integer": lambda v: isinstance(v, int) and not isinstance(v, bool),
              "number": lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)}
    if t in checks and not checks[t](value):
        return f"{path} must be a {t}"
    return ""


# ---------- the loop ----------

@dataclass
class LoopResult:
    answer: dict
    transcript: list[dict]
    usage: Usage
    tool_calls: int
    seconds: float
    notes: list[str]


Executor = Callable[[str, dict], str]          # runs a code tool; raises to report an error to the model
Progress = Callable[[str], Awaitable[None] | None]


async def run_loop(conv: Conversation, execute: Executor, finish: ToolSpec, *, max_tool_calls: int,
                   progress: Progress | None = None, max_nudges: int = 2,
                   check: Callable[[dict], str] | None = None, max_rejections: int = 3) -> LoopResult:
    """Lets the model call tools until it calls the finishing tool with a valid answer.

    check, if given, inspects an answer that matches the schema and returns a problem to send back (or ''), for
    example a code edit that doesn't apply. The model gets max_rejections chances to correct it."""
    transcript: list[dict] = []
    usage = Usage()
    notes: list[str] = []
    used = nudges = rejections = 0
    started = time.monotonic()
    for _turn in range(max_tool_calls + max_nudges + max_rejections + 8):
        reply = await conv.send()
        usage.add(reply.usage)
        if reply.note:
            notes.append(reply.note)
        if reply.text.strip():
            transcript.append({"type": "note", "text": reply.text.strip()[:2000]})
        if reply.stop == "refusal":
            raise Declined(f"The model declined to answer{': ' + reply.note if reply.note else ''}")
        if not reply.calls:
            nudges += 1
            if nudges > max_nudges:
                raise LLMError(f"The model stopped without calling {finish.name}")
            why = "Your answer was cut off. " if reply.stop == "length" else ""
            conv.add_user(f"{why}Call the {finish.name} tool now with your conclusion. Don't reply in text.")
            continue
        results: list[tuple[ToolCall, str, bool]] = []
        for call in reply.calls:
            if call.name == finish.name:
                problem = call.parse_error or validate(call.args, finish.parameters)
                if not problem and check:
                    rejected = check(call.args)
                    if rejected:
                        rejections += 1
                        transcript.append({"type": "note", "text": f"Answer sent back: {rejected}"[:2000]})
                        if rejections > max_rejections:
                            raise LLMError(f"The model's {finish.name} answer still had problems: {rejected}")
                        results.append((call, f"{finish.name} wasn't accepted: {rejected} Fix this and call "
                                              f"{finish.name} again.", True))
                        continue
                if not problem:
                    return LoopResult(call.args, transcript, usage, used, time.monotonic() - started, notes)
                nudges += 1
                if nudges > max_nudges + 1:
                    raise LLMError(f"The model's {finish.name} answer didn't match the schema: {problem}")
                results.append((call, f"Invalid {finish.name} input: {problem}. Call it again, fixed.", True))
                continue
            if call.parse_error:
                results.append((call, f"Couldn't parse the tool input: {call.parse_error}", True))
                continue
            if used >= max_tool_calls:
                results.append((call, f"Tool budget used up. Call {finish.name} now with what you have.", True))
                continue
            used += 1
            if progress:
                maybe = progress(f"{call.name} {_brief(call.args)}")
                if asyncio.iscoroutine(maybe):
                    await maybe
            try:
                output = await asyncio.to_thread(execute, call.name, call.args)
                error = False
            except Exception as e:  # noqa: BLE001 - reported to the model, which can correct itself
                output, error = f"Error: {e}", True
            transcript.append({"type": "tool", "name": call.name, "args": call.args, "error": error,
                               "chars": len(output), "preview": output[:600]})
            results.append((call, output, error))
        conv.add_tool_results(results)
    raise LLMError("The investigation went on too long without an answer")


def _brief(args: dict) -> str:
    text = json.dumps(args, ensure_ascii=False)
    return text if len(text) <= 120 else text[:117] + "…"
