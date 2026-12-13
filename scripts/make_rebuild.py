"""Builds REBUILD.md: a self-contained, agent-executable specification that recreates AppSec Adjudicator exactly.

Every tracked file is embedded verbatim with its size, SHA-256 and mode, plus an extractor that writes and verifies
them. REBUILD.md itself is not embedded (it is the document).

Usage, from a clean checkout:  python3 scripts/make_rebuild.py [repo root] [output .md]
Defaults: the repository this script is in, and REBUILD.md at its root. Commit code changes first, then
regenerate and commit REBUILD.md."""
import hashlib
import re
import subprocess
import sys
from pathlib import Path

ROOT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else Path(__file__).resolve().parent.parent
OUT = Path(sys.argv[2]) if len(sys.argv) > 2 else ROOT / "REBUILD.md"
SELF = "REBUILD.md"  # the generated document; never embedded in itself

# The last commit that changed an embedded file, so regenerating after committing REBUILD.md is a no-op.
commit = subprocess.check_output(["git", "-C", str(ROOT), "log", "-1", "--format=%h", "--", ".", f":!{SELF}"],
                                 text=True).strip()
dirty = "\n".join(line for line in subprocess.check_output(
    ["git", "-C", str(ROOT), "status", "--porcelain"], text=True).splitlines() if line[3:] != SELF)
if dirty:
    raise SystemExit("Working tree has uncommitted changes; rebuild docs are made from a clean commit.")
staged = subprocess.check_output(["git", "-C", str(ROOT), "ls-files", "-s"], text=True).splitlines()
files = []
for row in staged:
    meta, path = row.split("\t", 1)
    if path == SELF:
        continue
    mode = meta.split()[0]
    data = (ROOT / path).read_bytes()
    text = data.decode("utf-8")  # all files are UTF-8 text; fails loudly otherwise
    if "\r" in text:
        raise SystemExit(f"{path} has CR characters; the extractor writes LF only")
    if data and not text.endswith("\n"):
        raise SystemExit(f"{path} doesn't end with a newline")
    files.append({"path": path, "mode": "755" if mode == "100755" else "644", "bytes": len(data),
                  "sha256": hashlib.sha256(data).hexdigest(), "text": text})
files.sort(key=lambda f: f["path"])
TOTAL = len(files)
TOTAL_BYTES = sum(f["bytes"] for f in files)
LANG = {".py": "python", ".ts": "ts", ".tsx": "tsx", ".js": "js", ".json": "json", ".md": "markdown",
        ".sh": "bash", ".css": "css", ".html": "html", ".txt": "text", ".ini": "ini", ".toml": "toml",
        ".yaml": "yaml", ".yml": "yaml", ".svg": "xml", ".example": "bash", ".gitignore": "gitignore",
        ".csv": "csv"}


def lang(path):
    name = Path(path).name
    if name == ".gitignore":
        return "gitignore"
    if name == ".env.example":
        return "bash"
    return LANG.get(Path(path).suffix, "text")


PURPOSE = {
    ".env.example": "Template for .env (all provider settings, empty). install.sh copies it to .env with mode 600.",
    ".gitignore": "Keeps .env, data/, .venv/, node_modules/ and build output out of git.",
    "ARCHITECTURE.md": "Design record: flow, key decisions, adapters, data model, remediation.",
    "README.md": "User guide: install, configure, run, formats, security, costs, tests, code checks.",
    "WINDOWS-11-SETUP.md": "Step-by-step setup on Windows 11 through WSL 2 (Ubuntu).",
    "backend/adjudicator/__init__.py": "Package marker (empty).",
    "backend/adjudicator/__main__.py": "`python -m adjudicator`: loads settings and runs uvicorn on 127.0.0.1.",
    "backend/adjudicator/app.py": "FastAPI app: local-only middleware, all /api routes, background jobs, "
                                  "static dashboard serving.",
    "backend/adjudicator/config.py": "Settings from .env and the environment; per-model keys from .env only.",
    "backend/adjudicator/importers.py": "Finding importers: SARIF, JSON, Markdown/text, CSV, XLSX; template CSV.",
    "backend/adjudicator/judge.py": "Champion/challenger adjudication: context pack, tool executor, blind verdicts, "
                                    "rebuttal round, consensus.",
    "backend/adjudicator/keys.py": "Per-model API key names and values; safe, atomic .env writes.",
    "backend/adjudicator/modelcfg.py": "Validation of base URLs, auth headers, extra headers and query parameters; "
                                       "key status and warnings.",
    "backend/adjudicator/remediate.py": "Remediation: fix proposal, exact edit application, git-style patches, "
                                        "independent review and one revision.",
    "backend/adjudicator/pulls.py": "Pull requests for fixes: temporary checkout of the base commit, git apply, "
                                    "push a new branch named for the fix and repository, open a draft pull request "
                                    "(GITHUB_PR_TOKEN).",
    "backend/adjudicator/reports.py": "Markdown and JSON reports with escaping of model/scanner text.",
    "backend/adjudicator/repos.py": "GitHub URL parsing, hardened shallow clone, confined read-only Workspace "
                                    "(list, read, search, definitions).",
    "backend/adjudicator/store.py": "SQLite storage (WAL), schema, versioned migrations, column allowlist for "
                                    "updates.",
    "backend/adjudicator/llm/__init__.py": "Provider registry, vendor family detection, credential status.",
    "backend/adjudicator/llm/base.py": "Provider-neutral Conversation/Provider interfaces, schema validation, the "
                                       "tool loop, secret redaction.",
    "backend/adjudicator/llm/anthropic_llm.py": "Claude API, Bedrock, Vertex, Foundry and Anthropic-compatible "
                                                "gateways through the anthropic SDK.",
    "backend/adjudicator/llm/openai_llm.py": "OpenAI (Responses API) and OpenAI-compatible APIs (Chat Completions "
                                             "or Responses).",
    "backend/adjudicator/llm/gemini_llm.py": "Google Gemini through google-genai with function calling.",
    "backend/adjudicator/llm/mock_llm.py": "Deterministic offline mock models (personas) for tests and demos.",
    "backend/bandit.yaml": "Bandit settings (security lint).",
    "backend/constraints.txt": "Exact tested versions of every Python package (pip -c).",
    "backend/pytest.ini": "pytest settings (testpaths, pythonpath, fixtures excluded).",
    "backend/requirements.txt": "Runtime Python dependencies (minimum versions).",
    "backend/requirements-dev.txt": "Runtime + test + scanner dependencies.",
    "backend/ruff.toml": "Ruff lint rules.",
    "frontend/index.html": "Vite HTML entry.",
    "frontend/package.json": "Dashboard dependencies and scripts.",
    "frontend/package-lock.json": "Exact dashboard dependency tree (npm ci).",
    "frontend/tsconfig.json": "TypeScript settings.",
    "frontend/vite.config.ts": "Vite build, dev proxy to the API, Vitest settings.",
    "frontend/src/App.tsx": "Hash router, sidebar, project home, status polling.",
    "frontend/src/App.test.tsx": "Dashboard tests (Vitest + Testing Library).",
    "frontend/src/api.ts": "Typed fetch client for the API.",
    "frontend/src/format.ts": "Labels, provider names and formatting helpers.",
    "frontend/src/main.tsx": "React entry point.",
    "frontend/src/styles.css": "All dashboard styles (light and dark).",
    "frontend/src/types.ts": "Shared TypeScript types mirroring API responses.",
    "frontend/src/components/bits.tsx": "Small shared components (pills, spinner, errors, confidence).",
    "frontend/src/pages/FindingPage.tsx": "One finding: judges' verdicts, evidence, trail, review, fix and diff.",
    "frontend/src/pages/FindingsTab.tsx": "Findings table, import (file/CSV/XLSX/paste), bulk runs, export.",
    "frontend/src/pages/ModelsPage.tsx": "Models: add/edit any vendor, per-model keys, custom endpoints, test.",
    "frontend/src/pages/ScoreboardTab.tsx": "Champion/challenger accuracy against human reviews; promote.",
    "frontend/src/pages/SetupTab.tsx": "Project setup: models, false-positive definition, repositories, fixes.",
    "scripts/build.sh": "Builds the dashboard into frontend/dist.",
    "scripts/check.sh": "Code checks: ruff, bandit, pip-audit, npm audit.",
    "scripts/dev.sh": "API with auto-reload plus Vite dev server on :5173.",
    "scripts/make_rebuild.py": "Generates REBUILD.md (this document) from a clean commit.",
    "scripts/install.sh": "Creates .venv, installs pinned packages, creates .env, installs and builds the dashboard.",
    "scripts/start.sh": "Starts the app on http://localhost:5230.",
    "scripts/test.sh": "Runs backend (pytest) and dashboard (vitest) tests.",
}


def purpose(path):
    if path in PURPOSE:
        return PURPOSE[path]
    if path.startswith("backend/tests/fixtures/"):
        return "Test fixture repository (real and false-positive vulnerabilities for the mock judges)."
    if path.startswith("backend/tests/"):
        return "Backend tests."
    if path.startswith("frontend/public/"):
        return "Static asset served as-is."
    if path.startswith("frontend/src/test/"):
        return "Vitest setup."
    return ""


def fence_for(text):
    longest = max((len(m) for m in re.findall(r"`+", text)), default=0)
    return "`" * max(4, longest + 1)


EXTRACTOR = r'''#!/usr/bin/env python3
"""Recreates AppSec Adjudicator from REBUILD.md: writes every embedded file byte-for-byte, sets its mode and
verifies its size and SHA-256. Every file is checked before any is written: if one fails, nothing is written,
even with --force. Usage: python3 extract_rebuild.py REBUILD.md [target_dir] [--force]"""
import hashlib
import os
import re
import sys
from pathlib import Path

args = [a for a in sys.argv[1:] if a != "--force"]
force = "--force" in sys.argv
if not args:
    sys.exit("usage: python3 extract_rebuild.py REBUILD.md [target_dir] [--force]")
doc = Path(args[0]).read_text(encoding="utf-8").replace("\r\n", "\n")
target = Path(args[1] if len(args) > 1 else ".").resolve()
open_re = re.compile(r'^<!-- FILE path="([^"]+)" bytes=(\d+) sha256=([0-9a-f]{64}) mode=(644|755) -->$')
total_re = re.compile(r'^<!-- FILES_TOTAL=(\d+) -->$', re.M)
lines = doc.split("\n")
files, problems, i = [], [], 0
while i < len(lines):
    m = open_re.match(lines[i])
    if not m:
        i += 1
        continue
    path, size, digest, mode = m.group(1), int(m.group(2)), m.group(3), m.group(4)
    fence = re.match(r"^(`{4,})[\w.+-]*$", lines[i + 1])
    if not fence:
        sys.exit(f"{path}: expected an opening fence on the line after its marker")
    body, j = [], i + 2
    while lines[j] != fence.group(1):
        body.append(lines[j])
        j += 1
    if lines[j + 1] != "<!-- /FILE -->":
        sys.exit(f"{path}: expected <!-- /FILE --> after the closing fence")
    data = ("\n".join(body) + "\n").encode("utf-8") if size else b""
    if Path(path).is_absolute() or ".." in Path(path).parts:
        sys.exit(f"refusing unsafe path {path}")
    if len(data) != size or hashlib.sha256(data).hexdigest() != digest:
        problems.append(f"{path}: content doesn't match its recorded size/SHA-256 (document was altered)")
    files.append((path, data, mode))
    i = j + 2
expected = total_re.search(doc)
if not expected or int(expected.group(1)) != len(files):
    problems.append(f"found {len(files)} files but the document lists {expected.group(1) if expected else '?'}")
if problems:
    print("\n".join(problems), file=sys.stderr)
    sys.exit(f"FAILED: {len(problems)} problem(s); nothing was written")
if not force:
    for path, data, _ in files:
        dest = target / path
        if dest.exists() and dest.read_bytes() != data:
            sys.exit(f"{dest} already exists with different content; nothing was written. "
                     "Rerun with --force to overwrite")
for path, data, mode in files:
    dest = target / path
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    os.chmod(dest, 0o755 if mode == "755" else 0o644)
print(f"OK: {len(files)} files written to {target} and verified (size + SHA-256)")
'''

# Self-check: the extractor must never treat its own text as a file marker.
assert not any(re.match(r'^<!-- FILE path="', ln) for ln in EXTRACTOR.splitlines())

parts = []
w = parts.append
w(f"""# AppSec Adjudicator: rebuild specification

<!-- This document is generated from commit {commit}. Do not edit by hand: file hashes would no longer match. -->

This document recreates **AppSec Adjudicator** exactly, in any environment, with no human help. It contains:
1. instructions for the coding agent doing the rebuild;
2. the environment it needs;
3. the build and verification procedure, with expected results;
4. a reference description of the application;
5. every source file, verbatim, with its size, SHA-256 hash and file mode.

The source of truth is the embedded files (Part 9). Parts 5 to 7 explain them, so you can diagnose environment
problems without changing the application.

- Source commit: `{commit}` (repository `github.com/cmangone8520/appsec-adjudicator`, branch `main`)
- Files: {TOTAL} ({TOTAL_BYTES:,} bytes)
- Tested with: Python 3.14.4, Node.js 24.14.1, npm 11.11.0, git 2.20 on macOS (x86_64). Linux works the same way;
  on Windows, use WSL 2 (see `WINDOWS-11-SETUP.md` after extraction).

---

## Part 1. Instructions for the coding agent (read first, follow exactly)

You are recreating an existing application, not designing one. Follow these rules:

1. **Reproduce files byte-for-byte.** Use the extractor (Part 3, step 2). It writes all {TOTAL} files and checks
   each file's SHA-256. Do not retype, reformat, "improve", modernise, rename, add or remove files. If you can't
   run Python, create each file in Part 9 exactly as shown (contents between the fences; every file ends with one
   newline) and set the listed mode.
2. **Don't change dependencies.** Install with the pinned versions: `backend/constraints.txt` for Python, and
   `frontend/package-lock.json` through `npm ci`. Don't run `npm update`, `npm audit fix`, `pip install -U` on
   project packages, or regenerate either lock file.
3. **Don't add secrets.** `.env` is created from `.env.example` with empty values. Never put API keys in source
   files, never commit `.env` or `data/`, and never print key values. The app runs and tests fully without any
   key (mock models).
4. **Run every verification step** in Part 4 and confirm each expected result. The rebuild is complete only when
   all acceptance criteria pass.
5. **If a step fails, the cause is the environment, not the code** (the code passes these checks at commit
   `{commit}`). Use Part 8 (troubleshooting) and fix the environment: Python or Node version, network, proxy or
   certificates. Change application files only if Part 8 tells you to, and report it.
6. Work from the directory that will hold the application, for example `appsec-adjudicator/`. All paths are
   relative to it.

---

## Part 2. Environment requirements

| Requirement | Version | Check | Notes |
|---|---|---|---|
| Python | 3.11 or later (tested 3.14.4) | `python3 --version` | `install.sh` picks the newest of python3.14 to python3.11, or `$PYTHON`. Needs the `venv` module (Debian/Ubuntu: `apt install python3-venv`). |
| Node.js | 22.12 or later (tested 24.14.1) | `node -v` | Required by Vite 8 and TypeScript 7. |
| npm | 10 or later (tested 11.11.0) | `npm -v` | |
| git | 2.20 or later | `git --version` | Used at run time to clone repositories under review. |
| bash | any | | The scripts are bash. |
| OS | macOS or Linux; Windows 11 through WSL 2 | | Native Windows isn't supported. |
| Network | outbound HTTPS | | PyPI and the npm registry during install. At run time: GitHub (cloning) and the model providers you configure. Tests need no network. |
| Disk | about 1 GB | | `.venv` and `node_modules`. |
| Port | 5230 free on 127.0.0.1 | | Change with `PORT=` in `.env`. |

---

## Part 3. Rebuild procedure

Run these commands in order from an empty directory.

### Step 1: create the directory and save this document

```bash
mkdir -p appsec-adjudicator && cd appsec-adjudicator
# Save this document here as REBUILD.md (unchanged; any edit breaks the hash checks).
```

### Step 2: extract the extractor, then all files

The extractor is the Python program between the two `EXTRACTOR` markers below. Save it as `extract_rebuild.py`
exactly as shown, or let this command pull it out of `REBUILD.md`:

```bash
python3 - <<'PY'
from pathlib import Path
t = Path("REBUILD.md").read_text(encoding="utf-8")
b, e = "<!-- EXTRACTOR:" + "BEGIN -->", "<!-- EXTRACTOR:" + "END -->"
block = t[t.index(b) + len(b):t.index(e)]
code = block.split("```python\\n", 1)[1].rsplit("```", 1)[0]
Path("extract_rebuild.py").write_text(code, encoding="utf-8")
print("extract_rebuild.py written")
PY
python3 extract_rebuild.py REBUILD.md .
```

Expected output: `OK: {TOTAL} files written to <dir> and verified (size + SHA-256)`. Any other result means the
document was altered in transit: get a fresh copy. Don't edit hashes.

<!-- EXTRACTOR:BEGIN -->
```python
{EXTRACTOR}```
<!-- EXTRACTOR:END -->

### Step 3: install

```bash
./scripts/install.sh
```

What it does (`scripts/install.sh`):
1. finds Python 3.11 or later and creates `.venv`;
2. installs `backend/requirements-dev.txt` with the pinned `backend/constraints.txt`;
3. copies `.env.example` to `.env` (mode 600) if `.env` doesn't exist;
4. runs `npm ci` in `frontend/`;
5. builds the dashboard into `frontend/dist`.

It takes 2 to 6 minutes. It must end without errors.

### Step 4: configure for verification (no keys needed)

```bash
grep -q '^ENABLE_MOCK_MODELS=' .env && sed -i.bak 's/^ENABLE_MOCK_MODELS=.*/ENABLE_MOCK_MODELS=1/' .env \\
  || echo 'ENABLE_MOCK_MODELS=1' >> .env
rm -f .env.bak; chmod 600 .env
```

The mock models make the app usable without any provider account. Real providers are configured later by the
user (Part 5). Don't invent keys.

---

## Part 4. Verification and acceptance criteria

Run each command from the application directory. Every expected result must match.

| # | Command | Expected result |
|---|---|---|
| 1 | `python3 extract_rebuild.py REBUILD.md .` | `OK: {TOTAL} files ... verified` (rerunning is safe; identical files are rewritten) |
| 2 | `./scripts/test.sh` | Backend: `124 passed`. Dashboard: `Tests  11 passed (11)`. No failures or errors. |
| 3 | `./scripts/check.sh` | Ends with `All checks passed.` (ruff, bandit, pip-audit, npm audit). pip-audit and npm audit need network; a newly published advisory is the only acceptable difference (see Part 8). |
| 4 | `./scripts/start.sh &` then `curl -s http://localhost:5230/api/status` | JSON whose `providers` includes `anthropic`, `openai`, `openai-compatible`, `anthropic-compatible`, `gemini` and (with mock models on) `mock`. |
| 5 | `curl -s -o /dev/null -w '%{{http_code}}' http://localhost:5230/` | `200` (the dashboard). |
| 6 | Smoke test below | Prints `SMOKE OK`. |
| 7 | `ls -l .env` | Mode `-rw-------`. It contains no keys unless the user adds them. |
| 8 | Stop the server (`kill %1`, or Ctrl+C) | The process exits. |

Smoke test (needs the server from check 4; uses only mock models; makes no external calls):

```bash
python3 - <<'PY'
import json, urllib.request
B = "http://localhost:5230"
def call(method, path, body=None):
    data = None if body is None else json.dumps(body).encode()
    req = urllib.request.Request(B + path, data=data, method=method,
                                 headers={{"Content-Type": "application/json", "Origin": B}})
    with urllib.request.urlopen(req) as r:
        return json.loads(r.read() or b"{{}}")
a = call("POST", "/api/models", {{"label": "Smoke careful", "provider": "mock", "model": "careful", "persona": "careful"}})
b = call("POST", "/api/models", {{"label": "Smoke skeptic", "provider": "mock", "model": "skeptic", "persona": "skeptical"}})
p = call("POST", "/api/projects", {{"name": "Smoke", "fp_definition": "Code under tests/ is a false positive.",
                                   "champion_id": a["id"], "challenger_id": b["id"]}})
call("POST", f"/api/projects/{{p['id']}}/findings", {{"title": "SQL injection", "path": "app/users.py", "line": 8}})
imp = call("POST", f"/api/projects/{{p['id']}}/import",
           {{"filename": "f.csv", "format": "auto", "content": "Title,File,Line,Severity\\nXSS,app/admin.py,9,high\\n"}})
assert imp["imported"] == 1, imp
assert len(call("GET", f"/api/projects/{{p['id']}}/findings")["findings"]) == 2
blocked = urllib.request.Request(B + "/api/projects", data=b"{{}}", method="POST",
                                 headers={{"Content-Type": "application/json", "Origin": "https://evil.example"}})
try:
    urllib.request.urlopen(blocked); raise SystemExit("cross-origin request was not blocked")
except urllib.error.HTTPError as e:
    assert e.code == 403
call("DELETE", f"/api/projects/{{p['id']}}")
for m in (a, b):
    call("DELETE", f"/api/models/{{m['id']}}")
print("SMOKE OK")
PY
```

**Acceptance:** checks 1 to 8 all pass. Report the output of checks 2, 3 and 6.

---

## Part 5. Configuration (`.env`)

`.env` lives in the application directory. It's read at startup; the real environment overrides it. It must stay
mode 600 and must never be committed. All values start empty.

| Variable | Meaning |
|---|---|
| `ANTHROPIC_API_KEY`, `ANTHROPIC_AUTH_TOKEN`, `ANTHROPIC_PROFILE` | Claude API (or use `ant auth login`). |
| `AWS_REGION`, `AWS_PROFILE`, `AWS_ACCESS_KEY_ID`, `AWS_SECRET_ACCESS_KEY`, `AWS_SESSION_TOKEN` | Claude on Amazon Bedrock. |
| `GOOGLE_CLOUD_PROJECT`, `CLOUD_ML_REGION` | Claude on Vertex AI (plus `gcloud auth application-default login`). |
| `ANTHROPIC_FOUNDRY_API_KEY`, `ANTHROPIC_FOUNDRY_RESOURCE` | Claude on Microsoft Foundry. |
| `OPENAI_API_KEY`, `OPENAI_BASE_URL` | OpenAI (Responses API). |
| `GEMINI_API_KEY` | Google Gemini. |
| `OPENAI_COMPATIBLE_API_KEY` | Optional shared key for OpenAI-compatible servers. |
| `MODEL_<id>_API_KEY` | Written by the dashboard when a key is pasted for a model. |
| any `NAME` containing KEY, TOKEN, SECRET or PASSWORD | A key you manage yourself and name on a model (read from `.env` only). |
| `GITHUB_TOKEN`, `GITHUB_HOST` | Private repositories (fine-grained token, read-only Contents); GitHub Enterprise host. |
| `GITHUB_PR_TOKEN` | Optional: open pull requests for fixes (Contents and Pull requests read and write). |
| `PORT` (5230), `CONCURRENCY` (2, 1 to 8), `DATA_DIR` (`./data`) | Server port, parallel adjudications, data folder. |
| `ENABLE_MOCK_MODELS` | `1` adds offline mock models. |

---

## Part 6. Application reference

### 6.1 What it does

AppSec Adjudicator is a local web app (FastAPI backend, React dashboard) that decides whether application
security findings reported by frontier models or scanners are **true or false positives**, with a confidence
score. Here's how a run works:
1. Clone one or more GitHub repositories (each with a role) into a read-only workspace.
2. Import findings: SARIF, JSON, Markdown or text, CSV or XLSX, or one at a time.
3. Two different models, the **champion** and the **challenger**, investigate each finding **blind**, with
   read-only code tools (list, read, search, find definitions). They judge validity, exploitability and
   mitigating factors against a plain-language **false-positive definition** for the project.
4. If they disagree, a **rebuttal** round runs, then a **consensus** with a confidence score and the
   agreement level.
5. People record reviews. A **scoreboard** rates each model against them, and the challenger can be promoted.
6. A third model, the **remediator**, can propose a fix as exact edits. A different model **reviews** it, and
   one revision is allowed. The app produces git-style patches; the cloned code is never modified.
7. Reports export as Markdown and JSON.

### 6.2 Run-time layout

- `python -m adjudicator` (from `backend/`, by `scripts/start.sh`) serves the API and the built dashboard
  (`frontend/dist`) at `http://127.0.0.1:5230`.
- Data lives in `DATA_DIR` (default `./data`): `adjudicator.db` (SQLite, WAL, mode 600) and `repos/<repo id>/`
  (shallow clones, symlinks disabled, `.git` removed).
- Background jobs (cloning, adjudication, remediation) are asyncio tasks. Adjudications share a semaphore of size
  `CONCURRENCY`. Jobs interrupted by a restart are marked failed at startup.

### 6.3 Files
""")
w("| Path | Bytes | Purpose |\n|---|---:|---|\n")
for f in files:
    w(f"| `{f['path']}` | {f['bytes']:,} | {purpose(f['path'])} |\n")

w("""
### 6.4 HTTP API

All routes are under `/api`. Every response sets security headers (a strict CSP, `nosniff`, `frame-ancestors
'none'`), and API responses also set `Cache-Control: no-store`. Every request must:
- carry a `Host` of `localhost:<PORT>` or `127.0.0.1:<PORT>`, otherwise it gets a 421;
- for POST, PUT, PATCH and DELETE, have no `Origin` header or the app's own origin, otherwise a 403;
- for POST and PUT, use `Content-Type: application/json` (415) and send `Content-Length` (411), with at most 256 KB
  of body (20 MB for `/import`), otherwise a 413.

Errors are JSON: `{"error": "..."}`.

| Method | Path | Purpose |
|---|---|---|
| GET | `/api/status` | Providers, which have credentials, GitHub token present, running jobs and progress |
| GET, POST | `/api/models` | List or create models (any vendor; write-only `api_key`; custom endpoint settings) |
| PUT, DELETE | `/api/models/{model_id}` | Update or delete a model (delete removes only app-made keys, once unused) |
| POST | `/api/models/{model_id}/test` | One small billed request to check credentials and the model name |
| GET, POST | `/api/projects` | List or create projects (champion, challenger, remediator, false-positive definition, remediation guidance) |
| GET, PUT, DELETE | `/api/projects/{pid}` | Read (with warnings), update or delete a project |
| POST | `/api/projects/{pid}/promote` | Swap champion and challenger |
| POST | `/api/projects/{pid}/repos` | Add a GitHub repository (cloned in the background) |
| POST | `/api/repos/{rid}/sync` | Re-clone |
| PUT, DELETE | `/api/repos/{rid}` | Change role, or remove a repository and its clone |
| GET | `/api/projects/{pid}/code?repo=&path=&start=&end=` | Read cited code (confined to the clone) |
| GET | `/api/projects/{pid}/findings` | Findings with latest verdict, review and fix status |
| POST | `/api/projects/{pid}/import` | Import a file or pasted text (`format`: auto, sarif, json, text, csv, xlsx; xlsx as base64) |
| GET | `/api/import-template.csv` | CSV template for bulk import |
| POST | `/api/projects/{pid}/findings` | Add one finding |
| GET, DELETE | `/api/findings/{fid}` | Finding with adjudications and remediations; delete |
| PUT | `/api/findings/{fid}/review` | Human review (true_positive, false_positive or needs_review) |
| POST | `/api/projects/{pid}/adjudicate` | Adjudicate selected, pending or all findings |
| POST | `/api/findings/{fid}/adjudicate` | Adjudicate one finding |
| POST | `/api/projects/{pid}/remediate` | Write fixes for selected or confirmed findings |
| POST | `/api/findings/{fid}/remediate` | Write a fix for one finding |
| GET | `/api/remediations/{rem_id}` | Fix details (edits, patches, review, revision) |
| GET | `/api/remediations/{rem_id}/patch?repo=` | Download one repository's patch (text/x-diff attachment) |
| PUT | `/api/remediations/{rem_id}/decision` | Accept or reject a fix |
| POST | `/api/remediations/{rem_id}/pull-request` | Push one repository's patch to a new branch and open a draft pull request; 409 if the repository was replaced since the fix (checked against the fix's recorded `targets`) |
| GET | `/api/projects/{pid}/scoreboard` | Model accuracy against human reviews |
| GET | `/api/projects/{pid}/report.md`, `/report.json` | Export reports |

### 6.5 Data model (SQLite, `PRAGMA user_version = 1`)

| Table | Holds |
|---|---|
| `models` | id, label, provider, model, options (JSON: effort, tool budget; for custom endpoints: base URL, auth header, headers, query, API style, vendor, strict; `api_key_env` = the **name** of the .env variable, never the key) |
| `projects` | name, false-positive definition, champion, challenger, remediator, remediation guidance |
| `repos` | project, name, URL, ref, role, status, detail, commit SHA, synced time |
| `findings` | project, external id, title, severity, CWE, repo, path, line, description, source, raw JSON |
| `adjudications` | finding, status, label, confidence, TP probability, agreement, data (both judges' verdicts and trails), error |
| `remediations` | finding, status, outcome, data (fix, patches, review, revision), error, decision, decision note |
| `reviews` | finding, human label, note |
| `app_keys` | names (no values) of .env variables the app created for model keys |

### 6.6 Security invariants (the tests enforce these; don't weaken them)

- The server binds to 127.0.0.1. It applies the Host check, the Origin check, JSON-only bodies, required
  Content-Length, body limits and the CSP described in 6.4.
- API keys live only in `.env` (mode 600, written atomically) and the process environment. They're never stored
  in the database, returned by the API or logged. Errors pass through `redact()`, which removes known key shapes
  and every loaded key value.
- Per-model keys are read from `.env` only. A custom model can't use a built-in credential (`ENV_KEYS` except
  `OPENAI_COMPATIBLE_API_KEY`), even one it named before that name became built in: `Settings.model_key` returns
  nothing for it and the Models page warns. A model's key goes only to its own base URL, in the chosen
  header only.
- Cloning allows HTTPS only, disables symlinks and hooks, and sends the token as a one-command HTTP header
  in git's environment (`GIT_CONFIG_PARAMETERS`, never argv), never in the URL. File access is confined to the clone by resolved path, and `.git` is blocked.
- Repository content and findings are untrusted. Prompts say so, tool output is capped, and Markdown reports
  escape model and scanner text.
- Fixes are proposals: edits are validated (exact, unique matches, limits, confinement). Patches are generated,
  and the clone is never written. Pushing happens only on request with `GITHUB_PR_TOKEN`: a new branch (never
  force, never an existing branch) and a draft pull request; never a merge.
- SQL is parameterised, and UPDATE column names come from an allowlist (`store.UPDATABLE`).

---

## Part 7. Daily use after the rebuild

- Start: `./scripts/start.sh`, then open http://localhost:5230.
- Development (hot reload, dashboard on :5173): `./scripts/dev.sh`.
- Tests: `./scripts/test.sh`. Code checks: `./scripts/check.sh`.
- The user guide is `README.md`; the design is `ARCHITECTURE.md`.

---

## Part 8. Troubleshooting (environment problems)

| Symptom | Cause and fix |
|---|---|
| Extractor: "content doesn't match its recorded size/SHA-256" | The document was altered (line endings, an editor or a chat tool reflowing text). Nothing was written. Get an unmodified copy. The extractor already accepts CRLF documents; other changes aren't recoverable. Don't edit hashes. |
| Extractor: "already exists with different content" | The directory isn't empty. Use a fresh directory, or `--force` to overwrite. |
| `Python 3.11 or later is required` | Install Python 3.11 or later, or run `PYTHON=/path/to/python3.12 ./scripts/install.sh`. |
| `No module named venv` / `ensurepip is not available` | Debian/Ubuntu: `sudo apt install python3-venv` (or `python3.X-venv`). |
| pip: no matching distribution for a pinned version | The Python version is too new or too old for a pinned wheel. Use Python 3.12 to 3.14. Don't change the pins. |
| pip or npm: SSL certificate errors behind a corporate proxy | Set `PIP_CERT=/path/to/corp-ca.pem` and `npm config set cafile /path/to/corp-ca.pem` (or `NODE_EXTRA_CA_CERTS`). Set `HTTPS_PROXY` if a proxy is required. |
| `npm ci` fails: engine or `Unsupported engine` | Node.js older than 22.12. Install Node 22 LTS or later. |
| Port 5230 in use | Set `PORT=5231` in `.env`. The allowed Host and Origin values follow `PORT` automatically. |
| `check.sh`: pip-audit or npm audit report a new advisory | A vulnerability was published after commit `{commit}`. Report it. Rebuilding exactly means not upgrading. The user decides whether to update. |
| Tests fail on a slow machine with timeouts | Rerun once. The tests are deterministic and use local fake servers only. |
| Dashboard shows "hasn't been built yet" | Run `./scripts/build.sh`, then restart. |

---

## Part 9. Embedded files

Each file sits between a `<!-- FILE ... -->` marker (path, size in bytes, SHA-256 and mode) and
`<!-- /FILE -->`. The content is exactly the text inside the fence; every non-empty file ends with a single
newline after its last line. Fences use four or more backticks, so files that contain Markdown fences stay intact.

### 9.1 Manifest

""")
w(f"<!-- FILES_TOTAL={TOTAL} -->\n\n| # | Path | Mode | Bytes | SHA-256 |\n|---:|---|---|---:|---|\n")
for n, f in enumerate(files, 1):
    w(f"| {n} | `{f['path']}` | {f['mode']} | {f['bytes']} | `{f['sha256']}` |\n")
w("\n### 9.2 Files\n")
for f in files:
    fence = fence_for(f["text"])
    body = f["text"][:-1] if f["text"].endswith("\n") else f["text"]
    w(f"\n#### `{f['path']}`\n\n")
    w(f'<!-- FILE path="{f["path"]}" bytes={f["bytes"]} sha256={f["sha256"]} mode={f["mode"]} -->\n')
    w(f"{fence}{lang(f['path'])}\n")
    if f["bytes"]:
        w(body + "\n")
    w(f"{fence}\n<!-- /FILE -->\n")
w("\n---\n\nEnd of document.\n")

doc = "".join(parts)
# The bootstrap in Part 3 takes the first marker pair; it must hold the real extractor, not a quoted copy.
_b, _e = "<!-- EXTRACTOR:" + "BEGIN -->", "<!-- EXTRACTOR:" + "END -->"
_first = doc[doc.index(_b) + len(_b):doc.index(_e)]
if _first.split("```python\n", 1)[1].rsplit("```", 1)[0] != EXTRACTOR:
    raise SystemExit("the first EXTRACTOR block in the document is not the extractor")
OUT.write_text(doc, encoding="utf-8")
print(f"{OUT}: {len(doc):,} characters, {TOTAL} files, commit {commit}")
