# expense-mcp-server

[![tests](https://github.com/RaniaBZ/expense-mcp-server/actions/workflows/ci.yml/badge.svg)](https://github.com/RaniaBZ/expense-mcp-server/actions)

A small [MCP](https://modelcontextprotocol.io) (Model Context Protocol) server that lets an AI assistant record and
query personal expenses in rupees. The assistant calls three tools instead of guessing numbers, and every input is
validated so a bad call returns a clear message the assistant can fix.

```
You: "How much did I spend on food in December?"
 -> AI app (MCP client) calls total_by_category(month="2026-12")
 -> this server reads the CSV file and returns {"by_category": {"food": 1040.0, ...}}
 -> AI: "You spent Rs 1,040 on food in December."
```

## Tools

| Tool | What it does | Read-only |
|---|---|---|
| `add_expense(amount, category, date, note="")` | Records one expense. Rupees, > 0, at most 2 decimals; date `YYYY-MM-DD`, not in the future. | no |
| `list_expenses(month=None, category=None, limit=50)` | Newest first. Also returns `matching_count` and `matching_total` over **all** matches, even when the list is truncated. | yes |
| `total_by_category(month)` | Spending per category for a month (`YYYY-MM`), largest first, plus the grand total. | yes |

Categories: food, transport, rent, bills, shopping, health, entertainment, other. They are exposed in the tool schema
as an enum, so the assistant sees the allowed values.

## Design choices

- **Money is stored as integer paise, never floats**, so totals are exact (a test adds `10.10` three times and expects exactly `30.30`).
- **Validation errors reach the assistant.** Expected input mistakes (negative amount, bad date, unknown category) are
  returned as readable tool errors so the model can correct itself and retry. Any other exception is treated as a bug:
  its text stays in the server log and is not sent to the client.
- **Read-only mode:** `EXPENSE_READONLY=1` removes `add_expense` entirely (the tool is not registered, rather than refusing at call time).
- **Audit log:** one line per tool call (tool name and arguments, not returned data) on stderr. On stdio, stdout is reserved for the protocol.
- **Plain CSV storage** you can open in Excel. Notes that start with `=`, `+`, `-` or `@` are prefixed with `'` on disk, so a spreadsheet shows them as text instead of running them as a formula (a test covers this). Quotes, commas and SQL-looking text are stored as plain data.
- **Thread-safe store.** The SDK runs sync tools in worker threads, so writes are serialised with a lock; a test runs 8 threads x 25 inserts and expects exactly 200 rows. (An earlier SQLite version of this project crashed on threads, found by the end-to-end tests.)
- **Fixed default database location** (`~/.expense-mcp/expenses.csv`), because AI apps launch servers from arbitrary folders.

## Run it

Requires Python 3.10+ (and Node.js only if you use the Inspector).

```bash
pip install -e ".[dev]"
EXPENSE_FILE=demo.csv python -m expense_mcp.seed          # 20 made-up expenses (Nov-Dec 2026)
```

**Try it without any AI app, using the MCP Inspector** (opens a browser UI where you click each tool):

```bash
npx @modelcontextprotocol/inspector -e EXPENSE_FILE=demo.csv python -m expense_mcp
```

Or call a tool from the command line:

```bash
npx @modelcontextprotocol/inspector --cli -e EXPENSE_FILE=demo.csv python -m expense_mcp \
  --method tools/call --tool-name total_by_category --tool-arg month=2026-12
```

Note: the Inspector starts the server with a clean environment, so pass variables with `-e` as above.

**Connect it to an MCP client** such as Claude Desktop: add the block from
[`examples/claude_desktop_config.json`](examples/claude_desktop_config.json) to the client's MCP config, using full
paths to your Python and database file, then restart the client.

## Tests

```bash
python -m pytest -q        # 55 tests, no network and no API keys
```

They cover input validation, exact money arithmetic, filtering and ordering, special characters and spreadsheet formulas, persistence, thread safety, and
three levels of server behaviour: an in-process MCP client, read-only mode, and a **real `python -m expense_mcp`
subprocess over stdio** (the way desktop clients launch it).

## What was and was not verified

- All 55 tests pass on Linux (Python 3.10) and on Windows 10 (Python 3.13).
- The MCP Inspector connects on both, over stdio, and lists the three tools.
- Verified with the official MCP Python client (in-process and over stdio) and the Inspector's CLI mode.
- The Claude Desktop config follows the documented format but is not covered by automated tests.
- Not measured: how often a given AI model picks the right tool for a question. That needs an LLM and a question set; it is not part of this repo.

## Limitations

- Single user, local CSV file, no authentication. Every read re-reads the whole file, which is fine for personal-scale data (thousands of rows) but not for large ones. Two separate server processes writing the same file at once are not coordinated. Do not expose it over a network as is.
- No update or delete tools, on purpose, to keep the write surface small.
- Currency is fixed to INR; categories are a fixed list.
- Sample data is invented.

## License

MIT.
