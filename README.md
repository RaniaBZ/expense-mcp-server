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

- **Exact money:** amounts are stored as integer paise, never floats.
- **Clear errors:** bad input (negative amount, bad date, unknown category) returns a readable message, so the model can fix its call and retry.
- **Read-only mode:** `EXPENSE_READONLY=1` removes `add_expense` entirely.
- **Audit log:** one stderr line per tool call (tool and arguments).
- **CSV storage:** plain file you can open in Excel; notes starting with `=`, `+`, `-` or `@` are escaped so a spreadsheet won't run them as formulas.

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
python -m pytest -q        # 82 tests, no network or API keys; CI runs on Linux and Windows
```

Covers validation, money arithmetic, filtering, persistence, thread safety, and the server end to end, including a real `python -m expense_mcp` process over stdio and a launch from the example client config. It also tests the tool-selection evaluation harness below with scripted fake models.

## Tool-selection evaluation

Does a real model pick the right tool with the right arguments? `eval/questions.jsonl` has 25 natural questions
(reads, writes, questions that need no tool, and one that must be rejected). Each runs against a freshly seeded copy of
the server with the tools exposed exactly as a host would.

```bash
pip install -e ".[eval]"
export OPENAI_API_KEY=...        # set in your own shell
python eval/tool_selection.py --model gpt-4.1-mini --out eval/results/tool_selection_gpt-4.1-mini.json
```

Result with `gpt-4.1-mini` (temperature 0, one run): 25/25 correct first tool call and end state, 0 false writes
(a read question never stored an expense), and the future-dated expense was rejected cleanly.
This is a small set of fairly direct questions, so it is a sanity check, not a benchmark. Raw output: `eval/results/`.

## Limitations

Single-user, local CSV file, no authentication. No update or delete tools, on purpose.

## License

MIT.
