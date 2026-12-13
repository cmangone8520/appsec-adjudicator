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
