"""Cloning repositories and the read-only code tools the judges use.

Everything here treats repository content as untrusted: paths are confined to the repository root by resolved path,
symlinks are checked out as plain files, binaries and large files are skipped, and output is capped. Nothing from a
repository is ever executed.
"""

from __future__ import annotations

import asyncio
import base64
import fnmatch
import os
import re
import shutil
import stat
from collections import Counter
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

MAX_FILE_BYTES = 1_000_000          # larger files are skipped by search and reading
MAX_READ_LINES = 300
MAX_OUTPUT_CHARS = 12_000
MAX_SEARCH_HITS = 60
SKIP_DIRS = {".git", "node_modules", "vendor", "dist", "build", "target", ".venv", "venv", "__pycache__",
             ".next", ".tox", ".mypy_cache", ".pytest_cache", "bower_components", ".gradle", ".idea", "coverage"}
LANGUAGES = {
    ".py": "Python", ".js": "JavaScript", ".jsx": "JavaScript", ".mjs": "JavaScript", ".cjs": "JavaScript",
    ".ts": "TypeScript", ".tsx": "TypeScript", ".java": "Java", ".kt": "Kotlin", ".go": "Go", ".rb": "Ruby",
    ".php": "PHP", ".cs": "C#", ".rs": "Rust", ".c": "C", ".h": "C", ".cpp": "C++", ".cc": "C++", ".hpp": "C++",
    ".swift": "Swift", ".scala": "Scala", ".sql": "SQL", ".sh": "Shell", ".yaml": "YAML", ".yml": "YAML",
    ".tf": "Terraform", ".html": "HTML", ".vue": "Vue", ".svelte": "Svelte", ".json": "JSON", ".xml": "XML",
}
FRAMEWORK_HINTS = {
    "package.json": ["express", "fastify", "koa", "next", "nestjs", "@nestjs/core", "react", "vue", "angular",
                     "helmet", "passport", "jsonwebtoken", "sequelize", "typeorm", "prisma", "mongoose", "graphql"],
    "requirements.txt": ["django", "flask", "fastapi", "sqlalchemy", "pyjwt", "jinja2", "requests", "celery"],
    "pyproject.toml": ["django", "flask", "fastapi", "sqlalchemy", "pyjwt", "jinja2", "requests", "celery"],
    "pom.xml": ["spring-boot", "spring-security", "hibernate", "jackson", "struts", "log4j"],
    "build.gradle": ["spring-boot", "spring-security", "hibernate", "jackson", "ktor"],
    "go.mod": ["gin-gonic", "echo", "fiber", "gorilla/mux", "grpc", "gorm"],
    "Gemfile": ["rails", "sinatra", "devise", "rack"],
    "composer.json": ["laravel", "symfony", "twig", "doctrine"],
}
DEF_PATTERNS = [
    r"^\s*(?:async\s+)?def\s+{n}\b", r"^\s*class\s+{n}\b",                                  # Python, Ruby class
    r"\bfunction\s*\*?\s*{n}\s*\(", r"\b(?:const|let|var)\s+{n}\s*=",                     # JavaScript
    r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?{n}\s*\(.*\)\s*\{{",                   # JS/TS methods
    r"^\s*func\s+(?:\([^)]*\)\s*)?{n}\s*\(",                                               # Go
    r"\b(?:public|private|protected|static|final|override|internal|suspend|fun)\b[^;=]*\b{n}\s*\(",  # Java/Kotlin/C#
    r"^\s*def\s+(?:self\.)?{n}\b",                                                         # Ruby
    r"^\s*(?:pub\s+)?fn\s+{n}\b", r"^\s*(?:interface|type|struct|enum)\s+{n}\b",          # Rust, TS types
]


class RepoError(Exception):
    """Shown to the user (or returned to the model as a tool error)."""


# ---------- cloning ----------

_NAME_RE = re.compile(r"^[A-Za-z0-9_.-]{1,100}$")
_REF_RE = re.compile(r"^[A-Za-z0-9_./-]{1,200}$")


def parse_github_url(url: str, host: str = "github.com") -> tuple[str, str, str]:
    """'https://github.com/owner/name(.git)' -> (clean URL, owner, name). Only HTTPS GitHub URLs are accepted."""
    url = (url or "").strip()
    parts = urlsplit(url)
    if parts.scheme != "https" or (parts.hostname or "").lower() != host.lower() or parts.port or parts.username:
        raise RepoError(f"Use an HTTPS GitHub address, for example https://{host}/owner/repository")
    segs = [s for s in parts.path.split("/") if s]
    if len(segs) < 2:
        raise RepoError(f"Use an HTTPS GitHub address, for example https://{host}/owner/repository")
    owner, name = segs[0], segs[1].removesuffix(".git")
    if not (_NAME_RE.match(owner) and _NAME_RE.match(name)) or name in {".", ".."} or owner in {".", ".."}:
        raise RepoError("That repository name isn't valid")
    return f"https://{host}/{owner}/{name}.git", owner, name


def check_ref(ref: str) -> str:
    ref = (ref or "").strip()
    if ref and (not _REF_RE.match(ref) or ref.startswith(("-", "/")) or ".." in ref or ref.endswith((".lock", "/"))):
        raise RepoError("That branch or tag name isn't valid")
    return ref


def repo_dir(data_dir: Path, repo_id: str) -> Path:
    return data_dir / "repos" / repo_id


def auth_env(token: str, host: str) -> dict[str, str]:
    """The token as an HTTP header for one git command, passed in its environment.

    Never in the command line, which other users of the machine can read in the process list; never in a URL or
    written to .git/config. GIT_CONFIG_PARAMETERS is how git itself hands `-c` settings to the programs it runs,
    and it works with every git version (GIT_CONFIG_COUNT needs 2.31)."""
    if not token:
        return {}
    basic = base64.b64encode(f"x-access-token:{token}".encode()).decode()
    setting = f"http.https://{host}/.extraheader=Authorization: Basic {basic}"
    return {"GIT_CONFIG_PARAMETERS": "'" + setting.replace("'", "'\\''") + "'"}


async def clone(url: str, ref: str, dest: Path, token: str = "", host: str = "github.com",
                time_limit: float = 600) -> str:
    """Shallow-clones into dest (replacing it) and returns the commit SHA."""
    clean, _owner, _name = parse_github_url(url, host)
    ref = check_ref(ref)
    tmp = dest.with_name(dest.name + ".tmp")
    shutil.rmtree(tmp, ignore_errors=True)
    tmp.parent.mkdir(parents=True, exist_ok=True)
    args = ["git",
            "-c", "protocol.allow=never", "-c", "protocol.https.allow=always",  # HTTPS only, even for redirects
            "-c", "core.symlinks=false",                                       # symlinks become plain files
            "-c", "core.hooksPath=/dev/null", "-c", "credential.helper="]
    args += ["clone", "--depth", "1", "--no-tags", "--single-branch"]
    if ref:
        args += ["--branch", ref]
    args += ["--", clean, str(tmp)]
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "GIT_TERMINAL_PROMPT": "0",
           "GIT_ASKPASS": "", "GIT_CONFIG_NOSYSTEM": "1", "LANG": "C", **auth_env(token, host)}
    try:
        proc = await asyncio.create_subprocess_exec(*args, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE, env=env)
    except FileNotFoundError:
        raise RepoError("Git isn't installed, or isn't on the PATH") from None
    try:
        _out, err = await asyncio.wait_for(proc.communicate(), time_limit)
    except TimeoutError:
        proc.kill()
        shutil.rmtree(tmp, ignore_errors=True)
        raise RepoError("Cloning took too long") from None
    if proc.returncode != 0:
        shutil.rmtree(tmp, ignore_errors=True)
        msg = err.decode(errors="replace")
        if token:
            msg = msg.replace(token, "***")
        if "not found" in msg.lower() or "could not read" in msg.lower() or "authentication" in msg.lower():
            raise RepoError("GitHub refused access: check the address, and for a private repository set "
                            "GITHUB_TOKEN in .env")
        if "remote branch" in msg.lower():
            raise RepoError(f"The branch or tag '{ref}' doesn't exist")
        raise RepoError("Cloning failed: " + msg.strip().splitlines()[-1][:300] if msg.strip() else "Cloning failed")
    sha = (tmp / ".git" / "HEAD").read_text().strip() if (tmp / ".git" / "HEAD").exists() else ""
    if sha.startswith("ref:"):
        ref_file = tmp / ".git" / sha.split(" ", 1)[1].strip()
        sha = ref_file.read_text().strip() if ref_file.exists() else ""
        if not sha:
            packed = tmp / ".git" / "packed-refs"
            sha = packed.read_text().split()[0] if packed.exists() else ""
    shutil.rmtree(tmp / ".git", ignore_errors=True)  # history isn't needed, and drops anything git-specific
    shutil.rmtree(dest, ignore_errors=True)
    tmp.rename(dest)
    return sha[:40]


# ---------- the workspace the judges see ----------

@dataclass
class Repo:
    name: str
    root: Path
    role: str = ""
    url: str = ""


def _is_text(path: Path) -> bool:
    try:
        with path.open("rb") as f:
            return b"\0" not in f.read(4096)
    except OSError:
        return False


class Workspace:
    """All repositories of one project, addressed by name."""

    def __init__(self, repos: list[Repo]):
        self.repos = {r.name: r for r in repos}
        self._files: dict[str, list[str]] = {}

    # ----- paths -----
    def repo(self, name: str) -> Repo:
        if name in self.repos:
            return self.repos[name]
        lowered = {k.lower(): v for k, v in self.repos.items()}
        if name.lower() in lowered:
            return lowered[name.lower()]
        raise RepoError(f"No repository named '{name}'. Repositories: {', '.join(self.repos) or 'none'}")

    def resolve(self, repo: str, path: str) -> tuple[Repo, Path]:
        r = self.repo(repo)
        rel = (path or "").strip().lstrip("/").replace("\\", "/")
        if rel.startswith("./"):
            rel = rel[2:]
        root = r.root.resolve()
        target = (root / rel).resolve()
        if target != root and root not in target.parents:
            raise RepoError("That path is outside the repository")
        if ".git" in Path(rel).parts:
            raise RepoError("That path is outside the repository")
        return r, target

    def files(self, repo: str) -> list[str]:
        """Relative paths of the repository's text-like files (cached)."""
        r = self.repo(repo)
        if r.name not in self._files:
            out = []
            root = r.root.resolve()
            for dirpath, dirnames, filenames in os.walk(root):
                dirnames[:] = sorted(d for d in dirnames if d not in SKIP_DIRS and not d.startswith(".git"))
                relative_dir = Path(dirpath).relative_to(root).as_posix()
                prefix = "" if relative_dir == "." else f"{relative_dir}/"
                for fn in sorted(filenames):
                    try:
                        info = os.lstat(os.path.join(dirpath, fn))
                    except OSError:
                        continue
                    if stat.S_ISLNK(info.st_mode) or info.st_size > MAX_FILE_BYTES:
                        continue
                    out.append(prefix + fn)
                    if len(out) >= 50_000:
                        break
            self._files[r.name] = out
        return self._files[r.name]

    def locate(self, repo: str, path: str) -> tuple[str, str] | None:
        """Finds a file by repository and path, falling back to the closest path suffix in any repository."""
        path = (path or "").strip().lstrip("/").replace("\\", "/")
        if not path:
            return None
        names = [repo] if repo and repo in self.repos else []
        names += [n for n in self.repos if n not in names]
        for n in names:
            if path in self.files(n):
                return n, path
        parts = path.split("/")
        for k in range(len(parts) - 1, 0, -1):
            suffix = "/".join(parts[-k:])
            for n in names:
                hits = [f for f in self.files(n) if f == suffix or f.endswith("/" + suffix)]
                if len(hits) == 1:
                    return n, hits[0]
        return None

    # ----- tools -----
    def overview(self) -> list[dict]:
        out = []
        for r in self.repos.values():
            files = self.files(r.name)
            langs = Counter(LANGUAGES.get(Path(f).suffix.lower()) for f in files)
            langs.pop(None, None)
            frameworks = set()
            for f in files:
                base = Path(f).name
                if base in FRAMEWORK_HINTS and f.count("/") <= 2:
                    try:
                        text = (r.root / f).read_text(errors="replace")[:200_000].lower()
                    except OSError:
                        continue
                    frameworks.update(h for h in FRAMEWORK_HINTS[base] if h in text)
            top = sorted({f.split("/")[0] + ("/" if "/" in f else "") for f in files})[:40]
            out.append({"name": r.name, "role": r.role, "url": r.url, "files": len(files),
                        "languages": [lang for lang, _ in langs.most_common(6)], "frameworks": sorted(frameworks),
                        "top_level": top})
        return out

    def list_directory(self, repo: str, path: str = "") -> str:
        r, target = self.resolve(repo, path)
        if not target.is_dir():
            raise RepoError(f"'{path}' isn't a directory in {r.name}")
        entries = []
        for p in sorted(target.iterdir()):
            if p.name in SKIP_DIRS or p.name.startswith(".git"):
                continue
            entries.append(p.name + ("/" if p.is_dir() and not p.is_symlink() else ""))
        text = "\n".join(entries[:400]) or "(empty)"
        return _cap(f"{r.name}:{path or '.'}\n{text}" + ("\n… more entries not shown" if len(entries) > 400 else ""))

    def read_file(self, repo: str, path: str, start_line: int = 1, end_line: int = 0) -> str:
        r, target = self.resolve(repo, path)
        if not target.is_file():
            raise RepoError(f"'{path}' isn't a file in {r.name}")
        if target.stat().st_size > MAX_FILE_BYTES or not _is_text(target):
            raise RepoError(f"'{path}' is binary or larger than 1 MB")
        lines = target.read_text(errors="replace").splitlines()
        start = max(1, int(start_line or 1))
        end = int(end_line or 0) or start + MAX_READ_LINES - 1
        end = min(len(lines), end, start + MAX_READ_LINES - 1)
        body = "\n".join(f"{i:>5}  {lines[i - 1]}" for i in range(start, end + 1))
        more = f"\n… file has {len(lines)} lines" if end < len(lines) else ""
        return _cap(f"{r.name}:{_rel(r, target)} lines {start}-{end}\n{body}{more}")

    def search_code(self, query: str, repo: str = "", path_glob: str = "", regex: bool = False,
                    max_hits: int = MAX_SEARCH_HITS) -> str:
        if not query or len(query) > 300:
            raise RepoError("Give a search query of 1–300 characters")
        try:
            pattern = re.compile(query if regex else re.escape(query), re.IGNORECASE)
        except re.error as e:
            raise RepoError(f"Invalid regular expression: {e}") from None
        prefilter = _file_prefilter(query, pattern, regex)
        names = [self.repo(repo).name] if repo else list(self.repos)
        hits: list[str] = []
        scanned = 0
        for n in names:
            r = self.repos[n]
            for rel in self.files(n):
                if path_glob and not fnmatch.fnmatch(rel, path_glob):
                    continue
                p = r.root / rel
                scanned += 1
                try:
                    if prefilter and not prefilter(p):
                        continue
                    with p.open("r", errors="replace") as f:
                        for i, line in enumerate(f, 1):
                            if pattern.search(line[:2000]):
                                hits.append(f"{n}:{rel}:{i}: {line.strip()[:240]}")
                                if len(hits) >= max_hits:
                                    more = f"\n… stopped at {max_hits} matches; narrow the search"
                                    return _cap("\n".join(hits) + more)
                except (OSError, UnicodeError):
                    continue
        return _cap("\n".join(hits) if hits else f"No matches in {scanned} files")

    def find_definitions(self, symbol: str, repo: str = "") -> str:
        if not re.fullmatch(r"[A-Za-z_$][A-Za-z0-9_$]{0,100}", symbol or ""):
            raise RepoError("Give a single identifier, for example getUserById")
        pats = [re.compile(p.format(n=re.escape(symbol))) for p in DEF_PATTERNS]
        needle = symbol.encode()
        names = [self.repo(repo).name] if repo else list(self.repos)
        hits = []
        for n in names:
            for rel in self.files(n):
                if Path(rel).suffix.lower() not in LANGUAGES:
                    continue
                path = self.repos[n].root / rel
                try:
                    if needle not in path.read_bytes():  # ASCII, so the same in bytes in any ASCII-based encoding
                        continue
                    with path.open("r", errors="replace") as f:
                        for i, line in enumerate(f, 1):
                            if symbol in line and any(p.search(line) for p in pats):
                                hits.append(f"{n}:{rel}:{i}: {line.strip()[:240]}")
                except OSError:
                    continue
                if len(hits) >= 40:
                    break
        return _cap("\n".join(hits) if hits else f"No definition of '{symbol}' found")

    # ----- helpers for the context pack -----
    def snippet(self, repo: str, path: str, line: int | None, radius: int = 40) -> tuple[str, list[str]]:
        _r, target = self.resolve(repo, path)
        lines = target.read_text(errors="replace").splitlines()
        center = max(1, min(len(lines), int(line or 1)))
        start, end = max(1, center - radius), min(len(lines), center + radius)
        marked = [f"{'>' if i == center and line else ' '}{i:>5}  {lines[i - 1]}" for i in range(start, end + 1)]
        return "\n".join(marked), lines

    @staticmethod
    def enclosing_symbol(lines: list[str], line: int | None) -> str:
        if not line:
            return ""
        # Definitions start a line (after modifiers); comment lines are skipped, so text such as "this function
        # is safe" in a comment can't name the symbol.
        rx = re.compile(
            r"^\s*(?:export\s+)?(?:default\s+)?(?:async\s+)?(?:pub\s+)?(?:def|function\*?|func|fn|sub)\s+"
            r"(?:\([^)]*\)\s*)?(?:self\.)?([A-Za-z_$][\w$]*)\s*(?=[(<{:]|$)|"
            r"^\s*(?:export\s+)?(?:(?:const|let|var)\s+)?([A-Za-z_$][\w$]*)\s*[:=]\s*(?:async\s*)?"
            r"(?:function\b|\([^)]*\)\s*=>|[A-Za-z_$][\w$]*\s*=>)|"
            r"^\s*(?:(?:public|private|protected|static|final|override|internal|suspend|fun)\s+)+"
            r"[^(=;]*?\b([A-Za-z_$][\w$]*)\s*\(")
        def indent(s: str) -> int:
            return len(s) - len(s.lstrip(" \t"))

        target = min(line, len(lines)) - 1
        if target < 0:
            return ""
        # A definition encloses the line only if it is indented less than it (or is the line itself) and its
        # body continues past its first line: one-line helpers such as `const $ = (s) => q(s);` don't count.
        limit = indent(lines[target]) if lines[target].strip() else None
        for i in range(target, max(-1, line - 200), -1):
            text = lines[i]
            if re.match(r"\s*(#|//|/\*|\*|--|<!--)", text):
                continue
            if i != target:
                if limit is not None and text.strip() and indent(text) >= limit:
                    continue
                end = text.rstrip()
                if end.endswith(";") or ("=>" in end and not end.endswith(("{", "(", "=>", "["))) \
                        or re.search(r"\bdef\b.*\)\s*(->[^:]*)?:\s*[^\s#]", end):
                    continue
            m = rx.search(text)
            if m:
                name = next(g for g in m.groups() if g)
                if name not in {"if", "for", "while", "switch", "catch", "return", "function"}:
                    return name
        return ""


# Searching a whole file in one call is much faster than line by line, so files with no match are skipped that way
# first. The check must find every match the line-by-line search would. A literal qualifies; when it and the file
# are ASCII, case folding is plain lower-casing, so the file's bytes are checked without decoding. A regular
# expression qualifies with ^ matching at each line, unless it has context-sensitive assertions
# or can commit to a match without backtracking (lookarounds, atomic groups, possessive repeats).
# A file with a line over 2000 characters is searched line by line because that search clips the line.
_WHOLE_FILE_UNSAFE = re.compile(r"\$|\\[ABZz]|\(\?(?:[=!>]|<[=!]|[a-zA-Z]*[x-])|[?*+}]\+")


def _has_long_line(text: str) -> bool:
    return len(text) > 2000 and max(map(len, text.split("\n"))) > 2000


def _file_prefilter(query: str, pattern: re.Pattern, regex: bool) -> Callable[[Path], bool] | None:
    if not regex:
        if not query.isascii() or "\r" in query or "\n" in query:  # text mode turns \r\n into \n
            return lambda path: bool(pattern.search(path.read_text(errors="replace")))
        needle = query.lower().encode()

        def literal(path: Path) -> bool:
            data = path.read_bytes()
            if data.isascii():
                return needle in data.lower()
            return bool(pattern.search(path.read_text(errors="replace")))
        return literal
    if _WHOLE_FILE_UNSAFE.search(pattern.pattern):
        return None
    whole = re.compile(pattern.pattern, pattern.flags | re.MULTILINE)

    def regex_file(path: Path) -> bool:
        text = path.read_text(errors="replace")
        return _has_long_line(text) or bool(whole.search(text))
    return regex_file


def _rel(r: Repo, p: Path) -> str:
    return p.resolve().relative_to(r.root.resolve()).as_posix()


def _cap(text: str) -> str:
    return text if len(text) <= MAX_OUTPUT_CHARS else text[:MAX_OUTPUT_CHARS] + "\n… output truncated"
