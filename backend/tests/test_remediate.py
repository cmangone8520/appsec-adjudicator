"""Remediation: applying edits, patches that git accepts, the remediator/reviewer flow, and the API."""

import asyncio
import shutil
import sqlite3
import subprocess
import time

import pytest

from adjudicator.llm.base import LLMError
from adjudicator.remediate import apply_edits, pick_reviewer, remediate
from adjudicator.store import Store
from conftest import FIXTURES, install_fixture_repos

SQL_LINE = '    query = f"SELECT id, name, email FROM users WHERE id = \'{user_id}\'"'
SAFE_LINE = '    query = "SELECT id, name, email FROM users WHERE id = ?"'


def edit(old, new, path="app/users.py", repo="shop-api"):
    return {"repo": repo, "path": path, "old_text": old, "new_text": new, "explanation": ""}


# ---------- applying edits ----------

def test_edits_apply_and_produce_a_patch_git_accepts(workspace, tmp_path):
    patch, problem = apply_edits(workspace, [
        edit(SQL_LINE, SAFE_LINE),
        edit("    return conn.execute(query).fetchone()", "    return conn.execute(query, (user_id,)).fetchone()"),
        edit("", "from app.users import get_user\n\n\ndef test_quote_is_data():\n    get_user(\"1' OR '1'='1\")",
             path="tests/test_injection.py"),
    ])
    assert problem == ""
    view = patch.view()
    assert set(view["patches"]) == {"shop-api"}
    assert {(f["path"], f["status"]) for f in view["files"]} == {("app/users.py", "modified"),
                                                                ("tests/test_injection.py", "added")}
    diff = view["patches"]["shop-api"]
    assert "diff --git a/app/users.py b/app/users.py" in diff and "new file mode 100644" in diff
    assert "\\ No newline at end of file" in diff, "the new file has no final newline"
    assert (workspace.repo("shop-api").root / "app/users.py").read_text().count("f\"SELECT") == 1, \
        "the clone itself is never changed"

    if not shutil.which("git"):
        pytest.skip("git isn't installed")
    copy = tmp_path / "checkout"
    shutil.copytree(FIXTURES / "shop-api", copy)
    (copy / "fix.patch").write_text(diff)
    subprocess.run(["git", "init", "-q"], cwd=copy, check=True)
    result = subprocess.run(["git", "apply", "--check", "fix.patch"], cwd=copy, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    subprocess.run(["git", "apply", "fix.patch"], cwd=copy, check=True)
    assert SAFE_LINE in (copy / "app/users.py").read_text()


def test_edit_problems_are_explained(workspace):
    cases = [
        ([edit("not in the file", "x")], "occurs 0 times"),
        ([edit("    8      query = f\"SELECT", "x")], "line numbers"),
        ([edit("conn", "x")], "occurs 4 times"),
        ([edit("", "x")], "old_text is empty, but the file exists"),
        ([edit("a", "b", path="app/missing.py")], "doesn't exist"),
        ([edit("a", "b", path="app")], "directory"),
        ([edit("a", "b", path="../../etc/passwd")], "outside the repository"),
        ([edit("", "x", path=".git/hooks/post-checkout")], "outside the repository"),
        ([edit("a", "b", repo="nope")], "No repository named"),
        ([edit("same", "same")], "the same"),
        ([], "no edits"),
    ]
    for edits, expected in cases:
        _patch, problem = apply_edits(workspace, edits)
        assert expected in problem, (edits, problem)


def test_windows_line_endings_are_kept(workspace):
    f = workspace.repo("shop-api").root / "app/crlf.py"
    f.write_bytes(b"def a():\r\n    return 1\r\n")
    patch, problem = apply_edits(workspace, [edit("def a():\n    return 1", "def a():\n    return 2",
                                                  path="app/crlf.py")])
    assert problem == ""
    assert patch.changes[("shop-api", "app/crlf.py")].updated == "def a():\r\n    return 2\r\n"


def test_edits_to_the_same_file_apply_in_order(workspace):
    patch, problem = apply_edits(workspace, [edit(SQL_LINE, "    query = 1"), edit("    query = 1", "    query = 2")])
    assert problem == "" and "    query = 2" in patch.changes[("shop-api", "app/users.py")].updated


# ---------- remediator and reviewer ----------

def profile(mid, persona="careful", **options):
    return {"id": mid * 12, "label": f"Mock {mid}", "provider": "mock", "model": f"mock-{mid}",
            "options": {"persona": persona, **options}}


class S:
    enable_mock = True


FINDING = {"title": "SQL injection in get_user", "severity": "high", "cwe": "CWE-89", "repo": "shop-api",
           "path": "app/users.py", "line": 8, "description": "user_id reaches execute()"}


def run(workspace, remediator, reviewer, guidance=""):
    lines = []

    async def progress(s):
        lines.append(s)
    data = asyncio.run(remediate(FINDING, {"remediation_guidance": guidance}, None, remediator, reviewer, workspace,
                                 S(), progress))
    data["progress"] = lines
    return data


def test_fix_approved(workspace):
    d = run(workspace, profile("a"), profile("b"))
    assert d["outcome"] == "approved" and d["revision"] is None
    assert "# mock fix" in d["patches"]["shop-api"]
    assert d["review"]["fixes_vulnerability"] == "yes" and d["reviewer"]["model_label"] == "Mock b"
    assert [t["name"] for t in d["remediator"]["transcript"] if t["type"] == "tool"] == ["read_file"]


def test_changes_requested_then_revised(workspace):
    d = run(workspace, profile("a"), profile("b", "skeptical"))
    assert d["revision"]["review"]["verdict"] == "request_changes"
    assert "tests/test_mock_fix.py" not in d["revision"]["patches"]["shop-api"]
    assert "tests/test_mock_fix.py" in d["patches"]["shop-api"], "the revised fix adds the requested test"
    assert d["outcome"] == "approved"
    assert any("revising" in p for p in d["progress"])


def test_edits_that_dont_apply_are_sent_back(workspace):
    d = run(workspace, profile("a", bad_first_edit=True), None)
    assert d["outcome"] == "unreviewed" and "# mock fix" in d["patches"]["shop-api"]
    assert any(t["type"] == "note" and "occurs 0 times" in t["text"] for t in d["remediator"]["transcript"])


def test_failures(workspace):
    with pytest.raises(LLMError, match="down"):
        run(workspace, profile("a", fail="down"), profile("b"))
    d = run(workspace, profile("a"), profile("b", fail="reviewer down"))
    assert d["outcome"] == "unreviewed" and d["reviewer"]["error"] == "reviewer down"


def test_reviewer_choice():
    claude = {"id": "1", "provider": "anthropic", "model": "claude-opus-5-5", "options": {}}
    gpt = {"id": "2", "provider": "openai", "model": "gpt-x", "options": {}}
    gpt2 = {"id": "3", "provider": "openai", "model": "gpt-y", "options": {}}
    assert pick_reviewer(gpt, [gpt2, claude]) is claude, "a different vendor is preferred"
    assert pick_reviewer(gpt, [gpt2, None]) is gpt2
    assert pick_reviewer(gpt, [dict(gpt), None]) is None, "the same model never reviews itself"


# ---------- API ----------

def wait_for(client, fid, key, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        f = client.get(f"/api/findings/{fid}").json()
        items = f[key]
        if items and items[0]["status"] in ("done", "failed"):
            return f
        time.sleep(0.05)
    raise AssertionError(f"{key} didn't finish")


def test_remediation_api(client):
    post = client.post
    a = post("/api/models", json={"label": "Careful", "provider": "mock", "model": "mock-careful"}).json()
    b = post("/api/models", json={"label": "Skeptic", "provider": "mock", "model": "mock-skeptic",
                                  "persona": "skeptical"}).json()
    fixer = post("/api/models", json={"label": "Fixer", "provider": "mock", "model": "mock-fixer"}).json()
    p = post("/api/projects", json={"name": "Shop", "champion_id": a["id"], "challenger_id": b["id"]}).json()
    pid = p["id"]
    install_fixture_repos(client.store, client.settings, pid)
    for r in client.store.repos(pid):
        client.store.update_repo(r["id"], commit_sha=f"{r['name']}-commit")
    sqli = post(f"/api/projects/{pid}/findings", json={"title": "SQLi", "repo": "shop-api", "path": "app/users.py",
                                                       "line": 8}).json()
    safe = post(f"/api/projects/{pid}/findings",
                json={"title": "Safe search", "path": "app/search.py", "line": 9}).json()

    assert post(f"/api/findings/{sqli['id']}/remediate", json={}).status_code == 400, "no remediator chosen yet"
    p = client.put(f"/api/projects/{pid}", json={
        "name": "Shop", "champion_id": a["id"], "challenger_id": b["id"], "remediator_id": fixer["id"],
        "remediation_guidance": "Use parameterised queries. No new dependencies."}).json()
    assert p["remediator"]["label"] == "Fixer" and p["remediation_guidance"].startswith("Use parameterised")

    post(f"/api/projects/{pid}/adjudicate", json={"scope": "all"})
    wait_for(client, sqli["id"], "adjudications")
    wait_for(client, safe["id"], "adjudications")
    assert post(f"/api/findings/{safe['id']}/remediate", json={}).status_code == 400, "false positives aren't fixed"

    assert post(f"/api/projects/{pid}/remediate", json={"scope": "true_positives"}).json() == {"started": 1}
    f = wait_for(client, sqli["id"], "remediations")
    rem = f["remediations"][0]
    assert rem["status"] == "done" and rem["outcome"] == "approved"
    assert rem["data"]["reviewer"]["model_label"] == "Skeptic", "the judge from a different family reviews the fix"
    assert rem["data"]["revision"]["review"]["verdict"] == "request_changes", "it asked for a test first"
    assert rem["data"]["guidance"].startswith("Use parameterised")
    targets = rem["data"]["targets"]
    assert list(targets) == ["shop-api"], "only changed repositories"
    assert targets["shop-api"]["commit"] == "shop-api-commit", "the commit it was cloned at"
    assert targets["shop-api"]["repo_id"] and targets["shop-api"]["url"]
    row = next(r for r in client.get(f"/api/projects/{pid}/findings").json()["findings"] if r["id"] == sqli["id"])
    assert row["remediation_outcome"] == "approved"
    assert post(f"/api/projects/{pid}/remediate", json={"scope": "true_positives"}).status_code == 400, \
        "findings that already have a fix aren't redone in bulk"

    patch = client.get(f"/api/remediations/{rem['id']}/patch", params={"repo": "shop-api"})
    assert patch.status_code == 200 and patch.text.startswith("diff --git a/app/users.py")
    assert "attachment" in patch.headers["content-disposition"]
    assert patch.headers["content-type"].startswith("text/x-diff")
    assert client.get(f"/api/remediations/{rem['id']}/patch", params={"repo": "gateway"}).status_code == 404

    decided = client.put(f"/api/remediations/{rem['id']}/decision",
                         json={"decision": "accepted", "note": "Merged"}).json()
    assert decided["decision"] == "accepted"
    assert client.put(f"/api/remediations/{rem['id']}/decision", json={"decision": "maybe"}).status_code == 400

    md = client.get(f"/api/projects/{pid}/report.md").text
    assert "Proposed fix (Fixer)" in md and "Approved by the reviewer" in md and "Decision: accepted" in md
    assert client.delete(f"/api/models/{fixer['id']}").status_code == 409, "the remediator is in use"


def test_old_databases_are_migrated(tmp_path):
    data = tmp_path / "data"
    data.mkdir()
    db = sqlite3.connect(data / "adjudicator.db")
    db.execute("CREATE TABLE projects (id TEXT PRIMARY KEY, name TEXT NOT NULL, fp_definition TEXT NOT NULL "
               "DEFAULT '', champion_id TEXT, challenger_id TEXT, created_at TEXT NOT NULL)")
    db.execute("INSERT INTO projects VALUES ('aaaaaaaaaaaa', 'Old', '', NULL, NULL, '2026-01-01')")
    db.commit()
    db.close()
    store = Store(data)
    p = store.project("aaaaaaaaaaaa")
    assert p["remediator_id"] is None and p["remediation_guidance"] == ""
    store.save_project({**p, "remediation_guidance": "Use helpers"})
    assert store.project("aaaaaaaaaaaa")["remediation_guidance"] == "Use helpers"
