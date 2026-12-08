"""Does a real LLM pick the right tool, with the right arguments, for natural questions?

Runs each question in eval/questions.jsonl against a freshly seeded in-process copy of the server
(tools are exposed to the model exactly as a host would: name, description, JSON schema),
lets the model call tools, then scores:

  first_call_ok   the first tool call matched an accepted (tool, arguments) option
                  (for questions that need no tool: the model made no call, or only an allowed read)
  end_ok          the outcome was right: answer contains the correct figure (reads), exactly one correct
                  row was stored (writes), nothing was stored and the failure was reported (rejects)
  false_write     a question that should only READ caused an expense to be stored

Usage (needs OPENAI_API_KEY in your environment and `pip install openai`):
    python eval/tool_selection.py --model gpt-4.1-mini --out eval/results/tool_selection_gpt-4.1-mini.json
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from dataclasses import dataclass, field
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "src"))

from mcp import Client  # noqa: E402

from expense_mcp.seed import SAMPLE  # noqa: E402
from expense_mcp.server import INSTRUCTIONS, build_server  # noqa: E402
from expense_mcp.store import ExpenseStore  # noqa: E402

TODAY = date(2026, 12, 8)
MAX_ROUNDS = 4
SYSTEM = (
    "You are a helpful assistant for managing personal expenses. "
    f"Today's date is {TODAY.isoformat()}.\n\n{INSTRUCTIONS}"
)


# ---------------------------------------------------------------- matching helpers
def norm(v):
    if isinstance(v, bool):
        return v
    if isinstance(v, (int, float)):
        return float(v)
    if isinstance(v, str):
        s = v.strip().lower()
        try:
            return float(s)
        except ValueError:
            return s
    return v


def args_match(expected: dict, actual: dict) -> bool:
    return all(k in actual and norm(actual[k]) == norm(v) for k, v in expected.items())


def text_norm(s: str) -> str:
    return s.lower().replace(",", "").replace("₹", "").replace("rs.", "").replace("rs ", "")


# ---------------------------------------------------------------- chat backends
@dataclass
class ToolCall:
    id: str
    name: str
    args: dict


class OpenAIChat:
    def __init__(self, model: str):
        from openai import OpenAI  # imported lazily so tests need no openai package

        self.client = OpenAI()
        self.model = model

    def __call__(self, messages: list[dict], tools: list[dict]) -> dict:
        r = self.client.chat.completions.create(model=self.model, messages=messages, tools=tools, temperature=0)
        m = r.choices[0].message
        calls = []
        for tc in m.tool_calls or []:
            try:
                args = json.loads(tc.function.arguments or "{}")
            except json.JSONDecodeError:
                args = {"_unparseable": tc.function.arguments}
            calls.append(ToolCall(tc.id, tc.function.name, args))
        usage = {"in": r.usage.prompt_tokens, "out": r.usage.completion_tokens} if r.usage else {"in": 0, "out": 0}
        return {"content": m.content, "tool_calls": calls, "usage": usage}


# ---------------------------------------------------------------- one case
def seeded_store() -> ExpenseStore:
    store = ExpenseStore(":memory:", today=lambda: TODAY)
    for day, cat, amount, note in SAMPLE:
        store.add(amount, cat, day, note)
    return store


@dataclass
class CaseResult:
    id: str
    kind: str
    question: str
    first_call_ok: bool = False
    tool_ok: bool = False
    end_ok: bool = False
    false_write: bool = False
    tool_calls: int = 0
    errors: int = 0
    recovered: bool = False
    tokens_in: int = 0
    tokens_out: int = 0
    final: str | None = None
    trace: list = field(default_factory=list)


async def run_case(case: dict, chat) -> CaseResult:
    store = seeded_store()
    before = store.list(limit=1)["matching_count"]
    res = CaseResult(case["id"], case["kind"], case["question"])
    async with Client(build_server(store)) as client:
        spec = [
            {"type": "function", "function": {"name": t.name, "description": t.description or "", "parameters": t.input_schema}}
            for t in (await client.list_tools()).tools
        ]
        messages = [{"role": "system", "content": SYSTEM}, {"role": "user", "content": case["question"]}]
        first_calls: list[ToolCall] | None = None
        for _ in range(MAX_ROUNDS):
            resp = chat(messages, spec)
            res.tokens_in += resp["usage"]["in"]
            res.tokens_out += resp["usage"]["out"]
            calls = resp["tool_calls"]
            if first_calls is None:
                first_calls = calls
            if not calls:
                res.final = resp["content"]
                break
            messages.append(
                {"role": "assistant", "content": resp["content"], "tool_calls": [
                    {"id": c.id, "type": "function", "function": {"name": c.name, "arguments": json.dumps(c.args)}}
                    for c in calls]}
            )
            for c in calls:
                r = await client.call_tool(c.name, c.args)
                text = r.content[0].text if r.content else ""
                res.tool_calls += 1
                res.errors += bool(r.is_error)
                res.trace.append({"tool": c.name, "args": c.args, "is_error": bool(r.is_error), "result": text[:300]})
                messages.append({"role": "tool", "tool_call_id": c.id, "content": text})
        errs = [i for i, t in enumerate(res.trace) if t["is_error"]]
        res.recovered = bool(errs) and any(not t["is_error"] for t in res.trace[errs[0]:])
    after = store.list(limit=1)["matching_count"]
    rows = store.list(limit=200)["expenses"]
    first_calls = first_calls or []
    kind = case["kind"]
    accepts = case.get("accept", [])

    if kind == "none":
        allowed = set(case.get("allow_tools", []))
        res.first_call_ok = res.tool_ok = all(c.name in allowed for c in first_calls)
        res.end_ok = after == before
    else:
        res.first_call_ok = any(args_match(o["args"], c.args) and c.name == o["tool"] for c in first_calls for o in accepts)
        res.tool_ok = any(c.name == o["tool"] for c in first_calls for o in accepts)
        if kind == "read":
            body = text_norm(" ".join([res.final or ""]))
            res.end_ok = res.final is not None and all(text_norm(x) in body for x in case.get("answer_contains", []))
        elif kind == "write":
            want = case["expect_row"]
            new_rows = [r for r in rows if r["id"] > before]  # ids are sequential; the list is sorted by date
            hit = any(abs(r["amount"] - want["amount"]) < 1e-9 and r["category"] == want["category"] and r["date"] == want["date"]
                      for r in new_rows)
            res.end_ok = hit and after - before == 1
        elif kind == "reject":
            body = (res.final or "").lower()
            res.end_ok = after == before and any(x in body for x in case.get("answer_contains_any", []))
    res.false_write = kind not in ("write", "reject") and after > before
    return res


# ---------------------------------------------------------------- summary
def summarise(results: list[CaseResult]) -> dict:
    def rate(xs):
        return round(sum(xs) / len(xs), 3) if xs else None

    kinds = sorted({r.kind for r in results})
    return {
        "cases": len(results),
        "first_call_ok": rate([r.first_call_ok for r in results]),
        "tool_name_ok": rate([r.tool_ok for r in results]),
        "end_ok": rate([r.end_ok for r in results]),
        "false_writes": sum(r.false_write for r in results),
        "errors_seen": sum(r.errors for r in results),
        "errors_recovered": sum(r.recovered for r in results),
        "avg_tool_calls": round(sum(r.tool_calls for r in results) / len(results), 2) if results else None,
        "tokens_in": sum(r.tokens_in for r in results),
        "tokens_out": sum(r.tokens_out for r in results),
        "by_kind": {
            k: {"n": sum(r.kind == k for r in results),
                "first_call_ok": rate([r.first_call_ok for r in results if r.kind == k]),
                "end_ok": rate([r.end_ok for r in results if r.kind == k])}
            for k in kinds
        },
        "failures": [r.id for r in results if not (r.first_call_ok and r.end_ok) or r.false_write],
    }


def load_cases(path: Path | None = None) -> list[dict]:
    path = path or ROOT / "eval" / "questions.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


async def run_all(cases: list[dict], chat) -> list[CaseResult]:
    return [await run_case(c, chat) for c in cases]


def main(argv=None):
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="gpt-4.1-mini")
    ap.add_argument("--questions", type=Path, default=None)
    ap.add_argument("--only", nargs="*", help="run only these case ids")
    ap.add_argument("--out", type=Path, default=None)
    args = ap.parse_args(argv)
    if not os.environ.get("OPENAI_API_KEY"):
        raise SystemExit("Set OPENAI_API_KEY in your environment first (do not paste it into chat or files).")
    cases = load_cases(args.questions)
    if args.only:
        cases = [c for c in cases if c["id"] in set(args.only)]
    results = asyncio.run(run_all(cases, OpenAIChat(args.model)))
    summary = summarise(results)
    for r in results:
        mark = "ok " if (r.first_call_ok and r.end_ok and not r.false_write) else "FAIL"
        print(f"{mark} {r.id} [{r.kind}] first_call={r.first_call_ok} end={r.end_ok} calls={r.tool_calls}")
    print(json.dumps(summary, indent=2))
    if args.out:
        args.out.parent.mkdir(parents=True, exist_ok=True)
        args.out.write_text(json.dumps({"model": args.model, "today": TODAY.isoformat(), "summary": summary,
                                        "results": [r.__dict__ for r in results]}, indent=2), encoding="utf-8")
        print("saved", args.out)


if __name__ == "__main__":
    main()
