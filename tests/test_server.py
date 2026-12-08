"""End-to-end tests: a real MCP client talks to the server in-process, and once over real stdio."""
import asyncio
import json
import os
import sys
from datetime import date

import pytest
from mcp import Client, StdioServerParameters

from expense_mcp.server import build_server
from expense_mcp.store import ExpenseStore

TODAY = date(2026, 12, 8)


def run(coro):
    return asyncio.run(coro)


def make_server(read_only=False):
    return build_server(ExpenseStore(":memory:", today=lambda: TODAY), read_only=read_only)


def payload(result):
    return json.loads(result.content[0].text)


def test_lists_three_tools_with_category_enum():
    async def go():
        async with Client(make_server()) as c:
            tools = {t.name: t for t in (await c.list_tools()).tools}
            assert set(tools) == {"add_expense", "list_expenses", "total_by_category"}
            cat = tools["add_expense"].input_schema["properties"]["category"]
            assert "food" in json.dumps(cat) and "rent" in json.dumps(cat)  # the model sees the allowed values
            assert tools["list_expenses"].annotations.read_only_hint is True
            assert tools["add_expense"].annotations.read_only_hint is False

    run(go())


def test_read_only_mode_removes_add_tool():
    async def go():
        async with Client(make_server(read_only=True)) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert names == {"list_expenses", "total_by_category"}
            r = await c.call_tool("add_expense", {"amount": 5, "category": "food", "date": "2026-12-01"})
            assert r.is_error

    run(go())


def test_add_then_query_roundtrip():
    async def go():
        async with Client(make_server()) as c:
            r = await c.call_tool("add_expense", {"amount": 450, "category": "food", "date": "2026-12-05", "note": "dinner"})
            assert not r.is_error and payload(r)["id"] == 1
            await c.call_tool("add_expense", {"amount": 12000, "category": "rent", "date": "2026-12-01"})
            t = payload(await c.call_tool("total_by_category", {"month": "2026-12"}))
            assert t["total"] == 12450.0 and t["by_category"]["food"] == 450.0
            ls = payload(await c.call_tool("list_expenses", {"category": "food"}))
            assert ls["matching_count"] == 1 and ls["expenses"][0]["note"] == "dinner"

    run(go())


@pytest.mark.parametrize(
    "tool,args,fragment",
    [
        ("add_expense", {"amount": -5, "category": "food", "date": "2026-12-01"}, "greater than 0"),
        ("add_expense", {"amount": 5, "category": "food", "date": "2027-01-01"}, "future"),
        ("add_expense", {"amount": 5, "category": "groceries", "date": "2026-12-01"}, "category"),
        ("add_expense", {"amount": "lots", "category": "food", "date": "2026-12-01"}, "amount"),
        ("total_by_category", {"month": "December"}, "YYYY-MM"),
        ("list_expenses", {"limit": 9999}, "limit"),
    ],
)
def test_bad_input_is_a_clear_error_not_a_crash(tool, args, fragment):
    async def go():
        async with Client(make_server()) as c:
            r = await c.call_tool(tool, args)
            assert r.is_error and fragment in r.content[0].text
            # server is still healthy afterwards
            ok = await c.call_tool("list_expenses", {})
            assert not ok.is_error

    run(go())


def test_real_stdio_subprocess(tmp_path):
    """Starts `python -m expense_mcp` as Claude Desktop or the Inspector would, over stdin/stdout."""

    async def go():
        env = {**os.environ, "EXPENSE_FILE": str(tmp_path / "t.csv")}
        src = os.path.join(os.path.dirname(__file__), "..", "src")
        env["PYTHONPATH"] = src + os.pathsep + env.get("PYTHONPATH", "")
        params = StdioServerParameters(command=sys.executable, args=["-m", "expense_mcp"], env=env)
        async with Client(params) as c:
            assert {t.name for t in (await c.list_tools()).tools} == {"add_expense", "list_expenses", "total_by_category"}
            r = await c.call_tool("add_expense", {"amount": 99.5, "category": "food", "date": "2026-01-02"})
            assert not r.is_error and payload(r)["amount"] == 99.5

    run(go())


def test_example_client_config_launches_a_working_server(tmp_path):
    """Reads examples/claude_desktop_config.json, fills in the two placeholder paths, and starts the server
    exactly as that file says (command, args, env), the way an MCP host does."""
    cfg_path = os.path.join(os.path.dirname(__file__), "..", "examples", "claude_desktop_config.json")
    entry = json.load(open(cfg_path, encoding="utf-8"))["mcpServers"]["expenses"]
    assert set(entry) >= {"command", "args", "env"}

    data_file = str(tmp_path / "from_config.csv")
    command = entry["command"].replace("/FULL/PATH/TO/python", sys.executable)
    env = {k: v.replace("/FULL/PATH/TO/expenses.csv", data_file) for k, v in entry["env"].items()}
    src = os.path.join(os.path.dirname(__file__), "..", "src")
    env = {**os.environ, **env, "PYTHONPATH": src + os.pathsep + os.environ.get("PYTHONPATH", "")}

    async def go():
        params = StdioServerParameters(command=command, args=entry["args"], env=env)
        async with Client(params) as c:
            names = {t.name for t in (await c.list_tools()).tools}
            assert names == {"add_expense", "list_expenses", "total_by_category"}
            r = await c.call_tool("add_expense", {"amount": 10, "category": "food", "date": "2026-01-02"})
            assert not r.is_error

    run(go())
    assert os.path.exists(data_file)  # the EXPENSE_FILE from the config was honoured
