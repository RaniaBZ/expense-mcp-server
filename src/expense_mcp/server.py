"""The MCP server: exposes the expense store as three tools over stdio.

Run:  python -m expense_mcp
Env:  EXPENSE_FILE        path to the CSV file (default: ~/.expense-mcp/expenses.csv)
      EXPENSE_READONLY  set to 1 to remove the add_expense tool entirely
"""
from __future__ import annotations

import functools
import inspect
import json
import logging
import os
import sys
from typing import Literal

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp.types import ToolAnnotations

from .store import ExpenseError, ExpenseStore

# stdout belongs to the MCP protocol on stdio, so all logs go to stderr.
log = logging.getLogger("expense_mcp")
Category = Literal["food", "transport", "rent", "bills", "shopping", "health", "entertainment", "other"]

INSTRUCTIONS = (
    "Personal expense tracker. Amounts are in Indian rupees (INR). "
    "Use total_by_category for questions like 'how much did I spend on X in <month>'; "
    "use list_expenses to see individual entries. Never guess numbers: always call a tool."
)


def _expected(fn):
    """Show validation messages to the assistant (so it can fix its input and retry).

    Only ExpenseError is passed through. Any other exception is a bug: the SDK hides its text
    from the client and logs it here, so internal details never leak.
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs):
        try:
            return fn(*args, **kwargs)
        except ExpenseError as e:
            raise ToolError(str(e)) from None

    wrapper.__doc__ = inspect.cleandoc(fn.__doc__ or "")  # no stray indentation in the description the model reads
    return wrapper


def _audit(tool: str, **args: object) -> None:
    """One log line per tool call (arguments only, never the data returned)."""
    log.info("tool_call %s", json.dumps({"tool": tool, **args}, default=str))


def build_server(store: ExpenseStore, read_only: bool = False) -> MCPServer:
    server = MCPServer("expense-tracker", instructions=INSTRUCTIONS)

    if not read_only:

        @server.tool(annotations=ToolAnnotations(readOnlyHint=False, destructiveHint=False, idempotentHint=False))
        @_expected
        def add_expense(amount: float, category: Category, date: str, note: str = "") -> dict:
            """Record one expense in rupees.

            amount: rupees, greater than 0, at most 2 decimal places (e.g. 450 or 99.50).
            category: one of the allowed categories.
            date: the day it was spent, as YYYY-MM-DD. Today or earlier.
            note: optional short description (max 200 characters).
            """
            _audit("add_expense", amount=amount, category=category, date=date)
            return store.add(amount, category, date, note)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    @_expected
    def list_expenses(month: str | None = None, category: Category | None = None, limit: int = 50) -> dict:
        """List recorded expenses, newest first.

        month: optional, YYYY-MM, to see only one month.
        category: optional, to see only one category.
        limit: how many entries to return (1 to 200, default 50).
        The result also gives matching_count and matching_total across ALL matches, even if truncated.
        """
        _audit("list_expenses", month=month, category=category, limit=limit)
        return store.list(month, category, limit)

    @server.tool(annotations=ToolAnnotations(readOnlyHint=True))
    @_expected
    def total_by_category(month: str) -> dict:
        """Total spending per category for one month, plus the grand total.

        month: YYYY-MM, for example 2026-12.
        """
        _audit("total_by_category", month=month)
        return store.totals(month)

    return server


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO, format="%(asctime)s %(name)s %(message)s")
    store = ExpenseStore(os.environ.get("EXPENSE_FILE") or None)
    read_only = os.environ.get("EXPENSE_READONLY", "").strip().lower() in {"1", "true", "yes"}
    log.info("starting expense-tracker (read_only=%s)", read_only)
    build_server(store, read_only).run()


if __name__ == "__main__":
    main()
