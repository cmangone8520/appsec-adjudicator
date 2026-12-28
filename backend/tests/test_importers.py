import io
import json

import openpyxl
import pytest

from adjudicator import importers
from adjudicator.importers import ImportError_, detect_format, parse_csv, parse_json, parse_sarif, parse_xlsx

SARIF = {
    "$schema": "https://json.schemastore.org/sarif-2.1.0.json", "version": "2.1.0",
    "runs": [{
        "tool": {"driver": {"name": "Mythos", "rules": [{
            "id": "sql-injection", "shortDescription": {"text": "SQL injection"},
            "fullDescription": {"text": "User input in a SQL string."},
            "properties": {"security-severity": "9.1", "tags": ["security", "external/cwe/cwe-89"]}}]}},
        "versionControlProvenance": [{"repositoryUri": "https://github.com/example/shop-api"}],
        "results": [{"ruleId": "sql-injection", "level": "error", "message": {"text": "user_id reaches execute()"},
                     "locations": [{"physicalLocation": {"artifactLocation": {"uri": "app/users.py"},
                                                         "region": {"startLine": 8}}}]}],
    }],
}


def test_sarif():
    [f] = parse_sarif(json.dumps(SARIF))
    assert f["title"] == "SQL injection" and f["severity"] == "critical" and f["cwe"] == "CWE-89"
    assert (f["repo"], f["path"], f["line"]) == ("shop-api", "app/users.py", 8)
    assert "user_id reaches execute()" in f["description"]
    assert detect_format("scan.sarif", json.dumps(SARIF)) == "sarif"
    assert parse_json(json.dumps(SARIF))[0]["cwe"] == "CWE-89", "SARIF given as .json is recognised"


def test_json_shapes():
    doc = {"repository": "shop-api", "findings": [
        {"id": "M-1", "title": "SQLi", "severity": "HIGH", "cwe": "CWE-89", "file": "app/users.py", "line": 8,
         "description": "f-string SQL"},
        {"name": "Command injection", "location": {"path": "app/reports.py", "start_line": "7"}, "risk": "critical",
         "details": "shell=True", "cwe_id": 78},
        {"rule": "xss", "path": "app/admin.py:9", "message": "banner"},
    ]}
    a, b, c = parse_json(json.dumps(doc))
    assert (a["external_id"], a["severity"], a["repo"], a["line"]) == ("M-1", "high", "shop-api", 8)
    assert (b["title"], b["path"], b["line"], b["cwe"], b["severity"]) == \
        ("Command injection", "app/reports.py", 7, "CWE-78", "critical")
    assert (c["path"], c["line"]) == ("app/admin.py", 9)
    assert parse_json(json.dumps([{"title": "x"}]))[0]["title"] == "x"


def test_bad_input():
    for text in ("not json", "[]", json.dumps([{"line": 3}]), json.dumps({"runs": "x"})):
        with pytest.raises(ImportError_):
            parse_json(text)
    assert detect_format("report.md", "# Findings\n- SQLi") == "text"


# ---------- CSV and Excel ----------


def test_csv_with_common_headings():
    text = ("﻿Finding ID,Vulnerability Name,Risk Rating,CWE ID,Repository,File Path,Line Number,Description,"
            "Recommendation\r\n"
            "M-1,SQL injection,High,89,shop-api,./app/users.py,8,\"user_id, from the URL, reaches execute()\","
            "Use parameters\r\n"
            ",,,,,,,,\r\n"
            "M-2,,,,,,,,\r\n"
            "M-3,Workflow injection,critical,CWE-78,ci,.github/workflows/build.yml,12,title in run step,\r\n")
    items, skipped = parse_csv(text)
    a, b = items
    assert (a["external_id"], a["title"], a["severity"], a["cwe"], a["repo"], a["path"], a["line"]) == \
        ("M-1", "SQL injection", "high", "CWE-89", "shop-api", "app/users.py", 8)
    assert a["description"] == "user_id, from the URL, reaches execute()\nRecommendation: Use parameters"
    assert b["path"] == ".github/workflows/build.yml", "leading dots in folder names are kept"
    assert skipped == ["Row 4: no title or description"]


def test_csv_semicolons_location_column_and_heading_below_a_banner():
    text = ("Mythos export;;\n\nTitle;Location;Severity\nXSS in banner;app/admin.py:9;medium\n")
    [f], _ = parse_csv(text, default_repo="shop-api")
    assert (f["title"], f["path"], f["line"], f["repo"]) == ("XSS in banner", "app/admin.py", 9, "shop-api")


def test_csv_without_usable_headings():
    with pytest.raises(ImportError_, match="no heading row"):
        parse_csv("a,b,c\n1,2,3\n")
    with pytest.raises(ImportError_, match="no findings"):
        parse_csv("Title,Severity\n")
    assert detect_format("findings.csv", "") == "csv" and detect_format("Findings.XLSX", "") == "xlsx"


def xlsx(rows, title="Findings", first_sheet_rows=None) -> bytes:
    wb = openpyxl.Workbook()
    ws = wb.active
    if first_sheet_rows is not None:
        ws.title = "Notes"
        for r in first_sheet_rows:
            ws.append(r)
        ws = wb.create_sheet(title)
    else:
        ws.title = title
    for r in rows:
        ws.append(r)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()


def test_xlsx_reads_values_from_the_first_sheet_with_headings():
    data = xlsx([["Title", "Severity", "CVSS", "File", "Line", "Description"],
                 ["Command injection", "", 9.8, "app/reports.py", 7.0, "shell=True"],
                 ["Formula", "low", None, "app/x.py", 1, "=1+1"]],
                first_sheet_rows=[["Exported by Mythos"], ["Read me first"]])
    items, skipped = parse_xlsx(data, "shop-api")
    a, b = items
    assert (a["title"], a["severity"], a["line"], a["repo"]) == ("Command injection", "critical", 7, "shop-api"), \
        "an empty severity falls back to the CVSS column"
    assert b["description"] == "", "a formula is never evaluated; only a value Excel saved is read"
    assert skipped == []


def test_xlsx_skips_cover_sheet_with_headings_after_row_twenty():
    data = xlsx([["Report banner"]] * 19 + [["Title", "Severity"], ["Expected", "low"]],
                first_sheet_rows=[["Cover note"]] * 20 + [["Title", "Severity"], ["Not a finding", "high"]])
    [finding], skipped = parse_xlsx(data)
    assert finding["title"] == "Expected"
    assert skipped == []


def test_parse_table_does_not_read_past_header_window_without_headings():
    def cover_rows():
        yield from [["Cover note"]] * 20
        pytest.fail("The rest of the cover sheet should not be read")

    with pytest.raises(ImportError_, match="no heading row"):
        importers.parse_table(cover_rows())


def test_xlsx_falls_back_when_a_sheet_has_headings_but_no_findings():
    data = xlsx([["Title", "Severity"], ["Expected", "low"]],
                first_sheet_rows=[["Title", "Severity"], ["", "high"]])
    [finding], skipped = parse_xlsx(data)
    assert finding["title"] == "Expected"
    assert skipped == []


def test_xlsx_reports_the_first_sheet_error_if_no_sheet_has_findings():
    data = xlsx([["Cover note"]], first_sheet_rows=[["Title", "Severity"], ["", "high"]])
    with pytest.raises(ImportError_) as exc:
        parse_xlsx(data)
    assert str(exc.value) == ("The sheet 'Notes' has a heading row but no findings under it "
                              "(Row 2: no title or description)")


def test_xlsx_includes_row_2026_but_not_row_2027():
    data = xlsx([["Title", "Severity"], ["First", "low"]] + [[""]] * 2023
                + [["At row cap", "low"], ["Past row cap", "high"]])
    findings, skipped = parse_xlsx(data)
    assert [f["title"] for f in findings] == ["First", "At row cap"]
    assert skipped == []


def test_bad_excel_files(monkeypatch):
    with pytest.raises(ImportError_, match=r"isn't an \.xlsx"):
        parse_xlsx(b"\xd0\xcf\x11\xe0 old xls")
    with pytest.raises(ImportError_, match="couldn't be read"):
        parse_xlsx(b"PK\x03\x04 not really a zip")
    monkeypatch.setattr(importers, "MAX_XLSX_EXPANDED", 1000)
    with pytest.raises(ImportError_, match="expands to more than"):
        parse_xlsx(xlsx([["Title"], ["x"]]))
