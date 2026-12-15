"""SQLite storage. Rows hold JSON documents where the shape is rich (verdicts, investigation trails)."""

from __future__ import annotations

import json
import os
import sqlite3
import threading
import uuid
from contextlib import ExitStack
from datetime import datetime, UTC
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS models (
  id TEXT PRIMARY KEY, label TEXT NOT NULL, provider TEXT NOT NULL, model TEXT NOT NULL,
  options TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS projects (
  id TEXT PRIMARY KEY, name TEXT NOT NULL, fp_definition TEXT NOT NULL DEFAULT '',
  champion_id TEXT, challenger_id TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS repos (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  name TEXT NOT NULL, url TEXT NOT NULL, ref TEXT NOT NULL DEFAULT '', role TEXT NOT NULL DEFAULT '',
  status TEXT NOT NULL DEFAULT 'new', detail TEXT NOT NULL DEFAULT '', commit_sha TEXT NOT NULL DEFAULT '',
  synced_at TEXT, created_at TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS findings (
  id TEXT PRIMARY KEY, project_id TEXT NOT NULL REFERENCES projects(id) ON DELETE CASCADE,
  external_id TEXT NOT NULL DEFAULT '', title TEXT NOT NULL, severity TEXT NOT NULL DEFAULT '',
  cwe TEXT NOT NULL DEFAULT '', repo TEXT NOT NULL DEFAULT '', path TEXT NOT NULL DEFAULT '',
  line INTEGER, description TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
  raw TEXT NOT NULL DEFAULT '{}', created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS findings_project ON findings(project_id);
CREATE TABLE IF NOT EXISTS adjudications (
  id TEXT PRIMARY KEY, finding_id TEXT NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
  status TEXT NOT NULL, label TEXT, confidence INTEGER, tp_probability INTEGER, agreement TEXT,
  data TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS adjudications_finding ON adjudications(finding_id, created_at);
CREATE TABLE IF NOT EXISTS remediations (
  id TEXT PRIMARY KEY, finding_id TEXT NOT NULL REFERENCES findings(id) ON DELETE CASCADE,
  status TEXT NOT NULL, outcome TEXT, data TEXT NOT NULL DEFAULT '{}', error TEXT NOT NULL DEFAULT '',
  decision TEXT, decision_note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, finished_at TEXT
);
CREATE INDEX IF NOT EXISTS remediations_finding ON remediations(finding_id, created_at);
-- Names (never values) of the .env variables the app created for model keys, so it can remove one once no
-- model uses it, and leave alone variables you named yourself.
CREATE TABLE IF NOT EXISTS app_keys (name TEXT PRIMARY KEY, created_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS reviews (
  finding_id TEXT PRIMARY KEY REFERENCES findings(id) ON DELETE CASCADE,
  label TEXT NOT NULL, note TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL
);
"""


# Columns each update_* method may set. Column names can't be bound as SQL parameters, so they are checked
# against these lists before they go into the statement; values are always bound.
UPDATABLE = {
    "repos": frozenset({"name", "url", "ref", "role", "status", "detail", "commit_sha", "synced_at"}),
    "adjudications": frozenset({"status", "label", "confidence", "tp_probability", "agreement", "data", "error",
                                "finished_at"}),
    "remediations": frozenset({"status", "outcome", "data", "error", "decision", "decision_note", "finished_at"}),
}


def set_clause(table: str, fields: dict) -> str:
    """Returns "a = ?, b = ?" for an UPDATE, refusing any column not listed in UPDATABLE."""
    unknown = set(fields) - UPDATABLE[table]
    if not fields or unknown:
        raise ValueError(f"Can't update {table}: {', '.join(sorted(unknown)) or 'no fields given'}")
    return ", ".join(f"{k} = ?" for k in fields)


def now() -> str:
    return datetime.now(UTC).isoformat(timespec="seconds")


def new_id() -> str:
    return uuid.uuid4().hex[:12]


class Store:
    def __init__(self, data_dir: Path):
        if not data_dir.exists():
            data_dir.mkdir(parents=True, mode=0o700)
        self.path = data_dir / "adjudicator.db"
        self._lock = threading.RLock()
        with ExitStack() as cleanup:
            self.db = sqlite3.connect(self.path, check_same_thread=False, isolation_level=None)
            cleanup.callback(self.db.close)
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys = ON")
            self.db.execute("PRAGMA journal_mode = WAL")
            self.db.executescript(SCHEMA)
            self._migrate()
            for suffix in ("", "-wal", "-shm"):
                f = Path(f"{self.path}{suffix}")
                if f.exists():
                    os.chmod(f, 0o600)
            cleanup.pop_all()

    def _migrate(self) -> None:
        """Adds columns introduced after a database was created."""
        cols = {r["name"] for r in self.db.execute("PRAGMA table_info(projects)")}
        if "remediator_id" not in cols:
            self.db.execute("ALTER TABLE projects ADD COLUMN remediator_id TEXT")
        if "remediation_guidance" not in cols:
            self.db.execute("ALTER TABLE projects ADD COLUMN remediation_guidance TEXT NOT NULL DEFAULT ''")
        version = self.db.execute("PRAGMA user_version").fetchone()[0]
        if version < 1:
            # One time only: keys made before app_keys existed are the variables named after the model using them.
            # Afterwards the app records a name when it makes one, and never guesses from a name again, so a key
            # you later manage yourself under a similar name is never taken for the app's.
            from .keys import auto_name
            for r in self.db.execute("SELECT id, options FROM models").fetchall():
                name = (json.loads(r["options"] or "{}") or {}).get("api_key_env", "")
                if name and name == auto_name(r["id"]):
                    self.db.execute("INSERT OR IGNORE INTO app_keys (name, created_at) VALUES (?, ?)", (name, now()))
            self.db.execute("PRAGMA user_version = 1")

    def close(self) -> None:
        self.db.close()

    def _all(self, sql: str, *args) -> list[dict]:
        with self._lock:
            return [dict(r) for r in self.db.execute(sql, args).fetchall()]

    def _one(self, sql: str, *args) -> dict | None:
        with self._lock:
            row = self.db.execute(sql, args).fetchone()
        return dict(row) if row else None

    def _run(self, sql: str, *args) -> int:
        with self._lock:
            return self.db.execute(sql, args).rowcount

    def _update(self, table: str, row_id: str, fields: dict) -> None:
        cols = set_clause(table, fields)  # table and columns come from UPDATABLE; values are bound
        self._run(f"UPDATE {table} SET {cols} WHERE id = ?", *fields.values(), row_id)  # noqa: S608  # nosec

    # ---------- models ----------
    def models(self) -> list[dict]:
        return [self._model(r) for r in self._all("SELECT * FROM models ORDER BY created_at")]

    def model(self, model_id: str) -> dict | None:
        r = self._one("SELECT * FROM models WHERE id = ?", model_id)
        return self._model(r) if r else None

    @staticmethod
    def _model(r: dict) -> dict:
        return {**r, "options": json.loads(r["options"])}

    def save_model(self, m: dict) -> dict:
        mid = m.get("id") or new_id()
        with self._lock:
            self.db.execute(
                "INSERT INTO models (id, label, provider, model, options, created_at) VALUES (?, ?, ?, ?, ?, ?) "
                "ON CONFLICT(id) DO UPDATE SET label = excluded.label, provider = excluded.provider, "
                "model = excluded.model, options = excluded.options",
                (mid, m["label"], m["provider"], m["model"], json.dumps(m.get("options") or {}), now()))
        return self.model(mid)  # type: ignore[return-value]

    # ---------- key names the app created (see keys.py) ----------
    def app_keys(self) -> set[str]:
        return {r["name"] for r in self._all("SELECT name FROM app_keys")}

    def mark_app_key(self, name: str) -> None:
        self._run("INSERT OR IGNORE INTO app_keys (name, created_at) VALUES (?, ?)", name, now())

    def unmark_app_key(self, name: str) -> None:
        self._run("DELETE FROM app_keys WHERE name = ?", name)

    def delete_model(self, model_id: str) -> bool:
        return self._run("DELETE FROM models WHERE id = ?", model_id) > 0

    def model_in_use(self, model_id: str) -> bool:
        return bool(self._one("SELECT 1 FROM projects WHERE champion_id = ? OR challenger_id = ? OR remediator_id = ?",
                              model_id, model_id, model_id))

    # ---------- projects ----------
    def projects(self) -> list[dict]:
        rows = self._all(
            "SELECT p.*, (SELECT COUNT(*) FROM findings f WHERE f.project_id = p.id) AS finding_count "
            "FROM projects p ORDER BY created_at DESC")
        return rows

    def project(self, pid: str) -> dict | None:
        return self._one("SELECT * FROM projects WHERE id = ?", pid)

    def save_project(self, p: dict) -> dict:
        pid = p.get("id") or new_id()
        with self._lock:
            self.db.execute(
                "INSERT INTO projects (id, name, fp_definition, champion_id, challenger_id, remediator_id, "
                "remediation_guidance, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?) ON CONFLICT(id) DO UPDATE SET "
                "name = excluded.name, fp_definition = excluded.fp_definition, champion_id = excluded.champion_id, "
                "challenger_id = excluded.challenger_id, remediator_id = excluded.remediator_id, "
                "remediation_guidance = excluded.remediation_guidance",
                (pid, p["name"], p.get("fp_definition", ""), p.get("champion_id"), p.get("challenger_id"),
                 p.get("remediator_id"), p.get("remediation_guidance", ""), now()))
        return self.project(pid)  # type: ignore[return-value]

    def delete_project(self, pid: str) -> bool:
        return self._run("DELETE FROM projects WHERE id = ?", pid) > 0

    # ---------- repos ----------
    def repos(self, pid: str) -> list[dict]:
        return self._all("SELECT * FROM repos WHERE project_id = ? ORDER BY created_at", pid)

    def repo(self, rid: str) -> dict | None:
        return self._one("SELECT * FROM repos WHERE id = ?", rid)

    def add_repo(self, pid: str, name: str, url: str, ref: str, role: str) -> dict:
        rid = new_id()
        self._run("INSERT INTO repos (id, project_id, name, url, ref, role, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                  rid, pid, name, url, ref, role, now())
        return self.repo(rid)  # type: ignore[return-value]

    def update_repo(self, rid: str, **fields) -> None:
        self._update("repos", rid, fields)

    def delete_repo(self, rid: str) -> bool:
        return self._run("DELETE FROM repos WHERE id = ?", rid) > 0

    # ---------- findings ----------
    def add_findings(self, pid: str, items: list[dict], source: str) -> list[str]:
        ids = []
        with self._lock, self.db:
            self.db.execute("BEGIN")
            for f in items:
                fid = new_id()
                self.db.execute(
                    "INSERT INTO findings (id, project_id, external_id, title, severity, cwe, repo, path, line, "
                    "description, source, raw, created_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (fid, pid, f.get("external_id", ""), f["title"], f.get("severity", ""), f.get("cwe", ""),
                     f.get("repo", ""), f.get("path", ""), f.get("line"), f.get("description", ""), source,
                     json.dumps(f.get("raw", {}))[:200_000], now()))
                ids.append(fid)
        return ids

    def finding(self, fid: str) -> dict | None:
        r = self._one("SELECT * FROM findings WHERE id = ?", fid)
        return {**r, "raw": json.loads(r["raw"])} if r else None

    def findings(self, pid: str) -> list[dict]:
        """Each finding with its latest adjudication summary and human review."""
        return self._all(
            "SELECT f.id, f.external_id, f.title, f.severity, f.cwe, f.repo, f.path, f.line, f.source, f.created_at, "
            " a.id AS adjudication_id, a.status, a.label, a.confidence, a.tp_probability, a.agreement, a.error, "
            " r.label AS review_label, m.id AS remediation_id, m.status AS remediation_status, "
            " m.outcome AS remediation_outcome, m.decision AS remediation_decision "
            "FROM findings f "
            "LEFT JOIN adjudications a ON a.id = (SELECT id FROM adjudications WHERE finding_id = f.id "
            "  ORDER BY created_at DESC, rowid DESC LIMIT 1) "
            "LEFT JOIN reviews r ON r.finding_id = f.id "
            "LEFT JOIN remediations m ON m.id = (SELECT id FROM remediations WHERE finding_id = f.id "
            "  ORDER BY created_at DESC, rowid DESC LIMIT 1) "
            "WHERE f.project_id = ? ORDER BY f.created_at, f.rowid", pid)

    def delete_finding(self, fid: str) -> bool:
        return self._run("DELETE FROM findings WHERE id = ?", fid) > 0

    # ---------- adjudications ----------
    def start_adjudication(self, fid: str) -> str:
        aid = new_id()
        self._run("INSERT INTO adjudications (id, finding_id, status, created_at) VALUES (?, ?, 'queued', ?)",
                  aid, fid, now())
        return aid

    def update_adjudication(self, aid: str, **fields) -> None:
        if "data" in fields:
            fields["data"] = json.dumps(fields["data"])
        self._update("adjudications", aid, fields)

    def adjudication(self, aid: str) -> dict | None:
        r = self._one("SELECT * FROM adjudications WHERE id = ?", aid)
        return {**r, "data": json.loads(r["data"])} if r else None

    def adjudications_for(self, fid: str) -> list[dict]:
        return [{**r, "data": json.loads(r["data"])} for r in
                self._all("SELECT * FROM adjudications WHERE finding_id = ? ORDER BY created_at DESC, rowid DESC", fid)]

    def fail_interrupted(self) -> None:
        """Adjudications left running when the app stopped can't resume."""
        self._run("UPDATE adjudications SET status = 'failed', error = 'Interrupted: the app stopped', "
                  "finished_at = ? WHERE status IN ('queued', 'running')", now())
        self._run("UPDATE remediations SET status = 'failed', error = 'Interrupted: the app stopped', "
                  "finished_at = ? WHERE status IN ('queued', 'running')", now())

    # ---------- remediations ----------
    def start_remediation(self, fid: str) -> str:
        rid = new_id()
        self._run("INSERT INTO remediations (id, finding_id, status, created_at) VALUES (?, ?, 'queued', ?)",
                  rid, fid, now())
        return rid

    def update_remediation(self, rid: str, **fields) -> None:
        if "data" in fields:
            fields["data"] = json.dumps(fields["data"])
        self._update("remediations", rid, fields)

    def remediation(self, rid: str) -> dict | None:
        r = self._one("SELECT * FROM remediations WHERE id = ?", rid)
        return {**r, "data": json.loads(r["data"])} if r else None

    def remediations_for(self, fid: str) -> list[dict]:
        return [{**r, "data": json.loads(r["data"])} for r in
                self._all("SELECT * FROM remediations WHERE finding_id = ? ORDER BY created_at DESC, rowid DESC", fid)]

    def latest_adjudication(self, fid: str) -> dict | None:
        r = self._one("SELECT * FROM adjudications WHERE finding_id = ? AND status = 'done' "
                      "ORDER BY created_at DESC, rowid DESC LIMIT 1", fid)
        return {**r, "data": json.loads(r["data"])} if r else None

    def report_details(self, pid: str) -> dict[str, dict]:
        """For every finding in a project: the full finding, its latest adjudication and remediation, and its review.

        Four queries for the whole project, instead of four per finding."""
        latest = ("SELECT x.* FROM findings f JOIN {t} x ON x.id = (SELECT id FROM {t} WHERE finding_id = f.id "
                  "ORDER BY created_at DESC, rowid DESC LIMIT 1) WHERE f.project_id = ?")
        out = {r["id"]: {"finding": {**r, "raw": json.loads(r["raw"])}, "adjudication": None, "review": None,
                         "remediation": None}
               for r in self._all("SELECT * FROM findings WHERE project_id = ?", pid)}
        for key, table in (("adjudication", "adjudications"), ("remediation", "remediations")):
            for r in self._all(latest.format(t=table), pid):  # nosec - fixed table names
                out[r["finding_id"]][key] = {**r, "data": json.loads(r["data"])}
        for r in self._all("SELECT r.* FROM reviews r JOIN findings f ON f.id = r.finding_id "
                           "WHERE f.project_id = ?", pid):
            out[r["finding_id"]]["review"] = r
        return out

    # ---------- reviews ----------
    def set_review(self, fid: str, label: str | None, note: str = "") -> None:
        if label is None:
            self._run("DELETE FROM reviews WHERE finding_id = ?", fid)
            return
        self._run("INSERT INTO reviews (finding_id, label, note, created_at) VALUES (?, ?, ?, ?) "
                  "ON CONFLICT(finding_id) DO UPDATE SET label = excluded.label, note = excluded.note, "
                  "created_at = excluded.created_at", fid, label, note, now())

    def review(self, fid: str) -> dict | None:
        return self._one("SELECT * FROM reviews WHERE finding_id = ?", fid)

    def reviewed_adjudications(self, pid: str) -> list[dict]:
        """Latest completed adjudication of every human-reviewed finding in a project."""
        rows = self._all(
            "SELECT r.label AS human, a.data FROM reviews r JOIN findings f ON f.id = r.finding_id "
            "JOIN adjudications a ON a.id = (SELECT id FROM adjudications WHERE finding_id = f.id AND status = 'done' "
            "  ORDER BY created_at DESC, rowid DESC LIMIT 1) WHERE f.project_id = ?", pid)
        return [{"human": r["human"], "data": json.loads(r["data"])} for r in rows]
