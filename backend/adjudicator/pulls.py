"""Opening a pull request for a reviewed fix.

The app's clones have no history and are never written to, so this works in a fresh, temporary checkout:
1. fetch the commit the fix was written against (one commit, no history);
2. apply the exact patch the user reviewed with `git apply` (it refuses if the patch no longer fits);
3. commit it on a new branch and push that branch (never force, never to an existing branch);
4. open a draft pull request into the repository's configured branch (or its default branch).

It uses its own token, GITHUB_PR_TOKEN, so the token that clones for the judges can stay read-only. The token is
sent as an HTTP header for each git command (through its environment, not its command line) and API call: never
in a URL, a file or the clone's config.
Nothing here runs code from the repository: hooks are disabled and nothing is checked out but plain files.
"""

import asyncio
import json
import os
import re
import shutil
import ssl
import tempfile
import urllib.error
import urllib.request
from urllib.parse import quote
from pathlib import Path

import certifi

from .repos import auth_env, check_ref, parse_github_url

AUTHOR = ("AppSec Adjudicator", "appsec-adjudicator@localhost")
MAX_BODY = 60_000           # GitHub's limit is 65,536 characters
# Only HTTPS remotes, even for redirects. Tests replace this to push to a local repository.
PROTOCOLS = ["-c", "protocol.allow=never", "-c", "protocol.https.allow=always"]


class PullError(Exception):
    """A problem to show the user (already free of secrets)."""


def api_base(host: str) -> str:
    return "https://api.github.com" if host.lower() == "github.com" else f"https://{host}/api/v3"


def remote_url(url: str) -> str:
    """Where to fetch and push. Tests replace this with a local path."""
    return url


def _scrub(text: str, token: str) -> str:
    return text.replace(token, "***") if token else text


# ---------- GitHub REST API ----------

def _request(method: str, url: str, token: str, body: dict | None = None) -> tuple[int, dict]:
    """One API call. Returns (status, JSON body); network failures raise PullError."""
    if not url.startswith("https://"):
        raise PullError("The GitHub API address must use HTTPS")
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method=method, headers={  # noqa: S310 - https checked above
        "Authorization": f"Bearer {token}", "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28", "User-Agent": "appsec-adjudicator",
        **({"Content-Type": "application/json"} if data else {})})
    ctx = _tls()
    try:
        # The scheme is checked above: only https.
        with urllib.request.urlopen(req, timeout=30, context=ctx) as r:  # noqa: S310  # nosec
            return r.status, json.loads(r.read() or b"{}")
    except urllib.error.HTTPError as e:
        try:
            payload = json.loads(e.read() or b"{}")
        except ValueError:
            payload = {}
        return e.code, payload if isinstance(payload, dict) else {}
    except (urllib.error.URLError, TimeoutError, OSError) as e:
        raise PullError(f"Couldn't reach GitHub: {_scrub(str(e), token)[:200]}") from None


def _tls() -> ssl.SSLContext:
    """Certificates are always verified. Trusted: the system's certificate authorities (including SSL_CERT_FILE and
    SSL_CERT_DIR, as git uses them, so a company's own CA works) plus certifi's bundle, for Pythons that have no
    system store."""
    ctx = ssl.create_default_context()
    ctx.load_verify_locations(cafile=certifi.where())
    return ctx


def _message(payload: dict) -> str:
    msg = str(payload.get("message") or "")
    details = [str(e.get("message") or e.get("code") or "") for e in payload.get("errors") or []
               if isinstance(e, dict)]
    return "; ".join(x for x in [msg, *details] if x)[:300]


async def _api(method: str, path: str, token: str, host: str, body: dict | None = None) -> tuple[int, dict]:
    return await asyncio.to_thread(_request, method, api_base(host) + path, token, body)


# ---------- git ----------

async def _git(args: list[str], cwd: Path, token: str, host: str, time_limit: float = 300) -> str:
    cmd = ["git", *PROTOCOLS, "-c", "core.symlinks=false", "-c", "core.hooksPath=/dev/null",
           "-c", "credential.helper=", "-c", f"user.name={AUTHOR[0]}", "-c", f"user.email={AUTHOR[1]}", *args]
    env = {"PATH": os.environ.get("PATH", ""), "HOME": str(cwd), "GIT_TERMINAL_PROMPT": "0", "GIT_ASKPASS": "",
           "GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": "/dev/null", "LANG": "C", **auth_env(token, host)}
    try:
        proc = await asyncio.create_subprocess_exec(*cmd, cwd=cwd, env=env, stdout=asyncio.subprocess.PIPE,
                                                    stderr=asyncio.subprocess.PIPE)
    except FileNotFoundError:
        raise PullError("Git isn't installed, or isn't on the PATH") from None
    try:
        out, err = await asyncio.wait_for(proc.communicate(), time_limit)
    except TimeoutError:
        proc.kill()
        raise PullError(f"git {args[0]} took too long") from None
    if proc.returncode != 0:
        msg = _scrub(err.decode(errors="replace") or out.decode(errors="replace"), token).strip()
        raise PullError(msg.splitlines()[-1][:300] if msg else f"git {args[0]} failed")
    return out.decode(errors="replace")


# ---------- the pull request ----------

def _slug(text: str, size: int) -> str:
    return re.sub(r"[^a-z0-9]+", "-", (text or "").lower()).strip("-")[:size].strip("-")


def branch_name(title: str, rem_id: str, repo: str = "") -> str:
    """One branch per fix and repository: the same remote can be in a project twice (at main and at a release
    branch, say), and one fix can change both."""
    parts = [_slug(title, 40) or "finding", _slug(repo, 24), rem_id[:8]]
    return "adjudicator/fix-" + "-".join(x for x in parts if x)


def _quiet(text: str) -> str:
    """Model-written text can't notify people or teams: '@name' gets a zero-width space after the '@'."""
    return re.sub(r"@(?=[A-Za-z0-9_-])", "@​", text or "")


def pr_title(finding: dict) -> str:
    return _quiet(f"Fix: {finding.get('title') or 'security finding'}")[:200]


def pr_body(finding: dict, rem: dict, repo: str) -> str:
    d = rem.get("data") or {}
    fix, review = d.get("fix") or {}, d.get("review")
    where = f"`{finding.get('path')}:{finding.get('line')}`" if finding.get("line") else f"`{finding.get('path')}`"
    facts = ", ".join(x for x in [finding.get("severity"), finding.get("cwe")] if x)
    ref = f"`{finding['external_id']}` " if finding.get("external_id") else ""
    lines = [
        f"Proposed by **AppSec Adjudicator** for finding {ref}**{finding.get('title', '')}**"
        + (f" ({facts})" if facts else "") + (f" at {where}" if finding.get("path") else "") + ".",
        "",
        "> [!WARNING]",
        "> This change was written and reviewed by AI models. Review it and run the tests before merging.",
        "", "### Summary", fix.get("summary", ""),
        "", "### Root cause", fix.get("root_cause", ""),
        "", "### Approach", fix.get("approach", ""),
    ]
    if fix.get("tests"):
        lines += ["", "### Suggested tests", *[f"- {t}" for t in fix["tests"]]]
    if fix.get("risks"):
        lines += ["", "### Risks", *[f"- {t}" for t in fix["risks"]]]
    if review:
        verdict = {"approve": "Approved", "request_changes": "Changes requested", "reject": "Rejected"}.get(
            review.get("verdict"), review.get("verdict", ""))
        who = (d.get("reviewer") or {}).get("model_label", "the reviewer")
        lines += ["", "### Review", f"**{verdict}** by {who}. Fixes the vulnerability: "
                  f"{review.get('fixes_vulnerability')}; regression risk: {review.get('regression_risk')}; "
                  f"confidence {review.get('confidence')}%.", "", review.get("summary", "")]
        lines += [f"- **{i.get('severity')}:** {i.get('description')}" for i in review.get("issues") or []]
    else:
        lines += ["", "### Review", "This fix wasn't reviewed by a second model."]
    files = [f for f in d.get("files") or [] if f.get("repo") == repo]
    if files:
        lines += ["", "### Files", *[f"- `{f['path']}` ({f['status']}, +{f['additions']} −{f['deletions']})"
                                     for f in files]]
    author = (d.get("remediator") or {}).get("model_label", "")
    lines += ["", "---", f"Written by {author or 'the remediator'}."
              + (f" Decision in AppSec Adjudicator: {rem['decision']}." if rem.get("decision") else "")]
    body = _quiet("\n".join(str(x) for x in lines))
    return body if len(body) <= MAX_BODY else body[:MAX_BODY - 40] + "\n\n…(shortened)"


async def open_pull_request(*, url: str, ref: str, base_commit: str, patch: str, title: str, body: str,
                            branch: str, token: str, host: str = "github.com") -> dict:
    """Pushes the patch on a new branch and opens a pull request. Returns {url, number, branch, base, draft}."""
    if not token:
        raise PullError("Set GITHUB_PR_TOKEN in .env to open pull requests")
    clean, owner, name = parse_github_url(url, host)
    ref = check_ref(ref)
    if not patch.strip():
        raise PullError("This fix doesn't change that repository")

    status, meta = await _api("GET", f"/repos/{owner}/{name}", token, host)
    if status in (401, 403, 404):
        raise PullError("GitHub refused access to the repository: check that GITHUB_PR_TOKEN can read and write "
                        f"{owner}/{name} ({_message(meta) or status})")
    if status != 200:
        raise PullError(f"GitHub returned {status}: {_message(meta)}")
    perms = meta.get("permissions")
    if isinstance(perms, dict) and not perms.get("push"):
        raise PullError(f"GITHUB_PR_TOKEN can't push to {owner}/{name}: it needs Contents and Pull requests "
                        "read and write access")
    base = ref or str(meta.get("default_branch") or "")
    status, _ = await _api("GET", f"/repos/{owner}/{name}/branches/{quote(base, safe='/')}", token, host)
    if status != 200:
        raise PullError(f"'{base}' isn't a branch of {owner}/{name}, so a pull request can't target it. "
                        "Pull requests need the repository to be added with a branch, not a tag or commit.")

    status, _ = await _api("GET", f"/repos/{owner}/{name}/branches/{quote(branch, safe='/')}", token, host)
    if status == 200:
        raise PullError(f"The branch {branch} already exists in {owner}/{name}. Open the pull request from it on "
                        "GitHub, or delete it to try again.")

    work = Path(tempfile.mkdtemp(prefix="adjudicator-pr-"))
    try:
        repo = work / "repo"
        repo.mkdir()
        await _git(["init", "-q"], repo, token, host)
        await _git(["remote", "add", "origin", remote_url(clean)], repo, token, host)
        target = base_commit or base
        try:
            await _git(["fetch", "-q", "--depth", "1", "--no-tags", "origin", target], repo, token, host)
        except PullError as e:
            raise PullError(f"Couldn't fetch {target[:12]} from {owner}/{name}: {e}") from None
        await _git(["checkout", "-q", "-b", branch, "FETCH_HEAD"], repo, token, host)
        patch_file = work / "fix.patch"
        patch_file.write_text(patch, encoding="utf-8")
        try:
            await _git(["apply", "--index", "--whitespace=nowarn", str(patch_file)], repo, token, host)
        except PullError as e:
            raise PullError("The fix no longer applies to the code it was written for: " + str(e)) from None
        await _git(["commit", "-q", "--no-verify", "-m", f"{title}\n\nProposed by AppSec Adjudicator."],
                   repo, token, host)
        try:
            await _git(["push", "-q", "origin", f"HEAD:refs/heads/{branch}"], repo, token, host)
        except PullError as e:
            raise PullError(f"Pushing branch {branch} failed: {e}") from None
    finally:
        shutil.rmtree(work, ignore_errors=True)

    request = {"title": title, "head": branch, "base": base, "body": body, "draft": True,
               "maintainer_can_modify": True}
    status, pr = await _api("POST", f"/repos/{owner}/{name}/pulls", token, host, request)
    if status == 422 and "draft" in _message(pr).lower():
        # Draft pull requests aren't available for private repositories on some GitHub plans.
        status, pr = await _api("POST", f"/repos/{owner}/{name}/pulls", token, host, {**request, "draft": False})
    if status != 201:
        raise PullError(f"The branch {branch} was pushed, but GitHub didn't open the pull request "
                        f"({status}: {_message(pr)}). Open it from the branch on GitHub.")
    return {"url": pr.get("html_url", ""), "number": pr.get("number"), "branch": branch, "base": base,
            "draft": bool(pr.get("draft"))}
