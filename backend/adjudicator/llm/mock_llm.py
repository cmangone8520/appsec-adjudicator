"""A deterministic stand-in model for tests and demos. It investigates like a real judge would (lists the
repositories, reads the reported code, searches for the reported function), then rules with simple heuristics:

- "careful": a finding is a false positive if the code it read shows a mitigation (escaping, parameterised
  queries, allowlists, validation) or the user's definition excludes test code and the file is a test.
- "skeptical": like careful, but also calls anything behind an admin check a false positive.

When asked to reconsider (the rebuttal round), it keeps its verdict and lowers its confidence. With
options.fail set it raises, for error-path tests.
"""

from __future__ import annotations

import re

from .base import Conversation, LLMError, Provider, Reply, ToolCall, ToolSpec, Usage

MITIGATIONS = ("sanitize", "escape", "parameterized", "parameterised", "allowlist", "whitelist", "validate",
               "%s\", (", "?\", (", "bleach.clean", "shlex.quote")


class MockProvider(Provider):
    def __init__(self, profile: dict, settings=None):
        super().__init__(profile)
        self.family = "mock:" + self.options.get("persona", "careful")

    def conversation(self, system: str, user: str, tools: list[ToolSpec]) -> Conversation:
        if self.options.get("fail"):
            raise LLMError(str(self.options["fail"]))
        conv = MockConversation(self.options.get("persona", "careful"), system, user, tools)
        conv.options = self.options
        return conv


class MockConversation(Conversation):
    def __init__(self, persona: str, system: str, user: str, tools: list[ToolSpec]):
        self.persona = persona
        self.user = user
        self.tool_names = {t.name for t in tools}
        self.finish = next((t.name for t in tools if t.name.startswith("submit")), "submit_verdict")
        self.step = 0
        self.seen: list[str] = []
        self.rebuttal = False
        loc = re.search(r"^Location: ([^:\n]+):([^:\n]+):(\d+)", user, re.M)
        self.location = (loc.group(1), loc.group(2), int(loc.group(3))) if loc else None
        sym = re.search(r"^Enclosing function: (\w+)", user, re.M)
        self.symbol = sym.group(1) if sym else ""
        fp = re.search(r"<false_positive_definition>(.*?)</false_positive_definition>", user, re.S)
        self.fp_definition = fp.group(1).lower() if fp else ""
        self.previous: dict | None = None
        self.options: dict = {}
        self.revise = False
        self.rereview = False
        self.fixes = 0
        self.reviews = 0
        self.last_error = ""

    def _call(self, name: str, args: dict) -> Reply:
        self.step += 1
        return Reply("tool", [ToolCall(f"mock_{self.step}", name, args)], usage=Usage(1000, 100, 0))

    async def send(self) -> Reply:
        if self.finish == "submit_findings":
            return self._call("submit_findings", {"findings": [
                {"title": m.group(1).strip(), "severity": "high", "cwe": "", "repo": "", "path": m.group(2),
                 "line": int(m.group(3)), "description": m.group(0)}
                for m in re.finditer(r"^- (.+?) in ([\w./-]+):(\d+)", self.user, re.M)]})
        if self.finish == "submit_fix":
            return self._fix()
        if self.finish == "submit_review":
            return self._review()
        if self.rebuttal and self.previous:
            v = dict(self.previous)
            v["tp_probability"] = 60 if v["verdict"] == "true_positive" else 40
            v["summary"] = "Reconsidered the other judge's view; kept my verdict with lower confidence."
            self.rebuttal = False
            return self._call(self.finish, v)
        if self.step == 0:
            return self._call("list_repositories", {})
        if self.step == 1 and self.location:
            repo, path, line = self.location
            return self._call("read_file", {"repo": repo, "path": path, "start_line": max(1, line - 30),
                                            "end_line": line + 30})
        if self.step == 2 and self.symbol:
            return self._call("search_code", {"query": self.symbol, "repo": "", "path_glob": "", "regex": False})
        self.previous = self._verdict()
        return self._call(self.finish, self.previous)

    def _verdict(self) -> dict:
        code = "\n".join(self.seen).lower()
        path = self.location[1] if self.location else ""
        reasons = []
        if any(m in code for m in MITIGATIONS):
            reasons.append("The code applies a mitigation before the sink.")
        if "test" in self.fp_definition and re.search(r"(^|/)(tests?|spec)/|_test\.|\.test\.", path):
            reasons.append("The file is test code, which the false-positive definition excludes.")
        if self.persona == "skeptical" and ("is_admin" in code or "require_admin" in code):
            reasons.append("Only administrators can reach this code.")
        fp = bool(reasons)
        loc = {"repo": self.location[0] if self.location else "", "path": path,
               "line_start": self.location[2] if self.location else 0,
               "line_end": self.location[2] if self.location else 0}
        return {
            "verdict": "false_positive" if fp else "true_positive",
            "tp_probability": 15 if fp else 85,
            "summary": " ".join(reasons) if fp else "User input reaches the sink without a mitigation.",
            "validity": {"assessment": "not_present" if fp else "confirmed",
                         "explanation": "Mock judge: based on the code it read."},
            "exploitability": {"rating": "none" if fp else "high",
                               "attack_path": "" if fp else "Request parameter to sink.", "preconditions": []},
            "mitigating_factors": [{"description": r, "location": f"{loc['repo']}:{loc['path']}",
                                    "effect": "eliminates"} for r in reasons],
            "evidence": [{**loc, "observation": "Reported location, read by the mock judge."}],
            "fp_definition": {"applies": fp and "test" in " ".join(reasons).lower(),
                              "clauses": ["test code"] if fp and "test" in " ".join(reasons).lower() else [],
                              "explanation": ""},
            "severity": "informational" if fp else "high",
            "recommended_action": "Close as a false positive." if fp else "Fix the vulnerable code.",
            "open_questions": [],
        }

    # ---- remediation ----
    def _reported_line(self) -> str | None:
        if not self.location:
            return None
        for out in self.seen:
            for m in re.finditer(r"^\s*(\d+)  (.*)$", out, re.M):
                if int(m.group(1)) == self.location[2]:
                    return m.group(2)
        return None

    def _fix(self) -> Reply:
        if self.step == 0 and self.location:
            repo, path, line = self.location
            return self._call("read_file", {"repo": repo, "path": path, "start_line": max(1, line - 10),
                                            "end_line": line + 10})
        line = self._reported_line()
        if not line or not self.location:
            return self._call("submit_fix", {**self._fix_doc(), "edits": []})
        repo, path, _ = self.location
        comment = "#" if path.endswith((".py", ".rb", ".sh", ".yaml", ".yml")) else "//"
        edits = [{"repo": repo, "path": path, "old_text": line,
                  "new_text": f"{line}  {comment} mock fix", "explanation": "Marks the line as fixed."}]
        if self.options.get("bad_first_edit") and self.fixes == 0 and not self.last_error:
            edits = [{**edits[0], "old_text": "text that is not in the file"}]
        if self.revise:
            edits.append({"repo": repo, "path": "tests/test_mock_fix.py", "old_text": "",
                          "new_text": "def test_fix():\n    assert True\n", "explanation": "Adds a regression test."})
        self.fixes += 1
        self.revise = False
        return self._call("submit_fix", {**self._fix_doc(), "edits": edits})

    @staticmethod
    def _fix_doc() -> dict:
        return {"summary": "Mock fix for the reported line.", "root_cause": "Untrusted input reaches the sink.",
                "approach": "Mock approach.", "tests": ["Add a regression test."], "risks": [], "confidence": 80}

    def _review(self) -> Reply:
        self.reviews += 1
        strict = self.persona == "skeptical" and self.reviews == 1 and not self.rereview
        return self._call("submit_review", {
            "verdict": "request_changes" if strict else "approve",
            "fixes_vulnerability": "partially" if strict else "yes",
            "summary": "Needs a regression test." if strict else "The fix closes the reported path.",
            "issues": ([{"severity": "major", "description": "Add a regression test.", "location": ""}]
                       if strict else []),
            "regression_risk": "low", "confidence": 75})

    def add_tool_results(self, results: list[tuple[ToolCall, str, bool]]) -> None:
        self.seen += [out for _c, out, _e in results]
        self.last_error = next((out for c, out, e in results if e and c.name == "submit_fix"), self.last_error)

    def add_user(self, text: str) -> None:
        if "<review>" in text:
            self.revise = True
        if "<revised_fix>" in text:
            self.rereview = True
        if "<other_judge>" in text:
            self.rebuttal = True
