"""AppSec Adjudicator API and dashboard server."""

from __future__ import annotations

import asyncio
import base64
import binascii
import contextlib
import re
from pathlib import Path

from fastapi import FastAPI, HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, Field

from . import importers, judge, keys, llm, modelcfg, pulls, remediate, reports
from .config import Settings, load_settings
from .llm import LLMError, family_of
from .repos import Repo, RepoError, Workspace, check_ref, clone, parse_github_url, repo_dir
from .store import Store, new_id, now

MAX_BODY = 256 * 1024
ID_RE = re.compile(r"^[0-9a-f]{12}$")
EFFORTS = {"", "minimal", "low", "medium", "high", "xhigh", "max"}
SECURITY_HEADERS = {
    "Content-Security-Policy": "default-src 'self'; script-src 'self'; style-src 'self'; img-src 'self' data:; "
                               "connect-src 'self'; object-src 'none'; base-uri 'none'; form-action 'none'; "
                               "frame-ancestors 'none'",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "no-referrer",
    "Cross-Origin-Opener-Policy": "same-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


# ---------- request bodies ----------

class ModelBody(BaseModel):
    label: str = Field(min_length=1, max_length=100)
    provider: str
    model: str = Field(min_length=1, max_length=200)
    effort: str = "high"
    tool_budget: int = Field(default=judge.TOOL_BUDGET, ge=5, le=100)
    base_url: str = Field(default="", max_length=300)
    region: str = Field(default="", max_length=100)
    project: str = Field(default="", max_length=200)
    resource: str = Field(default="", max_length=200)
    persona: str = Field(default="careful", max_length=20)
    # Keys: write-only. api_key is saved to .env under api_key_env (or a name made from the model's id).
    api_key: str = Field(default="", max_length=4000)
    api_key_env: str = Field(default="", max_length=64)
    clear_key: bool = False
    # Custom endpoints (openai-compatible, anthropic-compatible)
    api_style: str = Field(default="chat", pattern="^(chat|responses)$")
    auth_header: str = Field(default="", max_length=64)
    headers: dict[str, str] = Field(default_factory=dict)
    query: dict[str, str] = Field(default_factory=dict)
    vendor: str = Field(default="", max_length=40)
    strict: bool = False


class ProjectBody(BaseModel):
    name: str = Field(min_length=1, max_length=120)
    fp_definition: str = Field(default="", max_length=20_000)
    champion_id: str | None = None
    challenger_id: str | None = None
    remediator_id: str | None = None
    remediation_guidance: str = Field(default="", max_length=20_000)


class RepoBody(BaseModel):
    url: str = Field(min_length=1, max_length=400)
    ref: str = Field(default="", max_length=200)
    role: str = Field(default="", max_length=1000)


class RoleBody(BaseModel):
    role: str = Field(default="", max_length=1000)


class ImportBody(BaseModel):
    content: str = Field(min_length=1)
    filename: str = Field(default="", max_length=300)
    format: str = Field(default="auto", pattern="^(auto|json|sarif|text|csv|xlsx)$")
    repo: str = Field(default="", max_length=200)


class FindingBody(BaseModel):
    title: str = Field(min_length=1, max_length=300)
    description: str = Field(default="", max_length=20_000)
    severity: str = Field(default="", max_length=20)
    cwe: str = Field(default="", max_length=30)
    repo: str = Field(default="", max_length=200)
    path: str = Field(default="", max_length=1000)
    line: int | None = Field(default=None, ge=1, le=10_000_000)


class AdjudicateBody(BaseModel):
    finding_ids: list[str] = Field(default_factory=list, max_length=2000)
    scope: str = Field(default="selected", pattern="^(selected|pending|all)$")


class RemediateBody(BaseModel):
    finding_ids: list[str] = Field(default_factory=list, max_length=2000)
    scope: str = Field(default="selected", pattern="^(selected|true_positives)$")


class DecisionBody(BaseModel):
    decision: str | None = Field(default=None, pattern="^(accepted|rejected)$")
    note: str = Field(default="", max_length=5000)


class PullRequestBody(BaseModel):
    repo: str = Field(min_length=1, max_length=200)
    # Files that CI or build tools run, or that control access, the person approved by name (see pulls.sensitive_paths).
    approved_paths: list[str] = Field(default_factory=list, max_length=200)
    # The person confirmed opening a pull request for a fix the reviewer model didn't approve.
    confirm_unreviewed: bool = False


class ReviewBody(BaseModel):
    label: str | None = Field(default=None, pattern="^(true_positive|false_positive)$")
    note: str = Field(default="", max_length=5000)


def create_app(settings: Settings | None = None, *, store: Store | None = None) -> FastAPI:
    settings = settings or load_settings()
    store = store or Store(settings.data_dir)
    store.fail_interrupted()
    progress: dict[str, str] = {}          # adjudication id -> latest progress line
    rprogress: dict[str, str] = {}         # remediation id -> latest progress line
    tasks: set[asyncio.Task] = set()
    syncing: set[str] = set()
    opening: set[str] = set()           # pull requests being opened (remediation id:repo)
    limiter = asyncio.Semaphore(settings.concurrency)

    app = FastAPI(title="AppSec Adjudicator", docs_url=None, redoc_url=None, openapi_url=None)

    @app.middleware("http")
    async def guard(request: Request, call_next):
        # Only answer requests addressed to this machine by name (blocks DNS rebinding), and only accept changes
        # from this app's own pages, so other websites can't spend your API credit or read your code.
        if request.headers.get("host", "") not in settings.allowed_hosts:
            return _secure(JSONResponse({"error": "Unexpected host"}, status_code=421))
        if request.method not in ("GET", "HEAD", "OPTIONS"):
            origin = request.headers.get("origin")
            if origin is not None and origin not in settings.allowed_origins:
                return _secure(JSONResponse({"error": "Cross-origin requests are not allowed"}, status_code=403))
            if request.method in ("POST", "PUT"):
                if not request.headers.get("content-type", "").startswith("application/json"):
                    return _secure(JSONResponse({"error": "Send JSON with Content-Type: application/json"},
                                                status_code=415))
                length = request.headers.get("content-length")
                if length is None or not length.isdigit():
                    return _secure(JSONResponse({"error": "Content-Length is required"}, status_code=411))
                limit = settings.max_import_bytes if request.url.path.endswith("/import") else MAX_BODY
                if int(length) > limit:
                    return _secure(JSONResponse({"error": "Request is too large"}, status_code=413))
        response = await call_next(request)
        if request.url.path.startswith("/api/"):
            response.headers.setdefault("Cache-Control", "no-store")
        return _secure(response)

    @app.exception_handler(HTTPException)
    async def http_error(_request: Request, exc: HTTPException):
        return JSONResponse({"error": exc.detail}, status_code=exc.status_code)

    @app.exception_handler(RequestValidationError)
    async def validation_error(_request: Request, exc: RequestValidationError):
        first = exc.errors()[0] if exc.errors() else {}
        where = ".".join(str(x) for x in first.get("loc", [])[1:])
        return JSONResponse({"error": f"Invalid {where or 'request'}: {first.get('msg', 'bad value')}"},
                            status_code=400)

    # ---------- helpers ----------
    def get(kind: str, item_id: str, fetch) -> dict:
        item = fetch(item_id) if ID_RE.match(item_id or "") else None
        if not item:
            raise HTTPException(404, f"{kind} not found")
        return item

    def workspace(pid: str) -> Workspace:
        return Workspace([Repo(r["name"], repo_dir(settings.data_dir, r["id"]), r["role"], r["url"])
                          for r in store.repos(pid) if r["status"] == "ready"])

    def model_view(m: dict) -> dict:
        return {**m, "family": family_of(m), "key": modelcfg.key_status(m, settings, store.app_keys()),
                "warnings": modelcfg.warnings(m, settings)}

    def forget_key(name: str) -> None:
        """Removes a key the app made from .env once no model uses it, whichever model let go of it last. Keys you
        named yourself are never removed."""
        if not name or name not in store.app_keys():
            return
        if any((x.get("options") or {}).get("api_key_env") == name for x in store.models()):
            return
        with contextlib.suppress(OSError, keys.KeyError_):  # a leftover key is harmless; the model is gone
            settings.save_model_key(name, None)
            store.unmark_app_key(name)

    def project_view(p: dict) -> dict:
        champion = store.model(p["champion_id"]) if p.get("champion_id") else None
        challenger = store.model(p["challenger_id"]) if p.get("challenger_id") else None
        warnings = []
        if not champion or not challenger:
            warnings.append("Choose a champion and a challenger model before adjudicating.")
        elif family_of(champion) == family_of(challenger):
            warnings.append("The champion and challenger come from the same vendor family, so their mistakes may "
                            "be correlated. Models from different vendors give a more independent second opinion.")
        remediator = store.model(p["remediator_id"]) if p.get("remediator_id") else None
        if remediator and not remediate.pick_reviewer(remediator, [champion, challenger]):
            warnings.append("No judge differs from the remediator model, so fixes won't be reviewed by a second "
                            "model.")
        repos = store.repos(p["id"])
        if not repos:
            warnings.append("Add the application's repositories so the judges can read the code.")
        return {**p, "champion": model_view(champion) if champion else None,
                "challenger": model_view(challenger) if challenger else None,
                "remediator": model_view(remediator) if remediator else None,
                "repos": repos, "warnings": warnings}

    def remediation_view(rem: dict) -> dict:
        patches = (rem.get("data") or {}).get("patches") or {}
        return {**rem, "sensitive_paths": {repo: pulls.sensitive_paths(p) for repo, p in patches.items()}}

    def check_model(model_id: str | None) -> None:
        if model_id and not store.model(model_id):
            raise HTTPException(400, "That model doesn't exist")

    def check_pair(champion_id: str | None, challenger_id: str | None) -> None:
        for mid in (champion_id, challenger_id):
            if mid and not store.model(mid):
                raise HTTPException(400, "That model doesn't exist")
        if champion_id and champion_id == challenger_id:
            raise HTTPException(400, "The champion and challenger must be different models")
        if champion_id and challenger_id:
            a, b = store.model(champion_id), store.model(challenger_id)
            if a and b and a["provider"] == b["provider"] and a["model"] == b["model"]:
                raise HTTPException(400, "The champion and challenger must be different models")

    # ---------- status ----------
    @app.get("/api/status")
    def status():
        providers = {k: v for k, v in llm.PROVIDERS.items() if k != "mock" or settings.enable_mock}
        return {"providers": providers, "credentials": llm.credentials_status(settings),
                "github_token": bool(settings.secret("GITHUB_TOKEN")),
                "pull_requests": bool(settings.secret("GITHUB_PR_TOKEN")),
                "running": [{"adjudication_id": k, "progress": v} for k, v in progress.items()],
                "remediating": [{"remediation_id": k, "progress": v} for k, v in rprogress.items()]}

    # ---------- models ----------
    def model_doc(body: ModelBody, model_id: str, old: dict | None) -> tuple[dict, tuple[str, str, bool] | None]:
        """The model to store, and what to write to .env (if any): the variable, body.api_key, and whether the app
        made the variable's name up (only then may the app remove it later)."""
        if body.provider not in llm.PROVIDERS or (body.provider == "mock" and not settings.enable_mock):
            raise HTTPException(400, "Unknown provider")
        if body.effort not in EFFORTS:
            raise HTTPException(400, "effort must be one of: " + ", ".join(sorted(EFFORTS - {""})) + ", or empty")
        options: dict = {"effort": body.effort, "tool_budget": body.tool_budget}
        try:
            if body.provider in modelcfg.CUSTOM:
                options["base_url"] = modelcfg.check_base_url(body.base_url)
                auth = modelcfg.check_auth_header(body.auth_header)
                for k, v in (("auth_header", auth), ("headers", modelcfg.check_headers(body.headers, auth)),
                             ("query", modelcfg.check_query(body.query)), ("vendor", body.vendor.strip())):
                    if v:
                        options[k] = v
                if body.provider == "openai-compatible":
                    if body.api_style == "responses":
                        options["api_style"] = "responses"
                    if body.strict:
                        options["strict"] = True
            # The key's variable: the one given, else the model's current one, else (for a new key) one made up.
            env_name = ""
            to_write = None
            if body.provider in modelcfg.SHARED_KEY and not body.clear_key:
                old_name = ((old or {}).get("options") or {}).get("api_key_env", "")
                env_name = keys.check_name(body.api_key_env) if body.api_key_env.strip() else old_name
                if body.api_key.strip():
                    value = keys.check_value(body.api_key)
                    made_up = not env_name
                    env_name = env_name or keys.auto_name(model_id)
                    to_write = (env_name, value, made_up)
            if env_name:
                options["api_key_env"] = env_name
        except (keys.KeyError_, modelcfg.ConfigError) as e:
            raise HTTPException(400, str(e)) from None
        for key in ("region", "project", "resource"):
            if getattr(body, key):
                options[key] = getattr(body, key)
        if body.provider == "mock":
            options["persona"] = body.persona if body.persona in ("careful", "skeptical") else "careful"
        doc = {"id": model_id, "label": body.label.strip(), "provider": body.provider,
               "model": body.model.strip(), "options": options}
        return doc, to_write

    def save_model(body: ModelBody, model_id: str, old: dict | None) -> dict:
        doc, to_write = model_doc(body, model_id, old)
        if to_write:
            name, value, made_up = to_write
            try:
                settings.save_model_key(name, value)
            except keys.KeyError_ as e:
                raise HTTPException(400, str(e)) from None
            except OSError:
                raise HTTPException(500, "Couldn't save the key to .env. Check the file's permissions.") from None
            if made_up:  # recorded when made, never inferred from the name
                store.mark_app_key(name)
        saved = store.save_model(doc)
        old_name = ((old or {}).get("options") or {}).get("api_key_env", "")
        if old_name and old_name != doc["options"].get("api_key_env"):
            forget_key(old_name)
        return model_view(saved)

    @app.get("/api/models")
    def list_models():
        return {"models": [model_view(m) for m in store.models()]}

    @app.post("/api/models")
    def create_model(body: ModelBody):
        return save_model(body, new_id(), None)

    @app.put("/api/models/{model_id}")
    def update_model(model_id: str, body: ModelBody):
        old = get("Model", model_id, store.model)
        return save_model(body, model_id, old)

    @app.delete("/api/models/{model_id}")
    def delete_model(model_id: str):
        get("Model", model_id, store.model)
        if store.model_in_use(model_id):
            raise HTTPException(409, "A project uses this model. Choose a different model there first.")
        m = store.model(model_id) or {}
        store.delete_model(model_id)
        forget_key((m.get("options") or {}).get("api_key_env", ""))
        return {"deleted": True}

    @app.post("/api/models/{model_id}/test")
    async def test_model(model_id: str):
        """One small request, to check credentials and the model name. It's billed like any request."""
        m = get("Model", model_id, store.model)
        finish = llm.ToolSpec("submit_check", "Report that you're working.",
                              {"type": "object", "properties": {"ok": {"type": "boolean"}}, "required": ["ok"],
                               "additionalProperties": False})
        try:
            conv = llm.build(m, settings).conversation("Reply only by calling submit_check with ok=true.",
                                                       "Check in.", [finish])
            r = await llm.run_loop(conv, lambda n, a: "", finish, max_tool_calls=0)
        except LLMError as e:
            return {"ok": False, "error": llm.redact(e)}
        return {"ok": True, "seconds": round(r.seconds, 1), "usage": r.usage.as_dict(), "notes": r.notes}

    # ---------- projects ----------
    @app.get("/api/projects")
    def list_projects():
        return {"projects": store.projects()}

    @app.post("/api/projects")
    def create_project(body: ProjectBody):
        check_pair(body.champion_id, body.challenger_id)
        check_model(body.remediator_id)
        return project_view(store.save_project(body.model_dump()))

    @app.get("/api/projects/{pid}")
    def get_project(pid: str):
        return project_view(get("Project", pid, store.project))

    @app.put("/api/projects/{pid}")
    def update_project(pid: str, body: ProjectBody):
        get("Project", pid, store.project)
        check_pair(body.champion_id, body.challenger_id)
        check_model(body.remediator_id)
        return project_view(store.save_project({**body.model_dump(), "id": pid}))

    @app.delete("/api/projects/{pid}")
    def delete_project(pid: str):
        get("Project", pid, store.project)
        for r in store.repos(pid):
            _remove_clone(settings.data_dir, r["id"])
        store.delete_project(pid)
        return {"deleted": True}

    @app.post("/api/projects/{pid}/promote")
    def promote(pid: str):
        """Makes the challenger the champion, and the champion the challenger."""
        p = get("Project", pid, store.project)
        if not p.get("champion_id") or not p.get("challenger_id"):
            raise HTTPException(400, "The project needs both a champion and a challenger")
        p["champion_id"], p["challenger_id"] = p["challenger_id"], p["champion_id"]
        return project_view(store.save_project(p))

    # ---------- repositories ----------
    async def sync_repo(rid: str) -> None:
        r = store.repo(rid)
        if not r or rid in syncing:
            return
        syncing.add(rid)
        store.update_repo(rid, status="cloning", detail="")
        try:
            sha = await clone(r["url"], r["ref"], repo_dir(settings.data_dir, rid), settings.secret("GITHUB_TOKEN"),
                              settings.get("GITHUB_HOST") or "github.com")
            files = len(Workspace([Repo(r["name"], repo_dir(settings.data_dir, rid))]).files(r["name"]))
            store.update_repo(rid, status="ready", detail=f"{files} files", commit_sha=sha, synced_at=now())
        except RepoError as e:
            store.update_repo(rid, status="error", detail=str(e))
        except Exception as e:  # noqa: BLE001 - keep the app running; show the (redacted) problem
            store.update_repo(rid, status="error", detail=f"Cloning failed: {llm.redact(e)[:300]}")
        finally:
            syncing.discard(rid)

    def spawn(coro) -> None:
        task = asyncio.create_task(coro)
        tasks.add(task)
        task.add_done_callback(tasks.discard)

    @app.post("/api/projects/{pid}/repos")
    async def add_repo(pid: str, body: RepoBody):
        get("Project", pid, store.project)
        host = settings.get("GITHUB_HOST") or "github.com"
        try:
            url, owner, name = parse_github_url(body.url, host)
            ref = check_ref(body.ref)
        except RepoError as e:
            raise HTTPException(400, str(e)) from None
        existing = store.repos(pid)
        if any(r["url"] == url and r["ref"] == ref for r in existing):
            raise HTTPException(409, "That repository is already in this project")
        if any(r["name"] == name for r in existing):
            name = f"{owner}-{name}"
        r = store.add_repo(pid, name, url, ref, body.role.strip())
        spawn(sync_repo(r["id"]))
        return store.repo(r["id"])

    @app.post("/api/repos/{rid}/sync")
    async def resync(rid: str):
        get("Repository", rid, store.repo)
        spawn(sync_repo(rid))
        return {"started": True}

    @app.put("/api/repos/{rid}")
    def set_role(rid: str, body: RoleBody):
        get("Repository", rid, store.repo)
        store.update_repo(rid, role=body.role.strip())
        return store.repo(rid)

    @app.delete("/api/repos/{rid}")
    def remove_repo(rid: str):
        get("Repository", rid, store.repo)
        if rid in syncing:
            raise HTTPException(409, "This repository is being cloned. Try again when it finishes.")
        _remove_clone(settings.data_dir, rid)
        store.delete_repo(rid)
        return {"deleted": True}

    @app.get("/api/projects/{pid}/code")
    def code(pid: str, repo: str, path: str, start: int = 1, end: int = 0):
        """Lets the dashboard show the code a judge cited."""
        get("Project", pid, store.project)
        try:
            return {"text": workspace(pid).read_file(repo, path, start, end)}
        except RepoError as e:
            raise HTTPException(404, str(e)) from None

    # ---------- findings ----------
    @app.get("/api/projects/{pid}/findings")
    def list_findings(pid: str):
        get("Project", pid, store.project)
        return {"findings": store.findings(pid)}

    @app.post("/api/projects/{pid}/import")
    async def import_findings(pid: str, body: ImportBody):
        p = get("Project", pid, store.project)
        fmt = importers.detect_format(body.filename, body.content) if body.format == "auto" else body.format
        skipped: list[str] = []
        try:
            if fmt == "csv":
                items, skipped = importers.parse_csv(body.content, body.repo)
            elif fmt == "xlsx":
                try:   # Excel files arrive base64-encoded inside the JSON body
                    raw = base64.b64decode(body.content, validate=True)
                except (binascii.Error, ValueError):
                    raise importers.ImportError_("The Excel file didn't arrive intact. Upload it again.") from None
                items, skipped = await asyncio.to_thread(importers.parse_xlsx, raw, body.repo)
            elif fmt == "sarif":
                items = importers.parse_sarif(body.content, body.repo)
            elif fmt == "json":
                items = importers.parse_json(body.content, body.repo)
            else:
                if not p.get("champion_id"):
                    raise HTTPException(400, "Reading a text report needs an LLM: choose a champion model first")
                items = await judge.extract_findings(store.model(p["champion_id"]), settings, body.content)
                items = [importers.normalize(i, body.repo) for i in items]
                if not items:
                    raise importers.ImportError_("No findings found in that report")
        except importers.ImportError_ as e:
            raise HTTPException(422, str(e)) from None
        except LLMError as e:
            raise HTTPException(502, f"Couldn't read the report: {e}") from None
        ids = store.add_findings(pid, items, fmt)
        return {"imported": len(ids), "format": fmt, "ids": ids, "skipped": skipped[:50],
                "skipped_count": len(skipped)}

    @app.get("/api/import-template.csv")
    def import_template():
        return Response(importers.TEMPLATE_CSV, media_type="text/csv; charset=utf-8", headers={
            "Content-Disposition": 'attachment; filename="findings-template.csv"',
            "Content-Security-Policy": "default-src 'none'"})

    @app.post("/api/projects/{pid}/findings")
    def add_finding(pid: str, body: FindingBody):
        get("Project", pid, store.project)
        item = importers.normalize(body.model_dump())
        item["line"] = body.line
        fid = store.add_findings(pid, [item], "manual")[0]
        return store.finding(fid)

    @app.get("/api/findings/{fid}")
    def get_finding(fid: str):
        f = get("Finding", fid, store.finding)
        return {**f, "adjudications": store.adjudications_for(fid), "review": store.review(fid),
                "remediations": [remediation_view(r) for r in store.remediations_for(fid)]}

    @app.delete("/api/findings/{fid}")
    def delete_finding(fid: str):
        get("Finding", fid, store.finding)
        store.delete_finding(fid)
        return {"deleted": True}

    @app.put("/api/findings/{fid}/review")
    def review(fid: str, body: ReviewBody):
        get("Finding", fid, store.finding)
        store.set_review(fid, body.label, body.note.strip())
        return {"review": store.review(fid)}

    # ---------- adjudication ----------
    async def run_adjudication(aid: str, fid: str, pid: str) -> None:
        async with limiter:
            progress[aid] = "Starting"
            store.update_adjudication(aid, status="running")

            async def report(line: str) -> None:
                progress[aid] = line[:300]

            try:
                p = store.project(pid)
                finding = store.finding(fid)
                champion, challenger = store.model(p["champion_id"]), store.model(p["challenger_id"])
                if not (finding and champion and challenger):
                    raise LLMError("The project's models or the finding no longer exist")
                data = await judge.adjudicate(finding, p, champion, challenger, workspace(pid), settings, report)
                c = data["consensus"]
                errors = [data[r]["error"] for r in ("champion", "challenger") if data[r]["error"]]
                status_ = "failed" if c["label"] is None else "done"
                store.update_adjudication(aid, status=status_, label=c["label"], confidence=c["confidence"],
                                          tp_probability=c["tp_probability"], agreement=c["agreement"], data=data,
                                          error="; ".join(errors), finished_at=now())
            except Exception as e:  # noqa: BLE001 - a background job: record the (redacted) error
                store.update_adjudication(aid, status="failed", error=llm.redact(e)[:500], finished_at=now())
            finally:
                progress.pop(aid, None)

    def queue(pid: str, finding_ids: list[str]) -> list[str]:
        p = store.project(pid)
        check_pair(p.get("champion_id"), p.get("challenger_id"))
        if not p.get("champion_id") or not p.get("challenger_id"):
            raise HTTPException(400, "Choose a champion and a challenger model for this project first")
        active = {f["id"] for f in store.findings(pid) if f["status"] in ("queued", "running")}
        started = []
        for fid in finding_ids:
            if fid in active:
                continue
            aid = store.start_adjudication(fid)
            spawn(run_adjudication(aid, fid, pid))
            started.append(aid)
        return started

    @app.post("/api/projects/{pid}/adjudicate")
    async def adjudicate_many(pid: str, body: AdjudicateBody):
        get("Project", pid, store.project)
        rows = store.findings(pid)
        if body.scope == "all":
            ids = [f["id"] for f in rows]
        elif body.scope == "pending":
            ids = [f["id"] for f in rows if f["status"] is None or f["status"] == "failed"]
        else:
            known = {f["id"] for f in rows}
            ids = [i for i in body.finding_ids if i in known]
        if not ids:
            raise HTTPException(400, "No findings to adjudicate")
        return {"started": len(queue(pid, ids))}

    @app.post("/api/findings/{fid}/adjudicate")
    async def adjudicate_one(fid: str):
        f = get("Finding", fid, store.finding)
        return {"started": len(queue(f["project_id"], [fid]))}

    # ---------- scoreboard and exports ----------
    # ---------- remediation ----------
    def judged_false_positive(f: dict) -> bool:
        """A human's review wins; otherwise the latest adjudication's label."""
        if f.get("review_label"):
            return f["review_label"] == "false_positive"
        return f.get("status") == "done" and f.get("label") == "false_positive"

    def confirmed(f: dict) -> bool:
        if f.get("review_label"):
            return f["review_label"] == "true_positive"
        return f.get("status") == "done" and f.get("label") == "true_positive"

    async def run_remediation(rem_id: str, fid: str, pid: str) -> None:
        async with limiter:
            rprogress[rem_id] = "Starting"
            store.update_remediation(rem_id, status="running")

            async def report(line: str) -> None:
                rprogress[rem_id] = line[:300]

            try:
                p = store.project(pid)
                finding = store.finding(fid)
                remediator = store.model(p["remediator_id"]) if p and p.get("remediator_id") else None
                if not (finding and remediator):
                    raise LLMError("The project's remediator model or the finding no longer exists")
                reviewer = remediate.pick_reviewer(remediator, [
                    store.model(p["champion_id"]) if p.get("champion_id") else None,
                    store.model(p["challenger_id"]) if p.get("challenger_id") else None])
                data = await remediate.remediate(finding, p, store.latest_adjudication(fid), remediator, reviewer,
                                                 workspace(pid), settings, report)
                # Which repository each patch was written for (its id, address and commit), so a pull request
                # applies it to that code, in that repository: a name alone could later mean another one.
                data["targets"] = {r["name"]: {"repo_id": r["id"], "url": r["url"], "ref": r["ref"],
                                               "commit": r.get("commit_sha") or ""}
                                   for r in store.repos(pid) if r["name"] in (data.get("patches") or {})}
                store.update_remediation(rem_id, status="done", outcome=data["outcome"], data=data,
                                         error=(data.get("reviewer") or {}).get("error", ""), finished_at=now())
            except Exception as e:  # noqa: BLE001 - a background job: record the (redacted) error
                store.update_remediation(rem_id, status="failed", error=llm.redact(e)[:500], finished_at=now())
            finally:
                rprogress.pop(rem_id, None)

    def queue_remediations(pid: str, rows: list[dict]) -> list[str]:
        p = store.project(pid)
        if not p.get("remediator_id") or not store.model(p["remediator_id"]):
            raise HTTPException(400, "Choose a remediator model for this project first (Setup)")
        started = []
        for f in rows:
            if f.get("remediation_status") in ("queued", "running"):
                continue
            rem_id = store.start_remediation(f["id"])
            spawn(run_remediation(rem_id, f["id"], pid))
            started.append(rem_id)
        return started

    @app.post("/api/projects/{pid}/remediate")
    async def remediate_many(pid: str, body: RemediateBody):
        get("Project", pid, store.project)
        rows = store.findings(pid)
        if body.scope == "true_positives":
            chosen = [f for f in rows if confirmed(f) and not f.get("remediation_status")]
        else:
            wanted = set(body.finding_ids)
            chosen = [f for f in rows if f["id"] in wanted and not judged_false_positive(f)]
        if not chosen:
            raise HTTPException(400, "No confirmed findings to remediate")
        return {"started": len(queue_remediations(pid, chosen))}

    @app.post("/api/findings/{fid}/remediate")
    async def remediate_one(fid: str):
        f = get("Finding", fid, store.finding)
        row = next(r for r in store.findings(f["project_id"]) if r["id"] == fid)
        if judged_false_positive(row):
            raise HTTPException(400, "This finding was judged a false positive, so there's nothing to fix")
        return {"started": len(queue_remediations(f["project_id"], [row]))}

    @app.get("/api/remediations/{rem_id}")
    def get_remediation(rem_id: str):
        return remediation_view(get("Remediation", rem_id, store.remediation))

    @app.get("/api/remediations/{rem_id}/patch")
    def download_patch(rem_id: str, repo: str):
        rem = get("Remediation", rem_id, store.remediation)
        patches = (rem.get("data") or {}).get("patches") or {}
        if repo not in patches:
            raise HTTPException(404, "This fix doesn't change that repository")
        f = store.finding(rem["finding_id"]) or {}
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", f"fix-{repo}-{f.get('title', '')}")[:80].strip("-") or "fix"
        return Response(patches[repo], media_type="text/x-diff; charset=utf-8", headers={
            "Content-Disposition": f'attachment; filename="{name}.patch"',
            "Content-Security-Policy": "default-src 'none'"})

    @app.put("/api/remediations/{rem_id}/decision")
    def decide(rem_id: str, body: DecisionBody):
        get("Remediation", rem_id, store.remediation)
        if any(k.startswith(f"{rem_id}:") for k in opening):
            raise HTTPException(409, "A pull request for this fix is being opened. Change the decision after "
                                     "it's done.")
        store.update_remediation(rem_id, decision=body.decision, decision_note=body.note.strip())
        return remediation_view(store.remediation(rem_id))

    @app.post("/api/remediations/{rem_id}/pull-request")
    async def pull_request(rem_id: str, body: PullRequestBody):
        """Pushes the reviewed patch for one repository to a new branch and opens a draft pull request."""
        rem = get("Remediation", rem_id, store.remediation)
        data = rem.get("data") or {}
        if rem["status"] != "done" or not data.get("patches"):
            raise HTTPException(400, "This fix isn't finished")
        if rem.get("decision") == "rejected":
            raise HTTPException(400, "You rejected this fix. Clear the decision to open a pull request for it.")
        if rem.get("decision") != "accepted":
            raise HTTPException(400, "Review the changes and accept this fix before opening a pull request for it.")
        patch = data["patches"].get(body.repo)
        if not patch:
            raise HTTPException(404, "This fix doesn't change that repository")
        if rem.get("outcome") != "approved" and not body.confirm_unreviewed:
            raise HTTPException(400, "The reviewer didn't approve this fix. Confirm that you want a pull request "
                                     "for it anyway.")
        unapproved = [p for p in pulls.sensitive_paths(patch) if p not in set(body.approved_paths)]
        if unapproved:
            raise HTTPException(400, "This fix changes files that CI or build tools can run, or that control "
                                     "access: " + ", ".join(unapproved)[:300]
                                     + ". Approve each of them to open a pull request.")
        if (data.get("pull_requests") or {}).get(body.repo):
            raise HTTPException(409, "A pull request is already open for this fix: "
                                     + data["pull_requests"][body.repo]["url"])
        token = settings.secret("GITHUB_PR_TOKEN")
        if not token:
            raise HTTPException(400, "Set GITHUB_PR_TOKEN in .env to open pull requests (see the README)")
        finding = store.finding(rem["finding_id"]) or {}
        repo = next((r for r in store.repos(finding.get("project_id", "")) if r["name"] == body.repo), None)
        if not repo:
            raise HTTPException(404, "That repository is no longer in this project")
        target = (data.get("targets") or {}).get(body.repo)
        if target:
            same = repo["id"] == target.get("repo_id") and repo["url"] == target.get("url")
        else:
            # Fixes made before targets were recorded: the repository must have been in the project already.
            same = repo.get("created_at", "") <= rem.get("created_at", "")
        if not same:
            raise HTTPException(409, f"The repository named {body.repo} was replaced after this fix was made, so "
                                     "the fix may not be for it. Run the fix again to open a pull request.")
        key = f"{rem_id}:{body.repo}"
        if key in opening:
            raise HTTPException(409, "The pull request is already being opened")
        opening.add(key)
        try:
            pr = await pulls.open_pull_request(
                url=repo["url"], ref=repo["ref"],
                base_commit=(target or {}).get("commit") or repo.get("commit_sha", ""),
                patch=patch, title=pulls.pr_title(finding), body=pulls.pr_body(finding, rem, body.repo),
                branch=pulls.branch_name(finding.get("title", ""), rem_id, body.repo), token=token,
                host=settings.get("GITHUB_HOST") or "github.com")
        except (pulls.PullError, RepoError) as e:
            raise HTTPException(502, llm.redact(e)[:500]) from None
        finally:
            opening.discard(key)
        latest = store.remediation(rem_id) or rem
        fresh = latest.get("data") or data
        fresh["pull_requests"] = {**(fresh.get("pull_requests") or {}), body.repo: pr}
        store.update_remediation(rem_id, data=fresh)
        return remediation_view(store.remediation(rem_id))

    @app.get("/api/projects/{pid}/scoreboard")
    def scoreboard(pid: str):
        p = get("Project", pid, store.project)
        board = judge.scoreboard(store.reviewed_adjudications(pid))
        board["champion_id"], board["challenger_id"] = p.get("champion_id"), p.get("challenger_id")
        return board

    @app.get("/api/projects/{pid}/report.{fmt}")
    def report(pid: str, fmt: str):
        p = project_view(get("Project", pid, store.project))
        details = store.report_details(pid)
        rows = [{**details[f["id"]], "summary": f} for f in store.findings(pid)]
        if fmt == "json":
            body, media = reports.to_json(p, rows), "application/json"
        elif fmt == "md":
            body, media = reports.to_markdown(p, rows), "text/markdown; charset=utf-8"
        else:
            raise HTTPException(404, "Reports are available as json or md")
        return Response(body, media_type=media, headers={
            "Content-Disposition": f'attachment; filename="{reports.filename(p, fmt)}"',
            "Content-Security-Policy": "default-src 'none'"})

    @app.api_route("/api/{rest:path}", methods=["GET", "POST", "PUT", "PATCH", "DELETE"])
    def api_not_found(rest: str):
        raise HTTPException(404, "Not found")

    _mount_frontend(app, settings.static_dir)
    app.state.store = store
    app.state.tasks = tasks
    return app


def _remove_clone(data_dir: Path, rid: str) -> None:
    import shutil
    shutil.rmtree(repo_dir(data_dir, rid), ignore_errors=True)
    shutil.rmtree(repo_dir(data_dir, rid).with_name(rid + ".tmp"), ignore_errors=True)


def _secure(response: Response) -> Response:
    for name, value in SECURITY_HEADERS.items():
        response.headers.setdefault(name, value)
    return response


def _mount_frontend(app: FastAPI, dist: Path) -> None:
    index = dist / "index.html"
    if index.is_file():
        app.mount("/assets", StaticFiles(directory=dist / "assets"), name="assets")

        @app.get("/{path:path}", include_in_schema=False)
        def spa(path: str):
            candidate = (dist / path).resolve()
            if path and candidate.parent == dist.resolve() and candidate.is_file():
                return FileResponse(candidate)
            return FileResponse(index, headers={"Cache-Control": "no-cache"})
    else:
        @app.get("/{path:path}", include_in_schema=False)
        def not_built(path: str):
            return HTMLResponse("<h1>AppSec Adjudicator</h1><p>The dashboard hasn’t been built yet. Run "
                                "<code>./scripts/build.sh</code> and restart.</p>", status_code=503)
