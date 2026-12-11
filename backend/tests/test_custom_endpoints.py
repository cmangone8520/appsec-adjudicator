"""Any vendor's API, or your own: per-model keys kept in .env, auth headers, extra headers and query parameters, and
the Anthropic-compatible gateway. Requests go to a local fake server, so nothing leaves the machine."""

import json
import os
import stat

import pytest
from fastapi.testclient import TestClient
from test_adapters import VERDICT, FakeServer, claude_reply, loop, responses_reply

from adjudicator import keys
from adjudicator.app import create_app
from adjudicator.config import Settings, load_settings
from adjudicator.llm import build, family_of
from adjudicator.llm.base import LLMError, redact
from adjudicator.store import Store

KEY = "acme-live-7f3c9e2b41d8a6"  # a made-up key in no well-known format


def chat_reply(tool, args):
    return 200, {"id": "c", "object": "chat.completion", "created": 0, "model": "m", "choices": [{
        "index": 0, "finish_reason": "tool_calls", "message": {"role": "assistant", "content": None, "tool_calls": [{
            "id": "call_1", "type": "function", "function": {"name": tool, "arguments": json.dumps(args)}}]}}],
        "usage": {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": 15}}


def model(provider, url, **options):
    return {"provider": provider, "model": "acme-coder-2", "options": {"base_url": url, **options}}


def keyed():
    return Settings(model_keys={"ACME_API_KEY": KEY})


def test_own_key_in_a_custom_header_with_extra_headers_and_query():
    srv = FakeServer([chat_reply("submit_verdict", VERDICT)])
    try:
        p = build(model("openai-compatible", srv.url, api_key_env="ACME_API_KEY", auth_header="api-key",
                        headers={"X-Team": "appsec"}, query={"api-version": "2026-01-01"}), keyed())
        r, _ = loop(p)
    finally:
        srv.close()
    assert r.answer == VERDICT
    req = srv.requests[0]
    sent = {k.lower(): v for k, v in req["headers"].items()}
    assert sent["api-key"] == KEY and sent["x-team"] == "appsec"
    assert "authorization" not in sent, "the key goes only in the header chosen"
    assert req["path"] == "/chat/completions?api-version=2026-01-01"


def test_own_key_as_bearer_and_the_responses_style():
    srv = FakeServer([responses_reply("submit_verdict", VERDICT, 1)])
    try:
        p = build(model("openai-compatible", srv.url, api_key_env="ACME_API_KEY", api_style="responses"), keyed())
        r, _ = loop(p)
    finally:
        srv.close()
    assert r.answer == VERDICT
    assert srv.requests[0]["path"] == "/responses"
    assert srv.requests[0]["headers"]["authorization"] == f"Bearer {KEY}"
    assert srv.requests[0]["json"]["tools"][0]["strict"] is False, "custom servers use strict tools only if asked"


def test_anthropic_compatible_gateway_never_sends_the_anthropic_key(monkeypatch):
    monkeypatch.setenv("ANTHROPIC_API_KEY", "sk-ant-REAL-shouldnotleave")
    monkeypatch.setenv("ANTHROPIC_AUTH_TOKEN", "REAL-token-shouldnotleave")
    srv = FakeServer([claude_reply([{"type": "tool_use", "id": "t1", "name": "submit_verdict", "input": VERDICT}]),
                      claude_reply([{"type": "tool_use", "id": "t1", "name": "submit_verdict", "input": VERDICT}]),
                      claude_reply([{"type": "tool_use", "id": "t1", "name": "submit_verdict", "input": VERDICT}])])
    try:
        for opts in ({"api_key_env": "ACME_API_KEY"}, {"api_key_env": "ACME_API_KEY", "auth_header": "Authorization"},
                     {}):
            r, _ = loop(build(model("anthropic-compatible", srv.url, effort="", **opts), keyed()))
            assert r.answer == VERDICT
    finally:
        srv.close()
    sent = [{k.lower(): v for k, v in q["headers"].items()} for q in srv.requests]
    assert sent[0]["x-api-key"] == KEY and "authorization" not in sent[0]
    assert sent[1]["authorization"] == f"Bearer {KEY}" and "x-api-key" not in sent[1]
    assert "x-api-key" not in sent[2] and "authorization" not in sent[2], "a keyless endpoint gets no key"
    assert all("REAL" not in json.dumps(h) for h in sent)
    assert srv.requests[0]["path"] == "/v1/messages"


def test_missing_key_and_families():
    with pytest.raises(LLMError, match="No API key found in ACME_API_KEY"):
        build(model("openai-compatible", "http://localhost:1", api_key_env="ACME_API_KEY"), Settings())
    assert family_of(model("openai-compatible", "x") | {"model": "anthropic/claude-opus-5-5"}) == "anthropic"
    assert family_of(model("openai-compatible", "x") | {"model": "mistral-large-latest"}) == "mistral"
    assert family_of(model("anthropic-compatible", "x", vendor="Acme")) == "acme"
    assert family_of(model("openai-compatible", "x")) == "local:acme-coder-2"


def test_custom_keys_are_redacted_once_loaded(tmp_path):
    env = tmp_path / ".env"
    env.write_text(f"ACME_API_KEY={KEY}\nPATH_HINT=nothing\n")
    s = load_settings(env={}, env_file=env)
    assert s.model_key("ACME_API_KEY") == KEY and "PATH_HINT" not in s.model_keys
    assert redact(f"upstream said: bad key {KEY}") == "upstream said: bad key [redacted]"


def test_env_file_writes_keep_other_lines(tmp_path):
    env = tmp_path / ".env"
    env.write_text("# my settings\nOPENAI_API_KEY=sk-keep-me-123456\nexport ACME_API_KEY=old-value-123\n")
    keys.write(env, "ACME_API_KEY", "new-value-456")
    keys.write(env, "OTHER_TOKEN", "token-value-789")
    text = env.read_text()
    assert "# my settings" in text and "OPENAI_API_KEY=sk-keep-me-123456" in text
    assert "ACME_API_KEY=new-value-456" in text and "old-value" not in text
    keys.write(env, "OTHER_TOKEN", None)
    assert "OTHER_TOKEN" not in env.read_text()
    before = env.read_text()
    keys.write(env, "THIRD_API_KEY", "value-1234567")
    keys.write(env, "THIRD_API_KEY", None)
    assert env.read_text() == before, "adding then removing a key leaves the file as it was"
    assert stat.S_IMODE(os.stat(env).st_mode) == 0o600
    for bad in ("has space in it", "short", 'quoted"value"x', "line\nBREAK=1"):
        with pytest.raises(keys.KeyError_):
            keys.check_value(bad)
    for bad in ("PATH", "lower_key", "GITHUB_TOKEN", "OPENAI_API_KEY", "AWS_SECRET_ACCESS_KEY"):
        with pytest.raises(keys.KeyError_):
            keys.check_name(bad)
    assert keys.check_name("OPENAI_COMPATIBLE_API_KEY") == "OPENAI_COMPATIBLE_API_KEY"


@pytest.fixture
def app_client(tmp_path):
    env = tmp_path / ".env"
    env.write_text("PORT=5230\n")
    settings = Settings(port=5230, data_dir=tmp_path / "data", static_dir=tmp_path / "no-dist", env_file=env)
    with TestClient(create_app(settings, store=Store(settings.data_dir)), base_url="http://localhost:5230") as c:
        c.env = env
        c.settings = settings
        yield c


def test_keys_through_the_api(app_client):
    c = app_client
    body = {"label": "Acme", "provider": "openai-compatible", "model": "acme-coder-2", "effort": "",
            "base_url": "https://llm.acme.internal/v1", "api_key": KEY, "auth_header": "X-API-Key",
            "headers": {"X-Team": "appsec"}, "query": {"api-version": "1"}, "vendor": "acme"}
    m = c.post("/api/models", json=body).json()
    name = m["options"]["api_key_env"]
    assert name == keys.auto_name(m["id"]) and m["key"] == {"uses_key": True, "env": name, "own": True, "set": True}
    assert m["family"] == "acme" and m["options"]["headers"] == {"X-Team": "appsec"}
    assert f"{name}={KEY}" in c.env.read_text() and "PORT=5230" in c.env.read_text()
    assert stat.S_IMODE(os.stat(c.env).st_mode) == 0o600
    assert KEY not in c.get("/api/models").text and KEY not in json.dumps(m), "keys are never sent back"

    # Editing without a key keeps it; a new key replaces it; clearing removes it from .env.
    m2 = c.put(f"/api/models/{m['id']}", json={**body, "api_key": ""}).json()
    assert m2["key"]["set"] and m2["options"]["api_key_env"] == name
    c.put(f"/api/models/{m['id']}", json={**body, "api_key": "acme-rotated-0000000"})
    assert "acme-rotated-0000000" in c.env.read_text() and KEY not in c.env.read_text()
    m3 = c.put(f"/api/models/{m['id']}", json={**body, "api_key": "", "clear_key": True}).json()
    assert m3["key"]["own"] is False and name not in c.env.read_text()

    # A named variable the user manages; deleting the model leaves it alone.
    m4 = c.post("/api/models", json={**body, "api_key": "", "api_key_env": "ACME_LLM_API_KEY"}).json()
    assert m4["key"] == {"uses_key": True, "env": "ACME_LLM_API_KEY", "own": True, "set": False}
    assert any("No key found" in w for w in m4["warnings"])

    # Auto-made keys go when their model does.
    m5 = c.post("/api/models", json=body).json()
    assert keys.auto_name(m5["id"]) in c.env.read_text()
    assert c.delete(f"/api/models/{m5['id']}").status_code == 200
    assert keys.auto_name(m5["id"]) not in c.env.read_text()


@pytest.mark.parametrize(("change", "message"), [
    ({"api_key_env": "GITHUB_TOKEN"}, "belongs to a built-in provider"),
    ({"api_key_env": "PATH"}, "must contain KEY"),
    ({"api_key": "two words"}, "doesn't look like an API key"),
    ({"headers": {"Authorization": "Bearer x"}}, "set by the app"),
    ({"headers": {"X-Token": "sk-abcdefghijklmnop"}}, "looks like a key"),
    ({"headers": {"X-Evil": "a\r\nInjected: 1"}}, "one line"),
    ({"headers": {"Bad Name": "x"}}, "isn't a valid header name"),
    ({"query": {"key": "AIzaSyA1234567890abcdefghijklmnop"}}, "looks like a key"),
    ({"auth_header": "Host"}, "can't carry the key"),
    ({"base_url": "ftp://x"}, "base URL"),
])
def test_unsafe_settings_are_refused(app_client, change, message):
    body = {"label": "Acme", "provider": "openai-compatible", "model": "m", "effort": "",
            "base_url": "https://llm.acme.internal/v1", **change}
    r = app_client.post("/api/models", json=body)
    assert r.status_code == 400 and message in r.json()["error"], r.json()


def test_plain_http_warning(app_client):
    body = {"label": "Acme", "provider": "openai-compatible", "model": "m", "effort": "", "api_key": KEY}
    lan = app_client.post("/api/models", json={**body, "base_url": "http://10.0.0.5:8000/v1"}).json()
    local = app_client.post("/api/models", json={**body, "base_url": "http://127.0.0.1:11434/v1"}).json()
    assert any("plain HTTP" in w for w in lan["warnings"]) and not local["warnings"]
