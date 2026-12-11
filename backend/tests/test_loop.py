"""The provider-neutral tool loop, driven by a scripted conversation."""

import asyncio

import pytest

from adjudicator.judge import SUBMIT_VERDICT
from adjudicator.llm.base import Conversation, Declined, LLMError, Reply, ToolCall, redact, run_loop, validate

GOOD = {"verdict": "false_positive", "tp_probability": 10, "summary": "s",
        "validity": {"assessment": "not_present", "explanation": "e"},
        "exploitability": {"rating": "none", "attack_path": "", "preconditions": []},
        "mitigating_factors": [], "evidence": [], "fp_definition": {"applies": False, "clauses": [], "explanation": ""},
        "severity": "low", "recommended_action": "close", "open_questions": []}


class Scripted(Conversation):
    def __init__(self, replies):
        self.replies = list(replies)
        self.results = []
        self.users = []

    async def send(self):
        return self.replies.pop(0)

    def add_tool_results(self, results):
        self.results.append(results)

    def add_user(self, text):
        self.users.append(text)


def call(name, args=None, i="1"):
    return Reply("tool", [ToolCall(i, name, args or {})])


def run(conv, execute=lambda n, a: f"ran {n}", budget=5):
    return asyncio.run(run_loop(conv, execute, SUBMIT_VERDICT, max_tool_calls=budget))


def test_tools_then_verdict():
    conv = Scripted([call("read_file", {"repo": "r", "path": "p"}), call("submit_verdict", GOOD)])
    r = run(conv)
    assert r.answer == GOOD and r.tool_calls == 1
    assert conv.results[0][0][1] == "ran read_file"
    assert r.transcript[0]["name"] == "read_file"


def test_tool_errors_go_back_to_the_model():
    def boom(n, a):
        raise ValueError("no such file")
    conv = Scripted([call("read_file"), call("submit_verdict", GOOD)])
    run(conv, boom)
    _call, out, is_error = conv.results[0][0]
    assert is_error and "no such file" in out


def test_budget_is_enforced():
    conv = Scripted([call("search_code"), call("search_code"), call("submit_verdict", GOOD)])
    r = run(conv, budget=1)
    assert r.tool_calls == 1
    assert "budget used up" in conv.results[1][0][1]


def test_nudges_then_gives_up():
    conv = Scripted([Reply("end", text="I think it's fine."), call("submit_verdict", GOOD)])
    assert run(conv).answer == GOOD and "submit_verdict" in conv.users[0]
    with pytest.raises(LLMError, match="without calling"):
        run(Scripted([Reply("end")] * 3))


def test_invalid_verdicts_are_sent_back():
    bad = {**GOOD, "verdict": "maybe"}
    conv = Scripted([call("submit_verdict", bad), call("submit_verdict", GOOD)])
    assert run(conv).answer == GOOD
    assert "must be one of" in conv.results[0][0][1]


def test_refusal_raises_declined():
    with pytest.raises(Declined):
        run(Scripted([Reply("refusal", note="cyber")]))


def test_validate_and_redact():
    assert validate(GOOD, SUBMIT_VERDICT.parameters) == ""
    assert "missing" in validate({k: v for k, v in GOOD.items() if k != "summary"}, SUBMIT_VERDICT.parameters)
    assert "integer" in validate({**GOOD, "tp_probability": "high"}, SUBMIT_VERDICT.parameters)
    assert redact("key sk-ant-abc123def456 and ghp_" + "a" * 30) == "key [redacted] and [redacted]"
