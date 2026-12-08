"""Fill a database with made-up sample expenses (rupees) so the server has something to query.

    python -m expense_mcp.seed            # writes ~/.expense-mcp/expenses.csv
    EXPENSE_FILE=demo.csv python -m expense_mcp.seed
"""
from __future__ import annotations

import os

from .store import ExpenseStore

# (date, category, amount, note) - invented data, not anyone's real spending.
SAMPLE = [
    ("2026-11-01", "rent", 12000, "November rent"),
    ("2026-11-02", "food", 450, "Swiggy dinner"),
    ("2026-11-03", "transport", 220, "Uber to office"),
    ("2026-11-05", "bills", 1450.50, "Electricity bill"),
    ("2026-11-07", "food", 180, "Lunch"),
    ("2026-11-09", "shopping", 2599, "Headphones"),
    ("2026-11-12", "entertainment", 350, "Movie ticket"),
    ("2026-11-15", "food", 620, "Zomato order"),
    ("2026-11-18", "transport", 90, "Metro card top-up"),
    ("2026-11-21", "health", 540, "Pharmacy"),
    ("2026-11-25", "food", 300, "Groceries"),
    ("2026-12-01", "rent", 12000, "December rent"),
    ("2026-12-02", "food", 380, "Swiggy dinner"),
    ("2026-12-03", "transport", 260, "Uber"),
    ("2026-12-04", "bills", 799, "Internet bill"),
    ("2026-12-05", "food", 450, "Biryani with friends"),
    ("2026-12-05", "entertainment", 499, "Streaming subscription"),
    ("2026-12-06", "food", 210, "Lunch"),
    ("2026-12-07", "shopping", 1299, "T-shirt"),
    ("2026-12-07", "transport", 140, "Auto"),
]


def main() -> None:
    store = ExpenseStore(os.environ.get("EXPENSE_FILE") or None)
    path = os.environ.get("EXPENSE_FILE") or "~/.expense-mcp/expenses.csv"
    if store.list(limit=1)["matching_count"]:
        raise SystemExit(f"{path} already has data; use a fresh file (EXPENSE_FILE=demo.csv) to avoid duplicates")
    for day, cat, amount, note in SAMPLE:
        store.add(amount, cat, day, note)
    print(f"added {len(SAMPLE)} sample expenses to {path}")


if __name__ == "__main__":
    main()
