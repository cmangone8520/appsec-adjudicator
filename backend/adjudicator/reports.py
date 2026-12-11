"""Project reports: JSON (everything) and Markdown (for people). All model and finding text is escaped."""

from __future__ import annotations

import json
import re
from datetime import datetime, UTC

LABELS = {"true_positive": "True positive", "false_positive": "False positive", "needs_review": "Needs human review",
          None: "Not adjudicated"}
FIX_OUTCOMES = {"approved": "Approved by the reviewer", "changes_requested": "Reviewer still requests changes",
               "rejected": "Rejected by the reviewer", "unreviewed": "Not reviewed"}
AGREEMENT = {"agree": "Both judges agree", "partial": "One judge undecided", "disagree": "Judges disagree",
             "one_judge": "Only one judge answered", "none": "No judge answered", None: ""}


def md(text: object) -> str:
    """Escapes Markdown and HTML so model or scanner text can't add links, images or markup."""
    s = str(text if text is not None else "")
    s = re.sub(r"([\\`*_{}\[\]()#+!|<>~])", r"\\\1", s)
    return s.replace("\n", " ").strip()


def filename(project: dict, fmt: str) -> str:
    name = re.sub(r"[^A-Za-z0-9_-]+", "-", project["name"]).strip("-")[:60] or "project"
    return f"adjudication-{name}-{datetime.now(UTC):%Y%m%d}.{fmt}"


def to_json(project: dict, rows: list[dict]) -> str:
    return json.dumps({"generated_at": datetime.now(UTC).isoformat(timespec="seconds"),
                       "project": {k: project.get(k) for k in ("id", "name", "fp_definition", "remediation_guidance")},
                       "champion": project.get("champion"), "challenger": project.get("challenger"),
                       "remediator": project.get("remediator"),
                       "repos": [{k: r[k] for k in ("name", "url", "ref", "role", "commit_sha")}
                                 for r in project.get("repos", [])],
                       "findings": rows}, indent=2, default=str)


def to_markdown(project: dict, rows: list[dict]) -> str:
    ch, cl = project.get("champion") or {}, project.get("challenger") or {}
    counts: dict = {}
    for r in rows:
        counts[r["summary"].get("label")] = counts.get(r["summary"].get("label"), 0) + 1
    out = [f"# Adjudication report: {md(project['name'])}", "",
           f"Generated {datetime.now(UTC):%Y-%m-%d %H:%M} UTC. "
           f"Champion: {md(ch.get('label', 'none'))} ({md(ch.get('model', ''))}). "
           f"Challenger: {md(cl.get('label', 'none'))} ({md(cl.get('model', ''))}).", "",
           "| Result | Findings |", "|---|---|"]
    out += [f"| {LABELS.get(k, k)} | {v} |" for k, v in sorted(counts.items(), key=lambda kv: str(kv[0]))]
    out += ["", "## False-positive definition", "", md(project.get("fp_definition") or "None given; defaults used."),
            "", "## Repositories", ""]
    out += [f"- {md(r['name'])} ({md(r['url'])}{' @ ' + md(r['ref']) if r['ref'] else ''}, commit "
            f"{md(r['commit_sha'][:12] or 'unknown')}): {md(r['role'] or 'no role given')}"
            for r in project.get("repos", [])]
    out += ["", "## Findings", ""]
    for i, r in enumerate(rows, 1):
        f, s, a, rev = r["finding"], r["summary"], r["adjudication"], r["review"]
        out += [f"### {i}. {md(f['title'])}", "",
                f"- Reported: {md(f.get('severity') or 'no severity')}, {md(f.get('cwe') or 'no CWE')}, "
                f"{md(f.get('repo') or '?')}:{md(f.get('path') or '?')}:{f.get('line') or '?'}",
                f"- Result: **{LABELS.get(s.get('label'), s.get('label'))}**"
                + (f", {s['confidence']}% confidence" if s.get("confidence") is not None else "")
                + (f". {AGREEMENT.get(s.get('agreement'), '')}" if s.get("agreement") else "")]
        if rev:
            out.append(f"- Human review: **{LABELS[rev['label']]}**" + (f". {md(rev['note'])}" if rev["note"] else ""))
        if a and a.get("data"):
            for role in ("champion", "challenger"):
                j = a["data"].get(role) or {}
                v = j.get("verdict")
                if v:
                    label = LABELS.get(v["verdict"], "Uncertain")
                    out.append(f"- {role.title()} ({md(j.get('model_label'))}): {label}, "
                               f"{v['tp_probability']}% likely true positive. {md(v['summary'])}")
                    for m in v.get("mitigating_factors", [])[:5]:
                        out.append(f"  - Mitigation ({md(m['effect'])}): {md(m['description'])} [{md(m['location'])}]")
                elif j.get("error"):
                    out.append(f"- {role.title()}: failed: {md(j['error'])}")
        elif a and a.get("error"):
            out.append(f"- Adjudication failed: {md(a['error'])}")
        fix = r.get("remediation")
        if fix and fix.get("status") == "done":
            d = fix.get("data") or {}
            files = ", ".join(f"{md(x['repo'])}:{md(x['path'])}" for x in d.get("files", []))
            out.append(f"- Proposed fix ({md((d.get('remediator') or {}).get('model_label'))}): "
                       f"{md((d.get('fix') or {}).get('summary'))} Files: {files}.")
            reviewer = md((d.get("reviewer") or {}).get("model_label"))
            review = md((d.get("review") or {}).get("summary"))
            out.append(f"  - Review: **{FIX_OUTCOMES.get(fix.get('outcome'), md(fix.get('outcome')))}**"
                       + (f" by {reviewer}. {review}" if d.get("review") else "")
                       + (f" Decision: {md(fix['decision'])}." if fix.get("decision") else ""))
        elif fix and fix.get("status") == "failed":
            out.append(f"- Fix failed: {md(fix.get('error'))}")
        out.append("")
    out.append("Verdicts and fixes are written by AI models. Check the cited code, and review and test every fix, "
               "before acting on them.")
    return "\n".join(out) + "\n"
