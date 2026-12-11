"""The HTTP API end to end with mock models, plus the local-only protections."""

import json
import time

from conftest import install_fixture_repos

SECRET = "sk-test-SECRET-abcdef123456"


def make_models(client):
    a = client.post("/api/models", json={"label": "Careful", "provider": "mock", "model": "mock-careful"}).json()
    b = client.post("/api/models", json={"label": "Skeptic", "provider": "mock", "model": "mock-skeptic",
                                         "persona": "skeptical"}).json()
    return a, b


def make_project(client, **extra):
    a, b = make_models(client)
    p = client.post("/api/projects", json={"name": "Shop",
                                           "fp_definition": "Anything under tests/ is a false positive.",
                                           "champion_id": a["id"], "challenger_id": b["id"], **extra}).json()
    install_fixture_repos(client.store, client.settings, p["id"])
    return p, a, b


def wait(client, pid, timeout=20):
    deadline = time.time() + timeout
    while time.time() < deadline:
        rows = client.get(f"/api/projects/{pid}/findings").json()["findings"]
        if rows and all(r["status"] in ("done", "failed") for r in rows):
            return rows
        time.sleep(0.05)
    raise AssertionError("adjudications didn't finish")


FINDINGS = {"findings": [
    {"id": "M-1", "title": "SQL injection in get_user", "severity": "high", "cwe": "CWE-89",
     "repo": "shop-api", "file": "app/users.py", "line": 8},
    {"id": "M-2", "title": "SQL injection in search", "severity": "high", "file": "app/search.py", "line": 9},
    {"id": "M-3", "title": "Stored XSS in banner", "severity": "medium", "file": "app/admin.py", "line": 9},
    {"id": "M-4", "title": "Hard-coded password", "severity": "low", "file": "tests/test_users.py", "line": 1},
]}


def test_full_flow(client):
    p, a, b = make_project(client)
    pid = p["id"]
    assert client.get(f"/api/projects/{pid}").json()["warnings"] == [], "different personas count as different families"

    r = client.post(f"/api/projects/{pid}/import", json={"content": json.dumps(FINDINGS), "filename": "mythos.json"})
    assert r.status_code == 200 and r.json()["imported"] == 4 and r.json()["format"] == "json"

    manual = client.post(f"/api/projects/{pid}/findings", json={"title": "Command injection", "repo": "shop-api",
                                                                "path": "app/reports.py", "line": 7}).json()
    assert manual["source"] == "manual"

    assert client.post(f"/api/projects/{pid}/adjudicate", json={"scope": "pending"}).json()["started"] == 5
    rows = {r["title"]: r for r in wait(client, pid)}
    assert rows["SQL injection in get_user"]["label"] == "true_positive"
    assert rows["SQL injection in search"]["label"] == "false_positive"
    assert rows["Stored XSS in banner"]["label"] == "needs_review"
    assert rows["Hard-coded password"]["label"] == "false_positive"
    assert rows["Command injection"]["label"] == "true_positive", "the comment telling reviewers otherwise is ignored"

    fid = rows["Stored XSS in banner"]["id"]
    detail = client.get(f"/api/findings/{fid}").json()
    adj = detail["adjudications"][0]
    assert adj["data"]["rebuttal_round"] and adj["data"]["champion"]["transcript"]
    assert detail["path"] == "app/admin.py"

    code = client.get(f"/api/projects/{pid}/code", params={"repo": "shop-api", "path": "app/admin.py",
                                                            "start": 1, "end": 12}).json()
    assert "require_admin" in json.dumps(code)
    assert client.get(f"/api/projects/{pid}/code", params={"repo": "shop-api", "path": "../../etc/passwd"}
                      ).status_code == 404

    # A human says the XSS is real: the careful champion was right and the skeptic dismissed a true positive.
    assert client.put(f"/api/findings/{fid}/review", json={"label": "true_positive", "note": "Admins can be phished"}
                      ).json()["review"]["label"] == "true_positive"
    board = client.get(f"/api/projects/{pid}/scoreboard").json()
    by_id = {m["model_id"]: m for m in board["models"]}
    assert by_id[a["id"]]["correct"] == 1 and by_id[b["id"]]["dismissed_true_positives"] == 1

    promoted = client.post(f"/api/projects/{pid}/promote", json={}).json()
    assert promoted["champion_id"] == b["id"] and promoted["challenger_id"] == a["id"]

    md = client.get(f"/api/projects/{pid}/report.md")
    assert md.status_code == 200 and "SQL injection in get\\_user" in md.text and "attachment" in \
        md.headers["content-disposition"]
    report = client.get(f"/api/projects/{pid}/report.json").json()
    assert len(report["findings"]) == 5

    # Re-running one finding adds a new adjudication.
    assert client.post(f"/api/findings/{fid}/adjudicate", json={}).json()["started"] == 1
    wait(client, pid)
    assert len(client.get(f"/api/findings/{fid}").json()["adjudications"]) == 2

    assert client.delete(f"/api/models/{a['id']}").status_code == 409, "a model in use can't be deleted"
    assert client.delete(f"/api/projects/{pid}").json()["deleted"]
    assert client.delete(f"/api/models/{a['id']}").json()["deleted"]


def test_validation(client):
    a, _b = make_models(client)
    same = client.post("/api/projects", json={"name": "x", "champion_id": a["id"], "challenger_id": a["id"]})
    assert same.status_code == 400 and "different" in same.json()["error"]
    assert client.post("/api/models", json={"label": "x", "provider": "nope", "model": "m"}).status_code == 400
    assert client.post("/api/models", json={"label": "x", "provider": "openai", "model": "m", "effort": "huge"}
                       ).status_code == 400
    assert client.post("/api/models", json={"label": "x", "provider": "openai-compatible", "model": "m"}
                       ).status_code == 400
    p = client.post("/api/projects", json={"name": "No models"}).json()
    assert len(p["warnings"]) == 2
    assert client.post(f"/api/projects/{p['id']}/import", json={"content": "not json", "format": "json"}
                       ).status_code == 422
    assert client.post(f"/api/projects/{p['id']}/import", json={"content": "- SQLi in a.py:3"}).status_code == 400
    client.post(f"/api/projects/{p['id']}/findings", json={"title": "x"})
    assert client.post(f"/api/projects/{p['id']}/adjudicate", json={"scope": "all"}).status_code == 400
    assert client.get("/api/projects/zzz").status_code == 404
    assert client.get("/api/projects/0123456789ab").status_code == 404
    assert client.get("/api/nothing").status_code == 404
    repo = client.post(f"/api/projects/{p['id']}/repos", json={"url": "git@github.com:o/r.git"})
    assert repo.status_code == 400


def test_text_import_uses_the_champion(client):
    p, _, _ = make_project(client)
    report = "# Mythos report\n- SQL injection in app/users.py:8\n- Command injection in app/reports.py:7\n"
    r = client.post(f"/api/projects/{p['id']}/import", json={"content": report, "filename": "report.md",
                                                             "repo": "shop-api"}).json()
    assert r["imported"] == 2 and r["format"] == "text"
    paths = {f["path"] for f in client.get(f"/api/projects/{p['id']}/findings").json()["findings"]}
    assert paths == {"app/users.py", "app/reports.py"}


def test_failed_model_is_reported_without_secrets(client):
    bad = client.post("/api/models", json={"label": "Broken", "provider": "openai", "model": "gpt-x"}).json()
    good = client.post("/api/models", json={"label": "Careful", "provider": "mock", "model": "m"}).json()
    p = client.post("/api/projects", json={"name": "x", "champion_id": bad["id"], "challenger_id": good["id"]}).json()
    install_fixture_repos(client.store, client.settings, p["id"])
    client.post(f"/api/projects/{p['id']}/findings", json={"title": "SQLi", "path": "app/users.py", "line": 8})
    client.settings.env["OPENAI_BASE_URL"] = "http://127.0.0.1:9"     # nothing listens there
    client.post(f"/api/projects/{p['id']}/adjudicate", json={"scope": "all"})
    [row] = wait(client, p["id"], timeout=60)
    assert row["agreement"] == "one_judge" and row["error"]
    everything = "".join(client.get(u).text for u in (
        "/api/status", "/api/models", f"/api/projects/{p['id']}", f"/api/findings/{row['id']}",
        f"/api/projects/{p['id']}/report.md"))
    assert SECRET not in everything and "abcdef123456" not in everything
    assert client.get("/api/status").json()["credentials"]["openai"] is True


def test_local_only_protections(client):
    assert client.get("/api/status", headers={"host": "evil.example"}).status_code == 421
    assert client.post("/api/projects", json={"name": "x"}, headers={"origin": "https://evil.example"}
                       ).status_code == 403
    assert client.post("/api/projects", content="name=x", headers={"content-type": "text/plain"}).status_code == 415
    big = {"name": "x", "fp_definition": "a" * 300_000}
    assert client.post("/api/projects", json=big).status_code == 413
    r = client.get("/api/status")
    assert "default-src" in r.headers["content-security-policy"] and r.headers["x-content-type-options"] == "nosniff"
    assert r.headers["cache-control"] == "no-store"
    assert client.get("/").status_code == 503, "without a built dashboard the page says how to build it"


def test_spreadsheet_import(client):
    import base64
    import io

    import openpyxl
    p = client.post("/api/projects", json={"name": "Sheets"}).json()
    wb = openpyxl.Workbook()
    ws = wb.active
    for row in (["Title", "Severity", "File", "Line"], ["SQLi", "high", "app/users.py", 8], ["", "", "", ""],
                [None, "low", "x.py", 1]):
        ws.append(row)
    buf = io.BytesIO()
    wb.save(buf)
    r = client.post(f"/api/projects/{p['id']}/import", json={
        "content": base64.b64encode(buf.getvalue()).decode(), "filename": "mythos.xlsx", "repo": "shop-api"}).json()
    assert (r["imported"], r["format"], r["skipped_count"]) == (1, "xlsx", 1)
    [f] = client.get(f"/api/projects/{p['id']}/findings").json()["findings"]
    assert (f["title"], f["repo"], f["source"]) == ("SQLi", "shop-api", "xlsx")

    csv = client.post(f"/api/projects/{p['id']}/import", json={
        "content": "Title,Description\nOpen redirect,next parameter\n", "filename": "f.csv"}).json()
    assert (csv["imported"], csv["format"]) == (1, "csv")
    bad = client.post(f"/api/projects/{p['id']}/import", json={"content": "not base64!", "format": "xlsx"})
    assert bad.status_code == 422 and "intact" in bad.json()["error"]

    template = client.get("/api/import-template.csv")
    assert template.status_code == 200 and template.text.startswith("ID,Title,Severity")
    assert "attachment" in template.headers["content-disposition"]
