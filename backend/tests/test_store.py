import sqlite3
from contextlib import closing

import pytest

from adjudicator.store import Store, set_clause


def test_store_closes_connection_when_migration_fails(tmp_path, monkeypatch):
    connections = []

    def fail_migration(store):
        connections.append(store.db)
        raise sqlite3.OperationalError("migration failed")

    monkeypatch.setattr(Store, "_migrate", fail_migration)
    with pytest.raises(sqlite3.OperationalError, match="migration failed"):
        Store(tmp_path)

    with closing(connections[0]) as connection, pytest.raises(sqlite3.ProgrammingError, match="closed database"):
        connection.execute("SELECT 1")


def test_updates_only_touch_known_columns(tmp_path):
    assert set_clause("repos", {"status": "ready", "detail": "3 files"}) == "status = ?, detail = ?"
    for bad in ({"status = 'x'; DROP TABLE repos; --": 1}, {"id": "other"}, {}):
        with pytest.raises(ValueError):
            set_clause("repos", bad)

    store = Store(tmp_path)
    pid = store.save_project({"name": "P"})["id"]
    rid = store.add_repo(pid, "shop", "https://github.com/a/shop", "", "")["id"]
    with pytest.raises(ValueError):
        store.update_repo(rid, project_id="someone-else")
    store.update_repo(rid, status="ready")
    assert store.repo(rid)["status"] == "ready"
    assert store.repo(rid)["project_id"] == pid


def test_add_findings_rolls_back_a_failed_batch(tmp_path, monkeypatch):
    with closing(Store(tmp_path)) as store:
        pid = store.save_project({"name": "P"})["id"]
        ids = iter(("first", "first", "retry-1", "retry-2"))
        monkeypatch.setattr("adjudicator.store.new_id", lambda: next(ids))
        findings = [{"title": "A"}, {"title": "B"}]

        with pytest.raises(sqlite3.IntegrityError, match="UNIQUE constraint failed"):
            store.add_findings(pid, findings, "test")
        assert store.findings(pid) == []

        assert store.add_findings(pid, findings, "test") == ["retry-1", "retry-2"]
        assert [f["title"] for f in store.findings(pid)] == ["A", "B"]


def test_report_details_match_the_per_finding_reads(tmp_path):
    store = Store(tmp_path)
    pid = store.save_project({"name": "P"})["id"]
    other = store.save_project({"name": "Q"})["id"]
    a, b, c = store.add_findings(pid, [{"title": t, "raw": {"t": t}} for t in "abc"], "test")
    store.add_findings(other, [{"title": "elsewhere"}], "test")
    for fid, runs in ((a, 3), (b, 1)):
        for i in range(runs):
            store.update_adjudication(store.start_adjudication(fid), status="done", data={"run": i})
    store.update_remediation(store.start_remediation(a), status="done", data={"fix": 1})
    store.start_remediation(a)
    store.set_review(b, "false_positive", "checked")

    details = store.report_details(pid)
    assert list(details) == [a, b, c]
    for fid in (a, b, c):
        adj, rems = store.adjudications_for(fid), store.remediations_for(fid)
        assert details[fid] == {"finding": store.finding(fid), "adjudication": adj[0] if adj else None,
                                "review": store.review(fid), "remediation": rems[0] if rems else None}
    assert details[a]["adjudication"]["data"] == {"run": 2} and details[c]["adjudication"] is None
