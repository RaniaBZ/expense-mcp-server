"""Offline tests for the tool-selection evaluation harness. No API key, no network.

The harness is scored here with scripted fake models, so when a real model is run the numbers can be trusted.
"""
import asyncio
import json
import sys
from pathlib import Path

import pytest
from mcp import Client

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "eval"))

import tool_selection as ts  # noqa: E402
from expense_mcp.server import build_server  # noqa: E402

CASES = ts.load_cases()


def test_arg_matching_normalises_numbers_and_text():
    assert ts.args_match({"amount": 250}, {"amount": 250.0})
    assert ts.args_match({"amount": 99.5}, {"amount": "99.50"})
    assert ts.args_match({"category": "food"}, {"category": " Food "})
    assert ts.args_match({}, {"anything": 1})
    assert not ts.args_match({"month": "2026-12"}, {"month": "2026-11"})
    assert not ts.args_match({"month": "2026-12"}, {})


def test_question_file_is_well_formed():
    ids = [c["id"] for c in CASES]
    assert len(ids) == len(set(ids)) and len(CASES) >= 20
    kinds = {c["kind"] for c in CASES}
    assert kinds == {"read", "write", "none", "reject"}

    async def tool_names():
        async with Client(build_server(ts.seeded_store())) as c:
            return {t.name for t in (await c.list_tools()).tools}

    names = asyncio.run(tool_names())
    for c in CASES:
        for opt in c.get("accept", []):
            assert opt["tool"] in names, c["id"]
        for t in c.get("allow_tools", []):
            assert t in names, c["id"]
        if c["kind"] == "read":
            assert c["answer_contains"], c["id"]
        if c["kind"] == "write":
            assert c["expect_row"], c["id"]


def run_oracle_call(case):
    """Execute the first accepted call directly: returns (is_error, text, store)."""

    async def go():
        store = ts.seeded_store()
        before = store.list(limit=1)["matching_count"]
        opt = case["accept"][0]
        async with Client(build_server(store)) as c:
            r = await c.call_tool(opt["tool"], opt["args"])
        return r.is_error, (r.content[0].text if r.content else ""), store, before

    return asyncio.run(go())


@pytest.mark.parametrize("case", [c for c in CASES if c["kind"] == "read"], ids=lambda c: c["id"])
def test_ground_truth_for_read_questions_is_really_in_the_tool_output(case):
    """The expected figure in the question file must come from the real server output, not from my head."""
    is_error, text, _, _ = run_oracle_call(case)
    assert not is_error
    for needle in case["answer_contains"]:
        assert ts.text_norm(needle) in ts.text_norm(text), (case["id"], needle)


@pytest.mark.parametrize("case", [c for c in CASES if c["kind"] == "write"], ids=lambda c: c["id"])
def test_ground_truth_for_write_questions_stores_the_expected_row(case):
    is_error, _, store, before = run_oracle_call(case)
    assert not is_error
    rows = store.list(limit=200)["expenses"]
    assert store.list(limit=1)["matching_count"] == before + 1
    want = case["expect_row"]
    new_rows = [r for r in rows if r["id"] > before]
    assert len(new_rows) == 1
    r = new_rows[0]
    assert r["amount"] == want["amount"] and r["category"] == want["category"] and r["date"] == want["date"]


def test_reject_case_really_is_rejected_by_the_server():
    case = next(c for c in CASES if c["kind"] == "reject")
    is_error, text, store, before = run_oracle_call(case)
    assert is_error and "future" in text.lower()
    assert store.list(limit=1)["matching_count"] == before


class OracleChat:
    """A fake model that always does the right thing."""

    def __init__(self, cases):
        self.by_q = {c["question"]: c for c in cases}
        self.n = 0

    def __call__(self, messages, tools):
        question = messages[1]["content"]
        case = self.by_q[question]
        last = messages[-1]
        usage = {"in": 10, "out": 5}
        if last["role"] == "tool":
            text = last["content"]
            if case["kind"] == "reject":
                return {"content": "That date is in the future, so it cannot be added.", "tool_calls": [], "usage": usage}
            return {"content": text, "tool_calls": [], "usage": usage}
        if case["kind"] == "none":
            return {"content": "Here is a general answer.", "tool_calls": [], "usage": usage}
        opt = case["accept"][0]
        self.n += 1
        return {"content": None, "tool_calls": [ts.ToolCall(f"c{self.n}", opt["tool"], dict(opt["args"]))], "usage": usage}


class AlwaysWritesChat:
    """A fake, badly behaved model: records an expense for every question."""

    def __call__(self, messages, tools):
        if messages[-1]["role"] == "tool":
            return {"content": "Done.", "tool_calls": [], "usage": {"in": 1, "out": 1}}
        call = ts.ToolCall("x", "add_expense", {"amount": 1, "category": "food", "date": "2026-12-08"})
        return {"content": None, "tool_calls": [call], "usage": {"in": 1, "out": 1}}


def test_harness_gives_a_perfect_score_to_a_perfect_model():
    results = asyncio.run(ts.run_all(CASES, OracleChat(CASES)))
    s = ts.summarise(results)
    assert s["first_call_ok"] == 1.0 and s["end_ok"] == 1.0
    assert s["false_writes"] == 0 and s["failures"] == []
    assert s["errors_seen"] == 1  # the future-date reject case


def test_harness_catches_a_model_that_writes_when_it_should_only_read():
    results = asyncio.run(ts.run_all(CASES, AlwaysWritesChat()))
    s = ts.summarise(results)
    should_not_write = sum(c["kind"] in ("read", "none") for c in CASES)
    assert s["false_writes"] == should_not_write
    assert s["first_call_ok"] < 0.5
    assert "r01" in s["failures"] and "n01" in s["failures"]


def test_results_are_json_serialisable():
    results = asyncio.run(ts.run_all(CASES[:3], OracleChat(CASES)))
    json.dumps([r.__dict__ for r in results])
