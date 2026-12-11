"""Each provider adapter driven through its real SDK: OpenAI and Anthropic against a local fake HTTP server, Gemini
with a fake client returning real SDK response objects."""

import asyncio
import json
import threading
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anthropic
import pytest
from google.genai import types

from adjudicator.config import Settings
from adjudicator.judge import SUBMIT_VERDICT
from adjudicator.llm import build
from adjudicator.llm.base import Declined, LLMError, ToolSpec, run_loop

VERDICT = {"verdict": "true_positive", "tp_probability": 90, "summary": "Reachable SQL injection.",
           "validity": {"assessment": "confirmed", "explanation": "f-string into execute()"},
           "exploitability": {"rating": "high", "attack_path": "GET /users/<id>", "preconditions": []},
           "mitigating_factors": [], "evidence": [],
           "fp_definition": {"applies": False, "clauses": [], "explanation": ""},
           "severity": "high", "recommended_action": "Use a parameterised query.", "open_questions": []}
READ = ToolSpec("read_file", "Read a file", {"type": "object", "properties": {"path": {"type": "string"}},
                                             "required": ["path"], "additionalProperties": False})


class FakeServer:
    """Answers each POST with the next scripted (status, body) and records the requests."""

    def __init__(self, script):
        self.script, self.requests = list(script), []
        outer = self

        class H(BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["content-length"]))
                outer.requests.append({"path": self.path, "headers": dict(self.headers), "json": json.loads(body)})
                status, payload = outer.script.pop(0)
                data = json.dumps(payload).encode()
                self.send_response(status)
                self.send_header("content-type", "application/json")
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *a):
                pass

        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), H)
        self.url = f"http://127.0.0.1:{self.httpd.server_port}"
        threading.Thread(target=self.httpd.serve_forever, daemon=True).start()

    def close(self):
        self.httpd.shutdown()


def loop(provider):
    conv = provider.conversation("system prompt", "Judge this finding.", [READ, SUBMIT_VERDICT])
    return asyncio.run(run_loop(conv, lambda n, a: "    8  cur.execute(f\"...{user_id}\")", SUBMIT_VERDICT,
                                max_tool_calls=5)), conv


# ---------- OpenAI ----------

def responses_reply(tool, args, i):
    return 200, {"id": f"resp_{i}", "object": "response", "created_at": 0, "model": "gpt-test", "status": "completed",
                 "output": [
                     {"type": "reasoning", "id": f"rs_{i}", "summary": [], "encrypted_content": f"enc-{i}"},
                     {"type": "function_call", "id": f"fc_{i}", "call_id": f"call_{i}", "name": tool,
                      "arguments": json.dumps(args), "status": "completed"}],
                 "parallel_tool_calls": True, "tool_choice": "auto", "tools": [],
                 "usage": {"input_tokens": 100, "output_tokens": 20, "total_tokens": 120,
                           "input_tokens_details": {"cached_tokens": 64},
                           "output_tokens_details": {"reasoning_tokens": 5}}}


def test_openai_uses_the_responses_api():
    srv = FakeServer([responses_reply("read_file", {"path": "app/users.py"}, 1),
                      responses_reply("submit_verdict", VERDICT, 2)])
    try:
        s = Settings(env={"OPENAI_API_KEY": "sk-test-123", "OPENAI_BASE_URL": srv.url})
        r, _ = loop(build({"provider": "openai", "model": "gpt-test", "options": {"effort": "high"}}, s))
    finally:
        srv.close()
    assert r.answer == VERDICT and r.tool_calls == 1 and r.usage.cache_read_tokens == 128
    first, second = srv.requests[0], srv.requests[1]["json"]
    assert first["path"].endswith("/responses")
    body = first["json"]
    assert body["reasoning"] == {"effort": "high"} and body["store"] is False
    assert body["include"] == ["reasoning.encrypted_content"] and body["instructions"] == "system prompt"
    assert body["tools"][0]["strict"] is True and "tool_choice" not in body
    assert first["headers"]["authorization"] == "Bearer sk-test-123"
    replayed = second["input"]
    assert replayed[1]["type"] == "reasoning" and replayed[1]["encrypted_content"] == "enc-1", "reasoning is sent back"
    assert replayed[2]["call_id"] == "call_1"
    assert replayed[3] == {"type": "function_call_output", "call_id": "call_1",
                           "output": "    8  cur.execute(f\"...{user_id}\")"}


def test_openai_compatible_and_errors():
    srv = FakeServer([(401, {"error": {"message": "bad key", "type": "auth"}}),
                      (200, {"id": "c", "object": "chat.completion", "created": 0, "model": "m", "choices": [
                          {"index": 0, "finish_reason": "stop",
                           "message": {"role": "assistant", "content": None, "refusal": "I can't help with that."}}]})])
    try:
        p = build({"provider": "openai-compatible", "model": "qwen3:32b", "options": {"base_url": srv.url}}, Settings())
        with pytest.raises(LLMError, match="rejected the API key"):
            loop(p)
        with pytest.raises(Declined):
            loop(p)
    finally:
        srv.close()
    assert "reasoning_effort" not in srv.requests[0]["json"], "local servers get no effort unless asked"
    assert "strict" not in srv.requests[0]["json"]["tools"][0]["function"]
    assert srv.requests[0]["headers"]["authorization"] == "Bearer not-needed"
    with pytest.raises(LLMError, match="OPENAI_API_KEY"):
        build({"provider": "openai", "model": "gpt-test", "options": {}}, Settings())


# ---------- Anthropic ----------

def claude_reply(content, stop="tool_use"):
    return 200, {"id": "msg_1", "type": "message", "role": "assistant", "model": "claude-opus-5-5",
                 "content": content, "stop_reason": stop, "stop_sequence": None,
                 "usage": {"input_tokens": 200, "output_tokens": 50, "cache_read_input_tokens": 150}}


def claude(srv, model="claude-opus-5-5", effort="high"):
    p = build({"provider": "anthropic", "model": model, "options": {"effort": effort}}, Settings())
    p.client = anthropic.AsyncAnthropic(api_key="sk-ant-test", base_url=srv.url, max_retries=0)
    return p


def test_anthropic_tool_loop_keeps_thinking_and_uses_fallbacks():
    thinking = {"type": "thinking", "thinking": "", "signature": "sig-abc"}
    srv = FakeServer([
        claude_reply([thinking, {"type": "tool_use", "id": "toolu_1", "name": "read_file",
                                 "input": {"path": "app/users.py"}}]),
        claude_reply([{"type": "tool_use", "id": "toolu_2", "name": "submit_verdict", "input": VERDICT}]),
    ])
    try:
        r, _ = loop(claude(srv))
    finally:
        srv.close()
    assert r.answer == VERDICT and r.usage.cache_read_tokens == 300
    first, second = srv.requests[0], srv.requests[1]["json"]
    assert first["json"]["thinking"] == {"type": "adaptive"} and first["json"]["output_config"] == {"effort": "high"}
    assert first["json"]["fallbacks"] == "default" and "server-side-fallback" in first["headers"]["anthropic-beta"]
    assert first["json"]["tools"][0]["strict"] is True and first["json"]["system"][0]["cache_control"]
    assert "tool_choice" not in first["json"]
    assert second["messages"][1]["content"][0] == thinking, "thinking is sent back unchanged"
    assert second["messages"][2]["content"][0]["tool_use_id"] == "toolu_1"


def test_anthropic_other_models_refusals_and_errors():
    srv = FakeServer([claude_reply([], "refusal"), (401, {"type": "error", "error": {"type": "authentication_error",
                                                                                  "message": "invalid x-api-key"}})])
    try:
        p = claude(srv, model="claude-haiku-4-5", effort="")
        with pytest.raises(Declined):
            loop(p)
        with pytest.raises(LLMError, match="rejected the credentials"):
            loop(p)
    finally:
        srv.close()
    body = srv.requests[0]["json"]
    assert "fallbacks" not in body and "thinking" not in body and "output_config" not in body
    assert "anthropic-beta" not in srv.requests[0]["headers"]


# ---------- Gemini ----------

class FakeGemini:
    def __init__(self, responses):
        self.responses, self.calls = list(responses), []
        self.aio = self
        self.models = self

    async def generate_content(self, model, contents, config):
        self.calls.append({"model": model, "contents": list(contents), "config": config})
        return types.GenerateContentResponse.model_validate(self.responses.pop(0))


def gemini_reply(name, args, finish="STOP"):
    return {"candidates": [{"finish_reason": finish, "content": {"role": "model", "parts": [
        {"thought": True, "text": "", "thought_signature": "c2ln"},
        {"function_call": {"name": name, "args": args}}]}}],
        "usage_metadata": {"prompt_token_count": 80, "candidates_token_count": 10, "thoughts_token_count": 5}}


def test_gemini_tool_loop():
    p = build({"provider": "gemini", "model": "gemini-test", "options": {"effort": "max"}},
              Settings(env={"GEMINI_API_KEY": "AIza-test"}))
    p.client = FakeGemini([gemini_reply("read_file", {"path": "app/users.py"}),
                           gemini_reply("submit_verdict", VERDICT)])
    r, _conv = loop(p)
    assert r.answer == VERDICT and r.usage.output_tokens == 30
    cfg = p.client.calls[0]["config"]
    assert cfg.thinking_config.thinking_level.name == "XHIGH"
    assert cfg.automatic_function_calling.disable is True
    sent = p.client.calls[1]["contents"]
    assert sent[1].parts[0].thought_signature == b"sig", "the model's turn, with its signature, is sent back"
    assert sent[2].parts[0].function_response.name == "read_file"


def test_gemini_safety_block():
    p = build({"provider": "gemini", "model": "gemini-test", "options": {}},
              Settings(env={"GEMINI_API_KEY": "AIza-test"}))
    p.client = FakeGemini([{"candidates": [], "prompt_feedback": {"block_reason": "PROHIBITED_CONTENT"}}])
    with pytest.raises(Declined):
        loop(p)
