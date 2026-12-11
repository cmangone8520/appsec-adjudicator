import pytest

from adjudicator.store import Store, set_clause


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
