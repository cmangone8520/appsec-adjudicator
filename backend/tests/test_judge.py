"""Champion and challenger end to end with mock models on the fixture repositories."""

import asyncio

from adjudicator.judge import adjudicate, build_context, consensus, normalise, scoreboard, user_prompt

FP_DEFINITION = "Anything in test code (under tests/) is a false positive. Hard-coded test credentials are fine."


def models(champion="careful", challenger="careful", fail=None):
    a = {"id": "aaaaaaaaaaaa", "label": "Mock A", "provider": "mock", "model": "mock-a",
         "options": {"persona": champion, **({"fail": fail} if fail else {})}}
    b = {"id": "bbbbbbbbbbbb", "label": "Mock B", "provider": "mock", "model": "mock-b",
         "options": {"persona": challenger}}
    return a, b


class S:
    enable_mock = True


def run(workspace, finding, champion="careful", challenger="careful", fail=None):
    a, b = models(champion, challenger, fail)
    lines = []

    async def progress(s):
        lines.append(s)
    data = asyncio.run(adjudicate(finding, {"fp_definition": FP_DEFINITION}, a, b, workspace, S(), progress))
    data["progress"] = lines
    return data


def finding(path, line, title="Finding", repo="shop-api"):
    return {"title": title, "severity": "high", "cwe": "", "repo": repo, "path": path, "line": line,
            "description": "Reported by the scanner."}


def test_context_pack(workspace):
    ctx = build_context(workspace, finding("app/users.py", 8))
    assert ctx.location == ("shop-api", "app/users.py", 8) and ctx.symbol == "get_user"
    assert ">    8  " in ctx.text and "References to get_user" in ctx.text and "gateway" in ctx.text
    prompt = user_prompt(finding("app/users.py", 8), FP_DEFINITION, ctx)
    assert "<false_positive_definition>" in prompt and FP_DEFINITION in prompt
    missing = build_context(workspace, finding("nowhere/x.py", 3))
    assert missing.location is None and "wasn't found" in missing.text


def test_true_positive_both_agree(workspace):
    d = run(workspace, finding("app/users.py", 8, "SQL injection in get_user"))
    assert d["consensus"]["label"] == "true_positive" and d["consensus"]["agreement"] == "agree"
    assert d["consensus"]["confidence"] == 85 and not d["rebuttal_round"]
    names = [t["name"] for t in d["champion"]["transcript"] if t["type"] == "tool"]
    assert names == ["list_repositories", "read_file", "search_code"], "the judge investigated with tools"


def test_mitigation_makes_false_positive(workspace):
    d = run(workspace, finding("app/search.py", 9, "SQL injection in search"))
    assert d["consensus"]["label"] == "false_positive" and d["consensus"]["confidence"] == 85


def test_users_false_positive_definition_applies(workspace):
    d = run(workspace, finding("tests/test_users.py", 1, "Hard-coded password"))
    assert d["consensus"]["label"] == "false_positive"
    assert d["champion"]["verdict"]["fp_definition"]["applies"] is True


def test_disagreement_triggers_rebuttal_then_needs_review(workspace):
    d = run(workspace, finding("app/admin.py", 9, "Stored XSS in banner"), champion="careful", challenger="skeptical")
    assert d["rebuttal_round"]
    assert d["champion"]["rebuttal"]["initial"]["verdict"] == "true_positive"
    assert d["challenger"]["rebuttal"]["initial"]["verdict"] == "false_positive"
    assert d["consensus"] == {"label": "needs_review", "confidence": None, "tp_probability": 50,
                              "agreement": "disagree"}
    assert any("rebuttal" in line for line in d["progress"])


def test_one_judge_failing(workspace):
    d = run(workspace, finding("app/users.py", 8), fail="Anthropic rejected the credentials")
    assert d["champion"]["error"] == "Anthropic rejected the credentials"
    assert d["consensus"]["agreement"] == "one_judge" and d["consensus"]["label"] == "true_positive"
    assert d["consensus"]["confidence"] < 85, "one judge counts for less"


def test_consensus_rules():
    tp = normalise({"verdict": "true_positive", "tp_probability": 30})
    assert tp["tp_probability"] == 50, "probability is kept consistent with the verdict"
    fp = normalise({"verdict": "false_positive", "tp_probability": 5})
    unsure = normalise({"verdict": "uncertain", "tp_probability": 55})
    assert consensus(fp, fp)["confidence"] == 95
    assert consensus(fp, unsure)["agreement"] == "partial" and consensus(fp, unsure)["label"] == "false_positive"
    assert consensus(unsure, unsure)["label"] == "needs_review"
    assert consensus(None, None)["label"] is None


def test_scoreboard():
    def data(ch, cl, label):
        return {"champion": {"model_id": "a", "model_label": "A", "verdict": {"verdict": ch}},
                "challenger": {"model_id": "b", "model_label": "B", "verdict": {"verdict": cl}},
                "consensus": {"label": label}}
    board = scoreboard([
        {"human": "true_positive", "data": data("true_positive", "false_positive", "needs_review")},
        {"human": "false_positive", "data": data("false_positive", "false_positive", "false_positive")},
        {"human": "false_positive", "data": data("true_positive", "uncertain", "true_positive")},
    ])
    a = next(m for m in board["models"] if m["model_id"] == "a")
    b = next(m for m in board["models"] if m["model_id"] == "b")
    assert (a["correct"], a["false_alarms"], a["accuracy"]) == (2, 1, 67)
    assert (b["correct"], b["dismissed_true_positives"], b["uncertain"], b["accuracy"]) == (1, 1, 1, 50)
    assert board["consensus"]["needs_review"] == 1 and board["consensus"]["correct"] == 1
