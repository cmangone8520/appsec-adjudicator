"""Turning a scanner's output into findings. JSON and SARIF are parsed here; free-text reports go to an LLM
(see judge.extract_findings)."""

from __future__ import annotations

import csv
import io
import json
import zipfile
import re
from collections.abc import Iterable, Sequence
from contextlib import closing
from itertools import islice
from typing import Any
from urllib.parse import unquote, urlsplit

SEVERITIES = ("critical", "high", "medium", "low", "info")
MAX_FINDINGS = 2000


class ImportError_(ValueError):
    """Shown to the user."""


def _first(d: dict, *keys: str) -> Any:
    """The first present value among dotted keys, e.g. 'location.file'."""
    for key in keys:
        cur: Any = d
        for part in key.split("."):
            if isinstance(cur, dict) and part in cur:
                cur = cur[part]
            else:
                cur = None
                break
        if cur not in (None, "", [], {}):
            return cur
    return None


def _severity(value: Any) -> str:
    v = str(value or "").strip().lower()
    aliases = {"error": "high", "warning": "medium", "note": "low", "informational": "info", "information": "info",
               "moderate": "medium", "important": "high", "severe": "critical", "none": "info"}
    v = aliases.get(v, v)
    if v in SEVERITIES:
        return v
    try:
        score = float(v)
    except ValueError:
        return ""
    for floor, level in ((9, "critical"), (7, "high"), (4, "medium")):
        if score >= floor:
            return level
    return "low" if score > 0 else "info"


def _cwe(value: Any) -> str:
    if isinstance(value, list):
        value = value[0] if value else ""
    m = re.search(r"(?i)cwe[-_ :]?(\d{1,5})", str(value or ""))
    if m:
        return f"CWE-{m.group(1)}"
    return f"CWE-{value}" if str(value or "").isdigit() else ""


def _line(value: Any) -> int | None:
    try:
        n = int(str(value).split("-")[0].split(":")[0])
    except (TypeError, ValueError):
        return None
    return n if 0 < n < 10_000_000 else None


def _clean(text: Any, limit: int) -> str:
    s = text if isinstance(text, str) else json.dumps(text) if text is not None else ""
    return s.replace("\x00", "")[:limit]


def normalize(item: dict, default_repo: str = "") -> dict:
    path = _first(item, "file", "path", "filename", "file_path", "filePath", "location.file", "location.path",
                  "location.filename", "affected_file", "source.file")
    line = _first(item, "line", "start_line", "startLine", "line_number", "lineNumber", "location.line",
                  "location.start_line", "location.startLine", "location.start.line")
    if isinstance(path, str) and line is None:
        m = re.match(r"^(.*?):(\d+)(?::\d+)?$", path)  # "src/app.py:42"
        if m:
            path, line = m.group(1), m.group(2)
    title = _first(item, "title", "name", "rule", "rule_id", "ruleId", "check_id", "type", "vulnerability",
                   "category", "summary")
    description = _first(item, "description", "details", "message", "explanation", "impact", "summary", "text")
    if not title and not description:
        raise ImportError_("A finding has neither a title nor a description")
    return {
        "external_id": _clean(_first(item, "id", "finding_id", "uuid", "key"), 200),
        "title": _clean(title or description, 300).strip().splitlines()[0][:300],
        "severity": _severity(_first(item, "severity", "level", "risk", "priority", "cvss", "cvss_score")),
        "cwe": _cwe(_first(item, "cwe", "cwe_id", "cweId", "cwes", "classification.cwe")),
        "repo": _clean(_first(item, "repo", "repository", "repository_name", "project", "location.repo")
                       or default_repo, 200),
        "path": re.sub(r"^(?:\./|/)+", "", _clean(path, 1000).strip()) if path else "",
        "line": _line(line),
        "description": _clean(description, 20_000),
        "raw": item,
    }


def parse_json(text: str, default_repo: str = "") -> list[dict]:
    try:
        data = json.loads(text)
    except ValueError as e:
        raise ImportError_(f"That isn't valid JSON: {e}") from None
    if isinstance(data, dict) and "runs" in data and isinstance(data.get("runs"), list):
        return parse_sarif(data, default_repo)
    if isinstance(data, dict):
        for key in ("findings", "vulnerabilities", "results", "issues", "items", "data"):
            if isinstance(data.get(key), list):
                default_repo = default_repo or str(data.get("repository") or data.get("repo") or "")
                data = data[key]
                break
        else:
            data = [data]
    if not isinstance(data, list):
        raise ImportError_("Expected a list of findings, or an object with a 'findings' list")
    items = [normalize(i, default_repo) for i in data if isinstance(i, dict)]
    return _limit(items)


def parse_sarif(doc: dict | str, default_repo: str = "") -> list[dict]:
    if isinstance(doc, str):
        try:
            doc = json.loads(doc)
        except ValueError as e:
            raise ImportError_(f"That isn't valid SARIF (JSON): {e}") from None
    if not isinstance(doc, dict) or not isinstance(doc.get("runs"), list):
        raise ImportError_("That isn't a SARIF file: it has no 'runs'")
    out = []
    for run in doc["runs"]:
        if not isinstance(run, dict):
            continue
        driver = (run.get("tool") or {}).get("driver") or {}
        rules = {r.get("id"): r for r in driver.get("rules") or [] if isinstance(r, dict)}
        repo = default_repo
        vcs = run.get("versionControlProvenance") or []
        if vcs and isinstance(vcs[0], dict) and vcs[0].get("repositoryUri"):
            repo = repo or vcs[0]["repositoryUri"].rstrip("/").removesuffix(".git").split("/")[-1]
        for res in run.get("results") or []:
            if not isinstance(res, dict):
                continue
            rule = rules.get(res.get("ruleId")) or {}
            loc = ((res.get("locations") or [{}])[0] or {}).get("physicalLocation") or {}
            uri = (loc.get("artifactLocation") or {}).get("uri") or ""
            if uri.startswith("file:"):
                uri = unquote(urlsplit(uri).path)
            props = {**(rule.get("properties") or {}), **(res.get("properties") or {})}
            tags = props.get("tags") or []
            msg = (res.get("message") or {}).get("text") or (res.get("message") or {}).get("markdown") or ""
            title = (rule.get("shortDescription") or {}).get("text") or rule.get("name") or res.get("ruleId") or msg
            out.append({
                "external_id": str(res.get("guid") or res.get("correlationGuid") or "")[:200],
                "title": str(title).strip().splitlines()[0][:300] if title else "Untitled finding",
                "severity": _severity(props.get("security-severity") or props.get("severity") or res.get("level")
                                      or (rule.get("defaultConfiguration") or {}).get("level")),
                "cwe": _cwe(props.get("cwe") or next((t for t in tags if "cwe" in str(t).lower()), "")),
                "repo": repo,
                "path": uri.lstrip("./"),
                "line": _line((loc.get("region") or {}).get("startLine")),
                "description": _clean("\n\n".join(x for x in [
                    msg, (rule.get("fullDescription") or {}).get("text") or "",
                    (rule.get("help") or {}).get("text") or ""] if x), 20_000),
                "raw": res,
            })
    return _limit(out)


def _limit(items: list[dict]) -> list[dict]:
    if not items:
        raise ImportError_("No findings found in that file")
    if len(items) > MAX_FINDINGS:
        raise ImportError_(f"That file has {len(items)} findings; import at most {MAX_FINDINGS} at a time")
    return items


def detect_format(filename: str, text: str) -> str:
    name = (filename or "").lower()
    stripped = text.lstrip()
    if name.endswith((".sarif", ".sarif.json")) or ('"runs"' in stripped[:5000] and '"$schema"' in stripped[:5000]
                                                    and "sarif" in stripped[:5000].lower()):
        return "sarif"
    if name.endswith(".csv") or name.endswith(".tsv"):
        return "csv"
    if name.endswith((".xlsx", ".xlsm")):
        return "xlsx"
    if name.endswith(".json") or (stripped[:1] and stripped[:1] in "[{"):
        return "json"
    return "text"


# ---------- spreadsheets (CSV and Excel) ----------

# Column headings people use for each field, compared after lower-casing and turning spaces and punctuation into _.
COLUMNS = {
    "external_id": ("id", "finding_id", "external_id", "key", "reference", "ref", "ticket", "issue_id"),
    "title": ("title", "name", "finding", "finding_title", "finding_name", "vulnerability", "vulnerability_name",
              "vulnerability_title", "issue", "issue_title", "rule", "rule_id", "check", "type", "summary"),
    "description": ("description", "details", "detail", "message", "explanation", "finding_description",
                    "vulnerability_description", "impact"),
    "severity": ("severity", "risk", "risk_rating", "risk_level", "priority", "level", "rating"),
    "cvss": ("cvss", "cvss_score", "cvss_base_score", "base_score", "cvss_v3", "cvss_3_1"),
    "cwe": ("cwe", "cwe_id", "cwes", "weakness"),
    "repo": ("repo", "repository", "repository_name", "repo_name", "github_repository", "project", "service",
             "component", "application"),
    "path": ("file", "path", "file_path", "filepath", "filename", "file_name", "location", "affected_file",
             "source_file", "affected_location"),
    "line": ("line", "line_number", "lineno", "line_no", "start_line"),
}
MAX_XLSX_EXPANDED = 200 * 1024 * 1024
_HEADING = {alias: field for field, aliases in COLUMNS.items() for alias in aliases}
TEMPLATE_CSV = (
    "ID,Title,Severity,CWE,Repository,File,Line,Description\r\n"
    "M-1,SQL injection in get_user,high,CWE-89,shop-api,app/users.py,8,"
    "\"user_id from the URL is formatted into the SQL string passed to execute()\"\r\n"
)


def _heading(value: Any) -> str:
    return re.sub(r"[^a-z0-9]+", "_", str(value or "").strip().lower()).strip("_")


def _cell(value: Any) -> str:
    if value is None:
        return ""
    if isinstance(value, float) and value.is_integer():
        return str(int(value))
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return str(value).strip()


def parse_table(rows: Iterable[Sequence[Any]], default_repo: str = "",
                source: str = "The sheet") -> tuple[list[dict], list[str]]:
    """Findings from rows of cells, the first rows holding a heading row. Returns (findings, skipped-row notes)."""
    remaining = iter(rows)
    for header_row, row in enumerate(islice(remaining, 20), start=1):
        mapping = {}
        for col, value in enumerate(row):
            field = _HEADING.get(_heading(value))
            if field and field not in mapping.values():
                mapping[col] = field
        if ("title" in mapping.values() or "description" in mapping.values()) and len(mapping) >= 2:
            headings = [_cell(v) for v in row]
            data_start = header_row + 1
            break
    else:
        raise ImportError_(f"{source} has no heading row with a Title or Description column. Use headings such as "
                           "Title, Severity, CWE, Repository, File, Line, Description (download the template).")
    findings, skipped = [], []
    for n, row in enumerate(list(remaining), start=data_start):
        cells = [_cell(v) for v in row]
        if not any(cells):
            continue
        item: dict[str, Any] = {}
        extra = []
        for col, value in enumerate(cells):
            if not value:
                continue
            if col in mapping:
                item[mapping[col]] = value
            elif col < len(headings) and headings[col]:
                extra.append(f"{headings[col]}: {value}")
        if extra:
            item["description"] = "\n".join(filter(None, [item.get("description", ""), *extra]))
        if "external_id" in item:
            item["id"] = item.pop("external_id")
        try:
            findings.append(normalize(item, default_repo))
        except ImportError_:
            skipped.append(f"Row {n}: no title or description")
        if len(findings) > MAX_FINDINGS:
            raise ImportError_(f"More than {MAX_FINDINGS} findings. Split the file.")
    if not findings:
        raise ImportError_(f"{source} has a heading row but no findings under it" +
                           (f" ({'; '.join(skipped[:5])})" if skipped else ""))
    return findings, skipped


def parse_csv(text: str, default_repo: str = "") -> tuple[list[dict], list[str]]:
    text = text.lstrip("\ufeff")
    sample = text[:20_000]
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
    except csv.Error:
        dialect = csv.excel
    csv.field_size_limit(1_000_000)
    try:
        rows = list(csv.reader(io.StringIO(text), dialect))
    except csv.Error as e:
        raise ImportError_(f"That CSV file couldn't be read: {e}") from None
    return parse_table(rows, default_repo, "The CSV file")


def parse_xlsx(data: bytes, default_repo: str = "") -> tuple[list[dict], list[str]]:
    """Reads values only (never formulas or macros) from the first sheet that has a heading row."""
    import openpyxl
    from openpyxl.utils.exceptions import InvalidFileException
    if not data.startswith(b"PK"):
        raise ImportError_("That isn't an .xlsx file. Save it from Excel as .xlsx or .csv (older .xls isn't read).")
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:   # refuse "zip bombs" that expand to huge XML
            if sum(i.file_size for i in z.infolist()) > MAX_XLSX_EXPANDED:
                raise ImportError_("That Excel file expands to more than 200 MB. Save it as .csv instead.")
        wb = openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=True)
    except (InvalidFileException, KeyError, ValueError, OSError, zipfile.BadZipFile) as e:
        raise ImportError_(f"That Excel file couldn't be read: {e}") from None
    try:
        problem = ""
        for ws in wb.worksheets:
            try:
                with closing(ws.iter_rows(values_only=True)) as rows:
                    return parse_table(islice(rows, MAX_FINDINGS + 26), default_repo, f"The sheet '{ws.title}'")
            except ImportError_ as e:
                problem = problem or str(e)
        raise ImportError_(problem or "The workbook has no sheets")
    finally:
        wb.close()
