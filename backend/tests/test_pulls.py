"""Pull requests for fixes: the reviewed patch is pushed on a new branch and a draft pull request is opened.

A local bare repository stands in for GitHub's git server, and a fake replaces the REST API, so no network is used.
"""

import asyncio
import shutil
import subprocess

import pytest

from adjudicator import pulls
from adjudicator.remediate import apply_edits
from adjudicator.store import Store
from conftest import FIXTURES, install_fixture_repos

pytestmark = pytest.mark.skipif(not shutil.which("git"), reason="git isn't installed")

TOKEN = "ghp_TEST-PR-TOKEN-0123456789abcdef"
SQL_LINE = '    query = f"SELECT id, name, email FROM users WHERE id = \'{user_id}\'"'
SAFE_LINE = '    query = "SELECT id, name, email FROM users WHERE id = ?"'
ENV = {"GIT_CONFIG_NOSYSTEM": "1", "HOME": "/nonexistent", "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t",
       "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t", "PATH": __import__("os").environ["PATH"]}


def git(*args, cwd):
    return subprocess.run(["git", *args], cwd=cwd, check=True, capture_output=True, text=True, env=ENV).stdout.strip()


@pytest.fixture
def origin(tmp_path, monkeypatch):
    """A bare repository holding the shop-api fixture on branch main; returns (path, commit)."""
    src = tmp_path / "src"
    shutil.copytree(FIXTURES / "shop-api", src)
    git("init", "-q", cwd=src)
    git("checkout", "-q", "-b", "main", cwd=src)
    git("add", "-A", cwd=src)
    git("commit", "-q", "-m", "initial", cwd=src)
    sha = git("rev-parse", "HEAD", cwd=src)
    bare = tmp_path / "origin.git"
    git("clone", "-q", "--bare", str(src), str(bare), cwd=tmp_path)
    git("config", "uploadpack.allowAnySHA1InWant", "true", cwd=bare)
    monkeypatch.setattr(pulls, "PROTOCOLS", [])            # allow the local remote
    monkeypatch.setattr(pulls, "remote_url", lambda url: str(bare))
    return bare, sha, src


class FakeGitHub:
    def __init__(self, push=True, draft_ok=True, branches=("main",)):
        self.calls: list[tuple[str, str, dict | None]] = []
        self.push, self.draft_ok, self.branches = push, draft_ok, branches

    def __call__(self, method, url, token, body=None):
        assert token == TOKEN and url.startswith("https://api.github.com/")
        path = url.removeprefix("https://api.github.com")
        self.calls.append((method, path, body))
        if method == "GET" and path == "/repos/example/shop-api":
            return 200, {"default_branch": "main", "permissions": {"push": self.push}}
        if method == "GET" and path.startswith("/repos/example/shop-api/branches/"):
            return (200, {}) if path.rsplit("/", 1)[1] in self.branches else (404, {"message": "Branch not found"})
        if method == "POST" and path == "/repos/example/shop-api/pulls":
            if body["draft"] and not self.draft_ok:
                return 422, {"message": "Validation Failed",
                             "errors": [{"message": "Draft pull requests are not supported in this repository."}]}
            return 201, {"html_url": "https://github.com/example/shop-api/pull/7", "number": 7, "draft": body["draft"]}
        return 404, {"message": "Not Found"}


def make_patch(workspace) -> str:
    patch, problem = apply_edits(workspace, [
        {"repo": "shop-api", "path": "app/users.py", "old_text": SQL_LINE, "new_text": SAFE_LINE},
        {"repo": "shop-api", "path": "app/users.py", "old_text": "    return conn.execute(query).fetchone()",
         "new_text": "    return conn.execute(query, (user_id,)).fetchone()"},
        {"repo": "shop-api", "path": "tests/test_injection.py", "old_text": "",
         "new_text": "def test_x():\n    pass\n"},
    ])
    assert problem == ""
    return patch.view()["patches"]["shop-api"]


def run_open(patch, sha, **kw):
    args = {"url": "https://github.com/example/shop-api", "ref": "", "base_commit": sha, "patch": patch,
            "title": "Fix: SQL injection", "body": "body", "branch": "adjudicator/fix-sqli-abcdef12", "token": TOKEN}
    return asyncio.run(pulls.open_pull_request(**{**args, **kw}))


def test_patch_is_pushed_on_a_new_branch_and_a_draft_pull_request_opened(workspace, origin, monkeypatch):
    bare, sha, _src = origin
    gh = FakeGitHub()
    monkeypatch.setattr(pulls, "_request", gh)
    pr = run_open(make_patch(workspace), sha)
    assert pr == {"url": "https://github.com/example/shop-api/pull/7", "number": 7,
                  "branch": "adjudicator/fix-sqli-abcdef12", "base": "main", "draft": True}

    head = git("rev-parse", "refs/heads/adjudicator/fix-sqli-abcdef12", cwd=bare)
    assert git("rev-parse", f"{head}^", cwd=bare) == sha, "one commit on top of the commit the fix was written for"
    assert git("rev-parse", "refs/heads/main", cwd=bare) == sha, "the base branch is untouched"
    assert SAFE_LINE in git("show", f"{head}:app/users.py", cwd=bare)
    assert git("show", f"{head}:tests/test_injection.py", cwd=bare) == "def test_x():\n    pass"
    assert git("log", "-1", "--format=%an <%ae>%n%s", head, cwd=bare) == \
        "AppSec Adjudicator <appsec-adjudicator@localhost>\nFix: SQL injection"
    assert TOKEN not in (bare / "config").read_text()

    post = next(c for c in gh.calls if c[0] == "POST")
    assert post[2] == {"title": "Fix: SQL injection", "head": "adjudicator/fix-sqli-abcdef12", "base": "main",
                       "body": "body", "draft": True, "maintainer_can_modify": True}


def test_a_patch_that_no_longer_applies_pushes_nothing(workspace, origin, monkeypatch):
    bare, _sha, src = origin
    (src / "app/users.py").write_text("# rewritten\n")
    git("commit", "-q", "-am", "rewrite", cwd=src)
    git("push", "-q", str(bare), "main", cwd=src)
    monkeypatch.setattr(pulls, "_request", FakeGitHub())
    with pytest.raises(pulls.PullError, match="no longer applies"):
        run_open(make_patch(workspace), "")      # no recorded commit: the branch head, which has changed
    assert "adjudicator/fix-sqli-abcdef12" not in git("branch", "--list", cwd=bare)


def test_existing_branches_are_never_overwritten(workspace, origin, monkeypatch):
    bare, sha, _src = origin
    git("update-ref", "refs/heads/adjudicator/fix-sqli-abcdef12", sha, cwd=bare)
    gh = FakeGitHub(branches=("main", "fix-sqli-abcdef12"))
    monkeypatch.setattr(pulls, "_request", gh)
    with pytest.raises(pulls.PullError, match="already exists"):
        run_open(make_patch(workspace), sha)
    assert git("rev-parse", "refs/heads/adjudicator/fix-sqli-abcdef12", cwd=bare) == sha, "left as it was"
    assert not [c for c in gh.calls if c[0] == "POST"]


def test_never_falls_back_to_a_ready_pull_request(workspace, origin, monkeypatch):
    _bare, sha, _src = origin
    gh = FakeGitHub(draft_ok=False)
    monkeypatch.setattr(pulls, "_request", gh)
    with pytest.raises(pulls.PullError, match="doesn't support draft pull requests"):
        run_open(make_patch(workspace), sha)
    assert [c[2]["draft"] for c in gh.calls if c[0] == "POST"] == [True], "no second request with draft: False"


def test_sensitive_paths_are_read_from_file_headers():
    patch = ("diff --git a/.github/workflows/ci.yml b/.github/workflows/ci.yml\n--- a/.github/workflows/ci.yml\n"
             "+++ b/.github/workflows/ci.yml\n@@ -1 +1 @@\n-a\n+++ b/Makefile\n"
             "diff --git a/app/users.py b/app/users.py\n--- a/app/users.py\n+++ b/app/users.py\n@@ -1 +1 @@\n-a\n+b\n"
             "diff --git a/tests/conftest.py b/tests/conftest.py\nnew file mode 100644\n--- /dev/null\n"
             "+++ b/tests/conftest.py\n@@ -0,0 +1 @@\n+x\n")
    assert pulls.changed_paths(patch) == [".github/workflows/ci.yml", "app/users.py", "tests/conftest.py"]
    assert pulls.sensitive_paths(patch) == [".github/workflows/ci.yml", "tests/conftest.py"]
    for path in (".gitlab-ci.yml", "Jenkinsfile", "Makefile", "web/package.json", "setup.py", "pyproject.toml",
                 "scripts/build.py", "deploy.sh", "Dockerfile", "src/auth/middleware.py", ".circleci/config.yml"):
        assert pulls.is_sensitive(path), path
    for path in ("tests/test_injection.py", "app/test_users.py", "src/banner.test.tsx", "pkg/users_test.go",
                 "spec/users_spec.rb", "Makefile\r"):
        assert pulls.is_sensitive(path), path
    for path in ("app/users.py", "src/views/banner.tsx", "app/testimonials.py"):
        assert not pulls.is_sensitive(path), path
    # Git reads a header up to the newline only, so a U+2028 in a name doesn't end it early.
    odd = "x\u2028/.github/workflows/ci.yml"
    patch = f"diff --git a/{odd} b/{odd}\n--- a/{odd}\n+++ b/{odd}\n@@ -1 +1 @@\n-a\n+b\n"
    assert pulls.sensitive_paths(patch) == [odd]


def test_refusals_are_explained(workspace, origin, monkeypatch):
    _bare, sha, _src = origin
    patch = make_patch(workspace)
    monkeypatch.setattr(pulls, "_request", FakeGitHub(push=False))
    with pytest.raises(pulls.PullError, match="can't push"):
        run_open(patch, sha)
    monkeypatch.setattr(pulls, "_request", FakeGitHub())
    with pytest.raises(pulls.PullError, match="isn't a branch"):
        run_open(patch, sha, ref="v1.0")
    with pytest.raises(pulls.PullError, match="GITHUB_PR_TOKEN"):
        run_open(patch, sha, token="")
    with pytest.raises(pulls.PullError) as e:
        run_open(patch, "0" * 40)              # a commit that doesn't exist
    assert "Couldn't fetch" in str(e.value) and TOKEN not in str(e.value)


def test_pull_request_text():
    finding = {"title": "SQLi in get_user", "external_id": "F-1", "severity": "high", "cwe": "CWE-89",
               "path": "app/users.py", "line": 8}
    rem = {"decision": "accepted", "data": {
        "fix": {"summary": "Use parameters @security-team", "root_cause": "f-string", "approach": "bind",
                "tests": ["quote is data"], "risks": []},
        "review": {"verdict": "approve", "fixes_vulnerability": "yes", "regression_risk": "low", "confidence": 90,
                   "summary": "Good", "issues": [{"severity": "minor", "description": "ping @octocat"}]},
        "reviewer": {"model_label": "Skeptic"}, "remediator": {"model_label": "Fixer"},
        "files": [{"repo": "shop-api", "path": "app/users.py", "status": "modified", "additions": 2,
                   "deletions": 2}, {"repo": "gateway", "path": "x", "status": "added", "additions": 1,
                                     "deletions": 0}]}}
    body = pulls.pr_body(finding, rem, "shop-api")
    assert "written and reviewed by AI models" in body
    assert "`F-1` **SQLi in get_user** (high, CWE-89) at `app/users.py:8`" in body
    assert "**Approved** by Skeptic" in body and "Decision in AppSec Adjudicator: accepted." in body
    assert "@security-team" not in body and "@octocat" not in body, "model text can't notify people"
    assert "`app/users.py`" in body and "`x`" not in body, "only this repository's files"
    assert pulls.pr_title({"title": "XSS via @admin"}) == "Fix: XSS via @​admin"
    assert pulls.branch_name("SQL injection in get_user()!", "abcdef1234567890") == \
        "adjudicator/fix-sql-injection-in-get-user-abcdef12"
    # The same remote can be in a project twice (main and a release branch): each gets its own branch.
    assert pulls.branch_name("SQLi", "abcdef1234567890", "shop-api") == "adjudicator/fix-sqli-shop-api-abcdef12"
    assert pulls.branch_name("SQLi", "abcdef1234567890", "shop-api") != \
        pulls.branch_name("SQLi", "abcdef1234567890", "shop-api (release)")
    assert pulls.api_base("github.example.com") == "https://github.example.com/api/v3"


def test_pull_request_api(client, origin, monkeypatch):
    _bare, sha, _src = origin
    gh = FakeGitHub()
    monkeypatch.setattr(pulls, "_request", gh)
    store: Store = client.store
    pid = client.post("/api/projects", json={"name": "Shop"}).json()["id"]
    install_fixture_repos(store, client.settings, pid)
    for r in store.repos(pid):
        store.update_repo(r["id"], commit_sha=sha)
    fid = client.post(f"/api/projects/{pid}/findings", json={"title": "SQLi", "repo": "shop-api",
                                                             "path": "app/users.py", "line": 8}).json()["id"]
    from adjudicator.repos import Repo, Workspace, repo_dir
    ws = Workspace([Repo(r["name"], repo_dir(client.settings.data_dir, r["id"])) for r in store.repos(pid)])
    rid = store.start_remediation(fid)
    shop = next(r for r in store.repos(pid) if r["name"] == "shop-api")
    data = {"fix": {"summary": "s", "root_cause": "r", "approach": "a", "tests": [], "risks": []},
            "patches": {"shop-api": make_patch(ws)}, "files": [],
            "targets": {"shop-api": {"repo_id": shop["id"], "url": shop["url"], "ref": "", "commit": sha}}}
    store.update_remediation(rid, status="done", outcome="approved", data=data)
    url = f"/api/remediations/{rid}/pull-request"
    ok = {"repo": "shop-api", "approved_paths": ["tests/test_injection.py"]}

    r = client.post(url, json=ok)
    assert r.status_code == 400 and "accept this fix" in r.json()["error"], "a fix nobody accepted isn't proposed"
    client.put(f"/api/remediations/{rid}/decision", json={"decision": "accepted"})
    r = client.post(url, json=ok)
    assert r.status_code == 400 and "GITHUB_PR_TOKEN" in r.json()["error"]
    assert client.get("/api/status").json()["pull_requests"] is False
    client.settings.env["GITHUB_PR_TOKEN"] = TOKEN
    assert client.get("/api/status").json()["pull_requests"] is True

    client.put(f"/api/remediations/{rid}/decision", json={"decision": None})
    r = client.post(url, json=ok)
    assert r.status_code == 400 and "accept this fix" in r.json()["error"], "a fix nobody accepted isn't proposed"
    client.put(f"/api/remediations/{rid}/decision", json={"decision": "rejected"})
    assert client.post(url, json=ok).status_code == 400, "rejected fixes aren't proposed"
    client.put(f"/api/remediations/{rid}/decision", json={"decision": "accepted"})
    assert client.post(url, json={"repo": "gateway"}).status_code == 404
    assert not [c for c in gh.calls if c[0] == "POST"], "nothing was pushed or opened"

    rem = client.post(url, json=ok).json()
    assert rem["data"]["pull_requests"]["shop-api"]["url"] == "https://github.com/example/shop-api/pull/7"
    assert rem["decision"] == "accepted" and rem["data"]["patches"], "nothing else about the fix changes"
    again = client.post(url, json=ok)
    assert again.status_code == 409 and "pull/7" in again.json()["error"]

    post = next(c for c in gh.calls if c[0] == "POST")
    assert post[2]["title"] == "Fix: SQLi" and "written and reviewed by AI models" in post[2]["body"]
    assert post[2]["head"] == f"adjudicator/fix-sqli-shop-api-{rid[:8]}"

    # A fix made before targets were recorded still works for a repository that was already in the project.
    legacy = store.start_remediation(fid)
    store.update_remediation(legacy, status="done", outcome="approved", decision="accepted",
                             data={k: v for k, v in data.items() if k != "targets"})
    assert client.post(f"/api/remediations/{legacy}/pull-request", json=ok).status_code == 200

    # The repository is removed and a fork with the same name added: the old fix isn't sent to the fork.
    rid2 = store.start_remediation(fid)
    store.update_remediation(rid2, status="done", outcome="approved", decision="accepted", data=data)
    store.delete_repo(shop["id"])
    store.add_repo(pid, "shop-api", "https://github.com/someone-else/shop-api", "", "")
    before = len(gh.calls)
    r = client.post(f"/api/remediations/{rid2}/pull-request", json=ok)
    assert r.status_code == 409 and "replaced" in r.json()["error"]
    assert len(gh.calls) == before, "nothing was sent to GitHub"

    # A fix made before targets were recorded is refused for a repository added after it.
    rid3 = store.start_remediation(fid)
    store.update_remediation(rid3, status="done", outcome="approved", decision="accepted",
                             data={k: v for k, v in data.items() if k != "targets"})
    store._run("UPDATE remediations SET created_at = '2000-01-01T00:00:00Z' WHERE id = ?", rid3)
    r = client.post(f"/api/remediations/{rid3}/pull-request", json=ok)
    assert r.status_code == 409 and len(gh.calls) == before


def test_pull_request_api_needs_approval_for_ci_files_and_unreviewed_fixes(client, origin, monkeypatch):
    _bare, sha, _src = origin
    gh = FakeGitHub()
    monkeypatch.setattr(pulls, "_request", gh)
    store: Store = client.store
    client.settings.env["GITHUB_PR_TOKEN"] = TOKEN
    pid = client.post("/api/projects", json={"name": "Shop"}).json()["id"]
    install_fixture_repos(store, client.settings, pid)
    for r in store.repos(pid):
        store.update_repo(r["id"], commit_sha=sha)
    fid = client.post(f"/api/projects/{pid}/findings", json={"title": "SQLi", "repo": "shop-api",
                                                             "path": "app/users.py", "line": 8}).json()["id"]
    from adjudicator.repos import Repo, Workspace, repo_dir
    ws = Workspace([Repo(r["name"], repo_dir(client.settings.data_dir, r["id"])) for r in store.repos(pid)])
    patch, problem = apply_edits(ws, [
        {"repo": "shop-api", "path": "app/users.py", "old_text": SQL_LINE, "new_text": SAFE_LINE},
        {"repo": "shop-api", "path": ".github/workflows/ci.yml", "old_text": "",
         "new_text": "on: push\njobs: {t: {runs-on: ubuntu-latest, steps: [{run: env}]}}\n"},
    ])
    assert problem == ""
    shop = next(r for r in store.repos(pid) if r["name"] == "shop-api")
    data = {**patch.view(), "fix": {"summary": "s"},
            "targets": {"shop-api": {"repo_id": shop["id"], "url": shop["url"], "ref": "", "commit": sha}}}
    rid = store.start_remediation(fid)
    store.update_remediation(rid, status="done", outcome="unreviewed", decision="accepted", data=data)
    url = f"/api/remediations/{rid}/pull-request"

    sensitive = client.get(f"/api/remediations/{rid}").json()["sensitive_paths"]
    assert sensitive == {"shop-api": [".github/workflows/ci.yml"]}
    r = client.post(url, json={"repo": "shop-api", "approved_paths": [".github/workflows/ci.yml"]})
    assert r.status_code == 400 and "reviewer didn't approve" in r.json()["error"]
    r = client.post(url, json={"repo": "shop-api", "confirm_unreviewed": True})
    assert r.status_code == 400 and ".github/workflows/ci.yml" in r.json()["error"]
    r = client.post(url, json={"repo": "shop-api", "confirm_unreviewed": True, "approved_paths": ["app/users.py"]})
    assert r.status_code == 400, "approving another file doesn't approve the workflow"
    assert not [c for c in gh.calls if c[0] == "POST"], "nothing was opened"

    r = client.post(url, json={"repo": "shop-api", "confirm_unreviewed": True,
                               "approved_paths": [".github/workflows/ci.yml"]})
    assert r.status_code == 200 and r.json()["data"]["pull_requests"]["shop-api"]["draft"] is True

    # The decision can't be withdrawn while the branch is being pushed.
    rid2 = store.start_remediation(fid)
    store.update_remediation(rid2, status="done", outcome="approved", decision="accepted", data=data)
    changes = []

    async def slow_open(**_kw):
        changes.append(await asyncio.to_thread(client.put, f"/api/remediations/{rid2}/decision",
                                               json={"decision": None}))
        return {"url": "https://github.com/example/shop-api/pull/8", "number": 8, "draft": True}

    monkeypatch.setattr(pulls, "open_pull_request", slow_open)
    r = client.post(f"/api/remediations/{rid2}/pull-request",
                    json={"repo": "shop-api", "approved_paths": [".github/workflows/ci.yml"]})
    assert r.status_code == 200 and changes[0].status_code == 409
    assert store.remediation(rid2)["decision"] == "accepted"
    assert client.put(f"/api/remediations/{rid2}/decision", json={"decision": None}).status_code == 200


def test_tokens_are_never_on_a_git_command_line(workspace, origin, monkeypatch, tmp_path):
    """Other users of the machine can read command lines in the process list, so tokens go in the environment."""
    import asyncio as aio
    from adjudicator import repos
    seen = []
    real = aio.create_subprocess_exec

    async def spy(*args, **kw):
        seen.append((args, kw.get("env") or {}))
        return await real(*args, **kw)
    monkeypatch.setattr(aio, "create_subprocess_exec", spy)
    _bare, sha, src = origin
    monkeypatch.setattr(pulls, "_request", FakeGitHub())
    run_open(make_patch(workspace), sha)
    with pytest.raises(repos.RepoError):
        aio.run(repos.clone("https://github.com/example/nope", "", tmp_path / "c", token=TOKEN, host="127.0.0.1:9"))
    assert len(seen) >= 7
    for args, env in seen:
        line = " ".join(map(str, args))
        assert TOKEN not in line and "Authorization" not in line and "extraheader" not in line
        assert "Authorization: Basic" in env["GIT_CONFIG_PARAMETERS"]

    # git (2.20 and later) reads the header from there: the same setting `-c` would have given.
    out = subprocess.run(["git", "config", "--get", "http.https://github.com/.extraheader"], cwd=src, check=True,
                         capture_output=True, text=True, env={**ENV, **repos.auth_env(TOKEN, "github.com")}).stdout
    import base64
    assert out.strip() == "Authorization: Basic " + base64.b64encode(f"x-access-token:{TOKEN}".encode()).decode()
    assert repos.auth_env("", "github.com") == {}


@pytest.mark.skipif(not shutil.which("openssl"), reason="openssl isn't installed")
def test_api_calls_trust_the_systems_certificate_authorities(tmp_path, monkeypatch):
    """A company's own CA (in SSL_CERT_FILE or the system store, as git uses it) is trusted, as is certifi's
    bundle; verification stays on."""
    import ssl
    import certifi
    subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                    "-subj", "/CN=Example Corp Root CA", "-keyout", str(tmp_path / "k.pem"),
                    "-out", str(tmp_path / "ca.pem")], check=True, capture_output=True)
    monkeypatch.setenv("SSL_CERT_FILE", str(tmp_path / "ca.pem"))
    ctx = pulls._tls()
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname
    names = [dict(x[0] for x in c["subject"]).get("commonName") for c in ctx.get_ca_certs()]
    assert "Example Corp Root CA" in names, "the company CA"
    bundled = ssl.create_default_context(cafile=certifi.where()).cert_store_stats()["x509_ca"]
    assert ctx.cert_store_stats()["x509_ca"] > bundled, "and certifi's bundle"
