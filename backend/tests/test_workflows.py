import asyncio
import json
import os
import re
import time
from dataclasses import replace
from functools import partial
from pathlib import Path
from threading import Event
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pytest_bdd import given, scenarios, then, when

from adjudicator import app, judge, keys, llm, repos
from adjudicator.llm.base import LLMError, remember_secret
from adjudicator.llm.mock_llm import MockConversation
from adjudicator.repos import repo_dir
from test_api import make_project, wait
from test_remediate import FINDING, wait_for

scenarios("features/workflows.feature")

COMMIT = "0123456789abcdef0123456789abcdef01234567"
REPO_URL = "https://github.com/example/new-repository.git"
MODEL = {"label": "Local compatible model", "provider": "openai-compatible", "model": "local",
         "base_url": "https://models.example.invalid/v1"}
KEY = "synthetic-model-key-1234"
NEW_KEY = "synthetic-model-key-5678"
OUTSIDE_TEXT = "off-root fixture sentinel"
ALLOWED_TEXT = "workspace fixture evidence"


def add_finding(client, pid, **changes):
    response = client.post(f"/api/projects/{pid}/findings", json={**FINDING, **changes})
    assert response.status_code == 200, response.text
    return response.json()["id"]


def adjudicate(client, fid):
    response = client.post(f"/api/findings/{fid}/adjudicate", json={})
    assert response.status_code == 200, response.text
    return response.json()["started"]


def detail(client, fid):
    return client.get(f"/api/findings/{fid}").json()


@given("a workspace containing an allowed file and a link to an off-root sentinel")
def workspace_files(workspace, tmp_path):
    outside = tmp_path / "sentinel.txt"
    outside.write_text(OUTSIDE_TEXT, encoding="utf-8")
    root = workspace.repo("shop-api").root
    (root / "allowed.txt").write_text(ALLOWED_TEXT, encoding="utf-8")
    try:
        (root / "linked.txt").symlink_to(outside)
    except OSError as exc:
        pytest.skip(f"Symlinks are unavailable: {exc}")


@when("a scripted judge requests both files through its code tools", target_fixture="tool_transcript")
def read_workspace(workspace):
    class ReadingJudge(MockConversation):
        async def send(self):
            if self.step < 2:
                path = ("linked.txt", "allowed.txt")[self.step]
                return self._call("read_file", {"repo": "shop-api", "path": path})
            return self._call(self.finish, {"ok": True})

    finish = llm.ToolSpec("submit_check", "", {"type": "object", "properties": {"ok": {"type": "boolean"}},
                                             "required": ["ok"]})
    conversation = ReadingJudge("careful", "", "", [finish])
    return asyncio.run(llm.run_loop(conversation, judge._executor(workspace), finish, max_tool_calls=2)).transcript


@then("the off-root read is refused and the allowed file is returned")
def scoped_read(tool_transcript):
    refused, allowed = tool_transcript
    assert refused["error"] and "outside the repository" in refused["preview"]
    assert OUTSIDE_TEXT not in json.dumps(tool_transcript)
    assert not allowed["error"] and ALLOWED_TEXT in allowed["preview"]


@pytest.fixture
def clone_process(monkeypatch):
    class FakeClone:
        returncode = 0
        timeout = False
        killed = False

        def kill(self):
            self.killed = True

        async def communicate(self):
            if self.timeout:
                await asyncio.Future()
            return b"", b""

    process = FakeClone()

    async def spawn(*args, **_kwargs):
        assert args[0] == "git" and "clone" in args and args[-2] == REPO_URL
        staging = Path(args[-1])
        (staging / ".git").mkdir(parents=True)
        (staging / ".git" / "HEAD").write_text(COMMIT, encoding="utf-8")
        (staging / "new.txt").write_text("new snapshot", encoding="utf-8")
        return process

    monkeypatch.setattr(repos.asyncio, "create_subprocess_exec", spawn)
    return process


def repo_row(client, pid, rid, status):
    end = time.monotonic() + 5
    while time.monotonic() < end:
        rows = client.get(f"/api/projects/{pid}").json()["repos"]
        for row in rows:
            if row["id"] == rid and row["status"] == status:
                return row
        time.sleep(0.01)
    pytest.fail(f"Repository {rid} did not reach {status}")


@given("a previously synchronized repository", target_fixture="snapshot")
def previous_snapshot(client):
    project, _, _ = make_project(client)
    pid = project["id"]
    repo = client.store.add_repo(pid, "synced", REPO_URL, "", "")
    rid = repo["id"]
    client.store.update_repo(rid, status="ready", detail="previous", commit_sha="previous")
    path = repo_dir(client.settings.data_dir, rid)
    path.mkdir()
    (path / "previous.txt").write_text("previous snapshot", encoding="utf-8")
    return pid, rid, path


@when("its clone subprocess times out during a resync")
def timeout_resync(client, snapshot, clone_process, monkeypatch):
    _, rid, _ = snapshot
    clone_process.timeout = True
    monkeypatch.setattr(app, "clone", partial(repos.clone, time_limit=0.02))
    assert client.post(f"/api/repos/{rid}/sync", json={}).json() == {"started": True}


@then("the repository reports an error and preserves its previous snapshot")
def preserve_snapshot(client, snapshot, clone_process):
    pid, rid, path = snapshot
    row = repo_row(client, pid, rid, "error")
    assert row["detail"] == "Cloning took too long" and row["commit_sha"] == "previous"
    assert clone_process.killed
    assert (path / "previous.txt").read_text(encoding="utf-8") == "previous snapshot"
    assert not path.with_name(path.name + ".tmp").exists()


@then("another resync can replace it")
def retry_resync(client, snapshot, clone_process):
    pid, rid, path = snapshot
    clone_process.timeout = False
    assert client.post(f"/api/repos/{rid}/sync", json={}).json() == {"started": True}
    assert repo_row(client, pid, rid, "ready")["commit_sha"] == COMMIT
    assert (path / "new.txt").is_file() and not (path / "previous.txt").exists()


@given("a project and a clone subprocess that produces a known snapshot", target_fixture="repo_project")
def repo_project(client, clone_process):
    return make_project(client)[0]["id"]


@when("a repository is added, labeled and removed through the API", target_fixture="repo_changes")
def repo_changes(client, repo_project):
    response = client.post(f"/api/projects/{repo_project}/repos", json={"url": REPO_URL, "role": "Old role"})
    assert response.status_code == 200, response.text
    rid = response.json()["id"]
    ready = repo_row(client, repo_project, rid, "ready")
    labeled = client.put(f"/api/repos/{rid}", json={"role": "Updated role"})
    removed = client.delete(f"/api/repos/{rid}")
    return ready, labeled, removed


@then("the API reports the stored commit and role before removing the clone")
def repo_removed(client, repo_project, repo_changes):
    ready, labeled, removed = repo_changes
    rid = ready["id"]
    assert ready["commit_sha"] == COMMIT and ready["detail"] == "1 files"
    assert labeled.json()["role"] == "Updated role"
    assert removed.json() == {"deleted": True}
    assert rid not in {row["id"] for row in client.get(f"/api/projects/{repo_project}").json()["repos"]}
    assert not repo_dir(client.settings.data_dir, rid).exists()


@given("two scripted judges with conflicting initial verdicts", target_fixture="disagreement")
def disagreement(workspace):
    profiles = [{"id": persona, "label": persona, "model": persona, "provider": "mock",
                 "options": {"persona": persona}} for persona in ("careful", "skeptical")]
    finding = {**FINDING, "title": "Banner finding", "path": "app/admin.py", "line": 9}
    return partial(judge.adjudicate, finding, {}, *profiles, workspace, SimpleNamespace(enable_mock=True),
                   no_progress)


async def no_progress(_line):
    pass


@when("one judge fails during rebuttal and the other stands by its verdict", target_fixture="failed_rebuttal")
def fail_rebuttal(monkeypatch, disagreement):
    send = MockConversation.send

    async def fail_second(self):
        if self.rebuttal and self.persona == "skeptical":
            raise LLMError(f"rebuttal unavailable: {KEY}")
        return await send(self)

    remember_secret(KEY)
    monkeypatch.setattr(MockConversation, "send", fail_second)
    return asyncio.run(disagreement())


@then("the initial verdict survives and the finding needs human review")
def retained_verdict(failed_rebuttal):
    challenger = failed_rebuttal["challenger"]
    assert challenger["rebuttal"]["verdict"] is None
    assert not challenger["error"] and challenger["rebuttal"]["error"] == "rebuttal unavailable: [redacted]"
    assert challenger["verdict"] == challenger["rebuttal"]["initial"]
    assert failed_rebuttal["consensus"]["label"] == "needs_review"
    assert failed_rebuttal["consensus"]["confidence"] is None


@when("the skeptical judge changes its verdict during rebuttal", target_fixture="resolved_rebuttal")
def converge(monkeypatch, disagreement):
    send = MockConversation.send

    async def change_verdict(self):
        in_rebuttal = self.rebuttal
        reply = await send(self)
        if in_rebuttal:
            call = reply.calls[0]
            if self.persona == "skeptical":
                reply.calls[0] = replace(call, args={**call.args, "verdict": "true_positive", "tp_probability": 75})
            return replace(reply, text="Reassessed the fixture evidence")
        return reply

    monkeypatch.setattr(MockConversation, "send", change_verdict)
    return asyncio.run(disagreement())


@then("both initial verdicts and rebuttal transcripts are retained and consensus is reached")
def resolved_verdict(resolved_rebuttal):
    assert resolved_rebuttal["rebuttal_round"]
    for role, initial in (("champion", "true_positive"), ("challenger", "false_positive")):
        rebuttal = resolved_rebuttal[role]["rebuttal"]
        assert rebuttal["initial"]["verdict"] == initial
        assert rebuttal["transcript"] == [{"type": "note", "text": "Reassessed the fixture evidence"}]
    consensus = resolved_rebuttal["consensus"]
    assert (consensus["label"], consensus["agreement"], consensus["confidence"]) == ("true_positive", "agree", 68)


@given("an adjudication held open by a provider double", target_fixture="held_job")
def held_job(client, monkeypatch):
    pid = make_project(client)[0]["id"]
    fid = add_finding(client, pid)
    entered, release = Event(), Event()
    send = MockConversation.send

    async def hold(self):
        entered.set()
        assert await asyncio.to_thread(release.wait, 5), "test did not release the provider"
        return await send(self)

    monkeypatch.setattr(MockConversation, "send", hold)
    try:
        assert adjudicate(client, fid) == 1
        assert entered.wait(5), "provider was not reached"
        yield pid, fid, release
    finally:
        release.set()


@when("the same finding is submitted again", target_fixture="duplicate_started")
def duplicate_request(client, held_job):
    _, fid, _ = held_job
    return adjudicate(client, fid)


@then("no duplicate starts and the original can finish")
def original_finishes(client, held_job, duplicate_started):
    pid, fid, release = held_job
    assert duplicate_started == 0
    release.set()
    assert wait(client, pid)[0]["status"] == "done"
    assert len(detail(client, fid)["adjudications"]) == 1


@given("two mock judges that initially fail", target_fixture="broken_judges")
def broken_judges(client, monkeypatch):
    pid = make_project(client)[0]["id"]
    fid = add_finding(client, pid)
    state = {"fail": True}
    send = MockConversation.send

    async def fail(self):
        if state["fail"]:
            raise LLMError(f"judge unavailable: {KEY}")
        return await send(self)

    remember_secret(KEY)
    monkeypatch.setattr(MockConversation, "send", fail)
    return pid, fid, state


@when("adjudication fails and the restored judges retry pending findings", target_fixture="retry")
def retry_pending(client, broken_judges):
    pid, fid, state = broken_judges
    assert adjudicate(client, fid) == 1
    failed = wait(client, pid)[0]
    before_retry = client.get("/api/status").json()["running"]
    state["fail"] = False
    assert client.post(f"/api/projects/{pid}/adjudicate", json={"scope": "pending"}).json() == {"started": 1}
    return failed, before_retry, wait(client, pid)[0], detail(client, fid)["adjudications"]


@then("the failed run is safe to display and the retry completes")
def retried(retry):
    failed, running, latest, history = retry
    assert failed["status"] == "failed" and failed["label"] is None
    assert not running and latest["status"] == "done"
    assert [entry["status"] for entry in history] == ["done", "failed"]
    assert "judge unavailable" in history[1]["error"]
    assert KEY not in json.dumps(history)


@pytest.fixture
def key_model(client, tmp_path):
    client.settings.env_file = tmp_path / ".env"
    client.settings.env_file.write_text("PORT=5230\nMY_API_KEY=preexisting-key\n", encoding="utf-8")
    created = client.post("/api/models", json={**MODEL, "api_key": KEY})
    assert created.status_code == 200, created.text
    model = created.json()
    return model


@given("a model with its own app-made key")
def app_made_key(key_model):
    assert key_model["key"]["app_made"] and key_model["key"]["set"]


@when("replacing the environment file fails during key rotation", target_fixture="rotation")
def fail_replace(client, key_model, monkeypatch):
    path = client.settings.env_file
    before = path.read_bytes()
    real_replace = os.replace

    def deny_env_replace(src, dst):
        if dst == path:
            raise PermissionError("synthetic write failure")
        return real_replace(src, dst)

    monkeypatch.setattr(keys.os, "replace", deny_env_replace)
    response = client.put(f"/api/models/{key_model['id']}", json={**MODEL, "label": "Changed", "api_key": NEW_KEY})
    return before, response


@then("the API reports a safe error and all previous key state remains intact")
def intact_key(client, key_model, rotation):
    before, response = rotation
    path = client.settings.env_file
    name = key_model["key"]["env"]
    assert response.status_code == 500 and "permissions" in response.json()["error"]
    assert KEY not in response.text and NEW_KEY not in response.text
    assert path.read_bytes() == before and not list(path.parent.glob(".env.*.tmp"))
    assert name in client.store.app_keys() and client.settings.model_key(name) == KEY
    assert client.get("/api/models").json()["models"] == [key_model]


@given("two models sharing an app-made key", target_fixture="shared_models")
def shared_models(client, key_model):
    name = key_model["key"]["env"]
    response = client.post("/api/models", json={**MODEL, "label": "Borrower", "api_key_env": name})
    assert response.status_code == 200, response.text
    return key_model["id"], response.json()["id"], name


@when("the first model is repointed and the second model clears its key", target_fixture="released")
def release_shared(client, shared_models):
    first, second, name = shared_models
    rebound = client.put(f"/api/models/{first}", json={**MODEL, "api_key_env": "MY_API_KEY"})
    assert rebound.status_code == 200 and rebound.json()["key"]["env"] == "MY_API_KEY"
    assert name in client.store.app_keys()
    after_first = client.settings.env_file.read_text(encoding="utf-8")
    cleared = client.put(f"/api/models/{second}", json={**MODEL, "clear_key": True})
    assert cleared.status_code == 200 and not cleared.json()["key"]["own"]
    return after_first, client.settings.env_file.read_text(encoding="utf-8")


@then("the shared key is removed only after its last use and other settings remain")
def shared_cleanup(client, shared_models, released):
    _, _, name = shared_models
    first, last = released
    assert f"{name}={KEY}" in first and name not in last
    assert name not in client.store.app_keys()
    assert "PORT=5230" in last and "MY_API_KEY=preexisting-key" in last


def remediation_project(client):
    fixer = client.post("/api/models", json={"label": "Fixer", "provider": "mock", "model": "mock-fix"}).json()
    return make_project(client, remediator_id=fixer["id"])[0]["id"]


@given("a reviewer that requests changes but fails on re-review", target_fixture="revision_job")
def failing_reviewer(client, monkeypatch):
    pid = remediation_project(client)
    fid = add_finding(client, pid)
    repo = next(r for r in client.store.repos(pid) if r["name"] == "shop-api")
    checkout = repo_dir(client.settings.data_dir, repo["id"])
    original = (checkout / FINDING["path"]).read_bytes()
    send = MockConversation.send

    async def fail_revision(self):
        if self.rereview:
            raise LLMError("reviewer unavailable on re-review")
        return await send(self)

    monkeypatch.setattr(MockConversation, "send", fail_revision)
    return fid, checkout, original


@when("a mock remediator submits a revision", target_fixture="revised")
def revise(client, revision_job):
    fid, _, _ = revision_job
    assert client.post(f"/api/findings/{fid}/remediate", json={}).json() == {"started": 1}
    return wait_for(client, fid, "remediations")["remediations"][0]


@then("the revised patch is downloadable but not approved and the checkout is unchanged")
def revised_patch(client, revision_job, revised):
    _, checkout, original = revision_job
    assert revised["status"] == "done" and revised["outcome"] != "approved"
    assert revised["data"]["revision"]["error"] == "reviewer unavailable on re-review"
    assert revised["data"]["review"]["verdict"] == "request_changes"
    patch = client.get(f"/api/remediations/{revised['id']}/patch", params={"repo": "shop-api"})
    assert patch.status_code == 200 and "tests/test_mock_fix.py" in patch.text
    assert (checkout / FINDING["path"]).read_bytes() == original
    assert not (checkout / "tests/test_mock_fix.py").exists()


@given("two opposite adjudications overruled by a human", target_fixture="overruled")
def overrule(client):
    pid = remediation_project(client)
    positive = add_finding(client, pid)
    negative = add_finding(client, pid, path="app/search.py", line=8)
    assert client.post(f"/api/projects/{pid}/adjudicate", json={"scope": "pending"}).json() == {"started": 2}
    assert {r["id"]: r["label"] for r in wait(client, pid)} == {
        positive: "true_positive", negative: "false_positive",
    }
    for fid, label in ((positive, "false_positive"), (negative, "true_positive")):
        assert client.put(f"/api/findings/{fid}/review", json={"label": label}).status_code == 200
    return pid, positive, negative


@when("bulk remediation is requested for true positives", target_fixture="bulk")
def bulk_fixes(client, overruled):
    return client.post(f"/api/projects/{overruled[0]}/remediate", json={"scope": "true_positives"})


@then("only the human-confirmed finding receives a fix")
def override_honored(client, overruled, bulk):
    _, positive, negative = overruled
    assert bulk.json() == {"started": 1}
    assert wait_for(client, negative, "remediations")["remediations"][0]["status"] == "done"
    assert not detail(client, positive)["remediations"]


@given("one reviewed finding with a completed run and a newer failed run", target_fixture="reviewed_runs")
def historical_runs(client):
    project, champion, _ = make_project(client)
    pid, mid = project["id"], champion["id"]
    fid = add_finding(client, pid)
    client.store.set_review(fid, "true_positive")

    def complete(verdict):
        aid = client.store.start_adjudication(fid)
        client.store.update_adjudication(aid, status="done", label=verdict, data={
            "champion": {"model_id": mid, "model_label": "Careful", "verdict": {"verdict": verdict}},
            "consensus": {"label": verdict},
        })

    complete("true_positive")
    client.store.update_adjudication(client.store.start_adjudication(fid), status="failed")
    return pid, fid, complete


@when("its scores are read before and after a successful rerun and review clear", target_fixture="scores")
def read_scores(client, reviewed_runs):
    pid, fid, complete = reviewed_runs
    url = f"/api/projects/{pid}/scoreboard"
    first = client.get(url).json()
    complete("false_positive")
    next_ = client.get(url).json()
    assert client.put(f"/api/findings/{fid}/review", json={"label": None}).json() == {"review": None}
    return first, next_, client.get(url).json()


@then("the scoreboard selects the latest completed result and then excludes the cleared review")
def latest_scores(scores):
    first, next_, last = scores
    assert first["models"][0]["correct"] == 1 and first["consensus"]["accuracy"] == 100
    assert next_["models"][0]["dismissed_true_positives"] == 1 and next_["consensus"]["accuracy"] == 0
    assert last["models"] == [] and last["consensus"]["reviewed"] == 0


@given("a configured model whose mock provider rejects a probe", target_fixture="probe_model")
def probe_model(client, monkeypatch):
    async def fail(_self):
        raise LLMError(f"provider refused credentials: {KEY}")

    monkeypatch.setattr(MockConversation, "send", fail)
    remember_secret(KEY)
    return client.post("/api/models", json={"provider": "mock", "label": "Probe", "model": "mock-probe"}).json()["id"]


@when("the model test endpoint is called", target_fixture="probe")
def probe_request(client, probe_model):
    return client.post(f"/api/models/{probe_model}/test", json={})


@then("it reports a safe connectivity failure")
def safe_probe(probe):
    assert probe.status_code == 200 and probe.json()["ok"] is False
    assert "provider refused credentials" in probe.json()["error"] and KEY not in probe.text


@given("a built dashboard mounted by FastAPI with mock judges", target_fixture="dashboard")
def dashboard(settings):
    settings.static_dir = Path(__file__).resolve().parents[2] / "frontend" / "dist"
    if not (settings.static_dir / "index.html").is_file():
        if os.environ.get("ADJ_REQUIRE_DASHBOARD") == "1":
            pytest.fail("Build frontend/dist before running the packaged-dashboard scenario")
        pytest.skip("Build frontend/dist to exercise the packaged-dashboard scenario")
    site = app.create_app(settings)
    with TestClient(site, base_url="http://localhost:5230") as client:
        client.store, client.settings = site.state.store, settings
        yield client


@when("a finding is added and adjudicated through the same server that delivers the dashboard",
      target_fixture="packaged_finding")
def packaged_adjudication(dashboard):
    home = dashboard.get("/")
    scripts = re.findall(r'<script\b[^>]*\bsrc="(/assets/[^"]+\.js)"', home.text)
    pid = make_project(dashboard)[0]["id"]
    fid = add_finding(dashboard, pid)
    assert adjudicate(dashboard, fid) == 1
    return home, scripts, wait(dashboard, pid)[0], fid


@then("the dashboard and its bundle are served and the finding detail contains both verdicts")
def packaged_result(dashboard, packaged_finding):
    home, scripts, row, fid = packaged_finding
    assert home.status_code == 200 and "text/html" in home.headers["content-type"]
    assert len(scripts) == 1
    bundle = dashboard.get(scripts[0])
    assert bundle.status_code == 200 and "javascript" in bundle.headers["content-type"]
    assert bundle.content
    reloaded = dashboard.get(f"/#/f/{fid}")
    assert reloaded.status_code == 200 and reloaded.content == home.content
    assert row["status"] == "done"
    judges = detail(dashboard, fid)["adjudications"][0]["data"]
    assert all(judges[role]["verdict"]["verdict"] == row["label"] for role in ("champion", "challenger"))
