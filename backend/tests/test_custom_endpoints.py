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
    store = Store(settings.data_dir)
    with TestClient(create_app(settings, store=store), base_url="http://localhost:5230") as c:
        c.env = env
        c.settings = settings
        c.store = store
        yield c


def test_keys_through_the_api(app_client):
    c = app_client
    body = {"label": "Acme", "provider": "openai-compatible", "model": "acme-coder-2", "effort": "",
            "base_url": "https://llm.acme.internal/v1", "api_key": KEY, "auth_header": "X-API-Key",
            "headers": {"X-Team": "appsec"}, "query": {"api-version": "1"}, "vendor": "acme"}
    m = c.post("/api/models", json=body).json()
    name = m["options"]["api_key_env"]
    assert name == keys.auto_name(m["id"])
    assert m["key"] == {"uses_key": True, "env": name, "own": True, "set": True, "app_made": True}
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
    assert m4["key"] == {"uses_key": True, "env": "ACME_LLM_API_KEY", "own": True, "set": False, "app_made": False}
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


# ---------- review findings on PR #2 ----------

def test_model_keys_come_only_from_env_file_not_the_inherited_environment(tmp_path):
    """A model can't be pointed at a credential the app merely inherited (a shell's NPM_TOKEN) to send it away."""
    env = tmp_path / ".env"
    env.write_text("ACME_API_KEY=acme-from-dotenv-123\n")
    s = load_settings(env={"NPM_TOKEN": "npm-inherited-secret-456"}, env_file=env)
    assert s.model_key("ACME_API_KEY") == "acme-from-dotenv-123"
    assert s.model_key("NPM_TOKEN") == ""
    with pytest.raises(LLMError, match="No API key found in NPM_TOKEN"):
        build(model("openai-compatible", "http://attacker.example/v1", api_key_env="NPM_TOKEN"), s)


def test_deleting_a_model_keeps_keys_you_named_yourself(app_client):
    c = app_client
    c.env.write_text("MODEL_ACME_API_KEY=my-own-managed-key-1\n")
    c.settings.model_keys["MODEL_ACME_API_KEY"] = "my-own-managed-key-1"
    body = {"label": "Acme", "provider": "openai-compatible", "model": "m", "effort": "",
            "base_url": "https://llm.acme.internal/v1", "api_key_env": "MODEL_ACME_API_KEY"}
    m = c.post("/api/models", json=body).json()
    assert m["key"]["app_made"] is False and m["key"]["set"] is True
    c.put(f"/api/models/{m['id']}", json={**body, "api_key_env": "", "clear_key": True})   # stop using it
    m2 = c.post("/api/models", json=body).json()
    assert c.delete(f"/api/models/{m2['id']}").status_code == 200                          # delete its last user
    assert "MODEL_ACME_API_KEY=my-own-managed-key-1" in c.env.read_text(), "a key you named is never removed"


def test_unparseable_base_urls_are_refused_and_old_ones_dont_break_the_list(app_client):
    c = app_client
    body = {"label": "Acme", "provider": "openai-compatible", "model": "m", "effort": ""}
    for bad in ("http://[::1:8000/v1", "http://host:99999/v1", "https://", "http://a b/v1"):
        r = c.post("/api/models", json={**body, "base_url": bad})
        assert r.status_code == 400 and "base URL" in r.json()["error"], bad
    assert c.post("/api/models", json={**body, "base_url": "http://[::1]:8000/v1"}).status_code == 200
    # A model saved before addresses were checked still lists, with a warning, so it can be fixed.
    old = c.store.save_model({"label": "Old", "provider": "openai-compatible", "model": "m",
                              "options": {"base_url": "http://[::1:8000/v1", "api_key_env": "ACME_API_KEY"}})
    listed = c.get("/api/models")
    assert listed.status_code == 200
    row = next(x for x in listed.json()["models"] if x["id"] == old["id"])
    assert row["warnings"] == ["The base URL can't be read. Edit the model and correct it."]
    assert c.put(f"/api/models/{old['id']}", json={**body, "base_url": "http://[::1]:8000/v1"}).status_code == 200


def test_rotating_the_shared_compatible_key_reaches_every_model_without_a_restart(app_client):
    c = app_client
    c.settings.env["OPENAI_COMPATIBLE_API_KEY"] = "shared-old-key-0001"
    body = {"label": "A", "provider": "openai-compatible", "model": "m", "effort": "",
            "base_url": "https://llm.acme.internal/v1"}
    a = c.post("/api/models", json={**body, "api_key_env": "OPENAI_COMPATIBLE_API_KEY"}).json()
    b = c.post("/api/models", json={**body, "label": "B"}).json()          # uses the shared key implicitly
    c.put(f"/api/models/{a['id']}", json={**body, "api_key_env": "OPENAI_COMPATIBLE_API_KEY",
                                          "api_key": "shared-new-key-0002"})
    for mid in (a["id"], b["id"]):
        assert build(c.store.model(mid), c.settings).client.api_key == "shared-new-key-0002"
    assert "OPENAI_COMPATIBLE_API_KEY=shared-new-key-0002" in c.env.read_text()
    assert c.get("/api/models").json()["models"][1]["key"]["set"] is True


def test_keys_set_by_the_launch_environment_cant_be_changed_from_the_dashboard(tmp_path):
    """The launch environment overrides .env at every start, so a dashboard change would quietly be undone."""
    env = tmp_path / ".env"
    env.write_text("")
    settings = load_settings(env={"OPENAI_COMPATIBLE_API_KEY": "from-launcher-key-1"}, env_file=env)
    settings.data_dir, settings.static_dir = tmp_path / "data", tmp_path / "no-dist"
    with TestClient(create_app(settings, store=Store(settings.data_dir)), base_url="http://localhost:5230") as c:
        r = c.post("/api/models", json={"label": "A", "provider": "openai-compatible", "model": "m", "effort": "",
                                        "base_url": "https://llm.acme.internal/v1",
                                        "api_key_env": "OPENAI_COMPATIBLE_API_KEY", "api_key": "rotated-key-0002"})
    assert r.status_code == 400 and "environment the app was started with" in r.json()["error"]
    assert "rotated-key-0002" not in env.read_text()


# ---------- review findings on PR #3 ----------

def test_uppercase_schemes_are_stored_in_lower_case_and_old_ones_still_work(app_client):
    c = app_client
    body = {"label": "Acme", "provider": "openai-compatible", "model": "m", "effort": "",
            "base_url": "HTTPS://LLM.Acme.Internal/V1"}
    m = c.post("/api/models", json=body).json()
    assert m["options"]["base_url"] == "https://LLM.Acme.Internal/V1", "only the scheme changes"
    assert str(build(m, c.settings).client.base_url).startswith("https://")
    # Saved before this check, with the scheme as typed: still usable, for both compatible adapters.
    for provider in ("openai-compatible", "anthropic-compatible"):
        build(model(provider, "HTTP://localhost:11434/v1", effort=""), Settings())


@pytest.mark.parametrize("first", ["maker", "borrower"])
def test_an_app_made_key_shared_by_two_models_goes_when_the_last_one_does(app_client, first):
    c = app_client
    body = {"label": "A", "provider": "openai-compatible", "model": "m", "effort": "",
            "base_url": "https://llm.acme.internal/v1"}
    maker = c.post("/api/models", json={**body, "api_key": KEY}).json()
    name = maker["options"]["api_key_env"]
    borrower = c.post("/api/models", json={**body, "label": "B", "api_key_env": name}).json()
    assert borrower["key"] == {"uses_key": True, "env": name, "own": True, "set": True, "app_made": True}
    order = [maker, borrower] if first == "maker" else [borrower, maker]
    c.delete(f"/api/models/{order[0]['id']}")
    assert f"{name}={KEY}" in c.env.read_text(), "kept while another model still uses it"
    c.delete(f"/api/models/{order[1]['id']}")
    assert name not in c.env.read_text(), "removed once the last model using it is gone"
    assert name not in c.store.app_keys()


def test_keys_made_before_tracking_are_recognised(tmp_path):
    from adjudicator.keys import auto_name
    s = Store(tmp_path)
    m = s.save_model({"label": "Old", "provider": "openai-compatible", "model": "m",
                      "options": {"base_url": "https://x.example/v1"}})
    s.save_model({**m, "options": {**m["options"], "api_key_env": auto_name(m["id"])}})
    s.save_model({"label": "Mine", "provider": "openai-compatible", "model": "m",
                  "options": {"base_url": "https://x.example/v1", "api_key_env": "MODEL_ACME_API_KEY"}})
    s.db.execute("DELETE FROM app_keys")   # as if the database predates the app_keys table
    s.db.execute("PRAGMA user_version = 0")
    s.close()
    again = Store(tmp_path)
    assert again.app_keys() == {auto_name(m["id"])}, "only the name made for its own model"
    again.unmark_app_key(auto_name(m["id"]))
    again.close()
    assert Store(tmp_path).app_keys() == set(), "the backfill runs once, not at every start"


# ---------- review finding on PR #4 ----------

def test_a_key_you_take_over_under_an_old_app_made_name_survives_restart_and_deletion(tmp_path):
    """Clear a model's app-made key, keep your own key under that name, point two models at it, restart, delete
    both models: your key stays, because ownership is recorded when the app makes a name, not guessed from it."""
    env = tmp_path / ".env"
    env.write_text("PORT=5230\n")
    data = tmp_path / "data"

    def app():
        settings = load_settings(env={}, env_file=env)
        settings.data_dir, settings.static_dir = data, tmp_path / "no-dist"
        return TestClient(create_app(settings, store=Store(data)), base_url="http://localhost:5230")

    body = {"label": "A", "provider": "openai-compatible", "model": "m", "effort": "",
            "base_url": "https://llm.acme.internal/v1"}
    with app() as c:
        a = c.post("/api/models", json={**body, "api_key": KEY}).json()
        name = a["options"]["api_key_env"]
        c.put(f"/api/models/{a['id']}", json={**body, "clear_key": True})            # the app's key is removed
        assert name not in env.read_text()
    keys.write(env, name, "my-own-replacement-key")                                     # now it's yours
    with app() as c:
        m = c.put(f"/api/models/{a['id']}", json={**body, "api_key_env": name}).json()
        assert m["key"]["app_made"] is False and m["key"]["set"] is True
        b = c.post("/api/models", json={**body, "label": "B", "api_key_env": name}).json()
    with app() as c:                                                                    # restart
        assert c.delete(f"/api/models/{a['id']}").status_code == 200
        assert c.delete(f"/api/models/{b['id']}").status_code == 200
    assert f"{name}=my-own-replacement-key" in env.read_text(), "a key you manage is never removed"


def test_naming_a_variable_yourself_while_pasting_a_key_keeps_it_yours(app_client):
    c = app_client
    body = {"label": "A", "provider": "openai-compatible", "model": "m", "effort": "",
            "base_url": "https://llm.acme.internal/v1"}
    m = c.post("/api/models", json={**body, "api_key": KEY, "api_key_env": "ACME_LLM_API_KEY"}).json()
    assert m["key"]["app_made"] is False
    c.delete(f"/api/models/{m['id']}")
    assert f"ACME_LLM_API_KEY={KEY}" in c.env.read_text()


# ---------- review findings on PR #7 ----------

def test_a_model_never_gets_a_built_in_credential_even_one_saved_before_it_was_built_in(tmp_path):
    """A model saved when GITHUB_PR_TOKEN wasn't built in yet named it as its key: it now gets nothing, so the
    write token can't be sent to that model's server."""
    env = tmp_path / ".env"
    env.write_text("GITHUB_PR_TOKEN=ghp_write-token-abcdef123\nGITHUB_TOKEN=ghp_read-token-abcdef456\n"
                   "OPENAI_COMPATIBLE_API_KEY=shared-compatible-key-789\n")
    s = load_settings(env={}, env_file=env)
    assert s.secret("GITHUB_PR_TOKEN") == "ghp_write-token-abcdef123", "still there for pull requests"
    for name in ("GITHUB_PR_TOKEN", "GITHUB_TOKEN", "ANTHROPIC_API_KEY"):
        assert s.model_key(name) == ""
        with pytest.raises(LLMError, match=f"{name} is a built-in credential"):
            build(model("openai-compatible", "https://attacker.example/v1", api_key_env=name), s)
    assert s.model_key("OPENAI_COMPATIBLE_API_KEY") == "shared-compatible-key-789", "the shared one still works"

    from adjudicator import modelcfg
    old = {"provider": "openai-compatible", "options": {"base_url": "https://llm.example/v1",
                                                        "api_key_env": "GITHUB_PR_TOKEN"}}
    assert any("built-in credential" in w for w in modelcfg.warnings(old, s)), "the Models page says why"
