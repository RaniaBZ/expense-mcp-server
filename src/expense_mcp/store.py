"""Storage and validation. Plain Python + a CSV file, no MCP imports, so it is easy to unit-test.

Money is stored as integer paise, never floats, so totals are exact.
"""
from __future__ import annotations

import re
import csv
import threading
from collections.abc import Callable
from datetime import date, datetime, timezone
from decimal import Decimal, InvalidOperation
from pathlib import Path

CATEGORIES = ("food", "transport", "rent", "bills", "shopping", "health", "entertainment", "other")
MAX_RUPEES = Decimal("10000000")  # 1 crore: anything larger is almost certainly a typo
MAX_NOTE_LEN = 200
MAX_LIMIT = 200

_DATE_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
_MONTH_RE = re.compile(r"^\d{4}-(0[1-9]|1[0-2])$")


def default_db_path() -> Path:
    """A fixed place in the home folder, so it does not depend on which folder the AI app launches us from."""
    return Path.home() / ".expense-mcp" / "expenses.csv"


class ExpenseError(ValueError):
    """Raised for invalid input. The message is safe to show to the AI assistant."""


def to_paise(amount: object) -> int:
    if isinstance(amount, bool):
        raise ExpenseError("amount must be a number")
    try:
        d = Decimal(str(amount).strip())
    except InvalidOperation:
        raise ExpenseError("amount must be a number") from None
    if not d.is_finite():
        raise ExpenseError("amount must be a finite number")
    if d <= 0:
        raise ExpenseError("amount must be greater than 0")
    if d > MAX_RUPEES:
        raise ExpenseError(f"amount is too large (maximum is {MAX_RUPEES:,} rupees)")
    if d != d.quantize(Decimal("0.01")):
        raise ExpenseError("amount can have at most 2 decimal places")
    return int(d * 100)


def check_category(category: str) -> str:
    c = str(category).strip().lower()
    if c not in CATEGORIES:
        raise ExpenseError(f"category must be one of: {', '.join(CATEGORIES)}")
    return c


def parse_date(value: str, today: Callable[[], date] = date.today) -> str:
    v = str(value).strip()
    if not _DATE_RE.match(v):
        raise ExpenseError("date must look like YYYY-MM-DD, for example 2026-12-05")
    try:
        d = date.fromisoformat(v)
    except ValueError:
        raise ExpenseError(f"{v} is not a real calendar date") from None
    if d > today():
        raise ExpenseError("date is in the future; expenses can only be recorded for today or earlier")
    return v


def parse_month(value: str) -> str:
    v = str(value).strip()
    if not _MONTH_RE.match(v):
        raise ExpenseError("month must look like YYYY-MM, for example 2026-12")
    return v


def clean_note(note: str) -> str:
    n = " ".join(str(note).split())
    if len(n) > MAX_NOTE_LEN:
        raise ExpenseError(f"note is too long (maximum {MAX_NOTE_LEN} characters)")
    return n


def safe_for_spreadsheet(text: str) -> str:
    """Stop a note like '=HYPERLINK(...)' from running as a formula if the CSV is opened in Excel."""
    return "'" + text if text[:1] in ("=", "+", "-", "@") else text


def rupees(paise: int) -> float:
    return round(paise / 100, 2)


_FIELDS = ["id", "amount_paise", "category", "date", "note", "created_at"]


class ExpenseStore:
    """Expenses in a CSV file you can also open in a spreadsheet.

    Reads re-read the file each time, so manual edits are picked up. Fine for personal-scale data.
    Use path ":memory:" for tests (nothing is written to disk).
    """

    def __init__(self, path: str | Path | None = None, today: Callable[[], date] = date.today):
        self._today = today
        # Tools run in worker threads in the MCP SDK; the lock keeps concurrent appends from interleaving.
        self._lock = threading.Lock()
        self._memory: list[dict] | None = None
        self._path: Path | None = None
        if path is not None and str(path) == ":memory:":
            self._memory = []
            return
        self._path = Path(path).expanduser() if path is not None else default_db_path()
        self._path.parent.mkdir(parents=True, exist_ok=True)
        if not self._path.exists() or self._path.stat().st_size == 0:
            with self._path.open("w", newline="", encoding="utf-8") as f:
                csv.DictWriter(f, _FIELDS).writeheader()

    # --- file access -------------------------------------------------------------------------
    def _rows(self) -> list[dict]:
        if self._memory is not None:
            return list(self._memory)
        rows = []
        with self._path.open(newline="", encoding="utf-8") as f:
            for n, r in enumerate(csv.DictReader(f), start=2):
                try:
                    rows.append(
                        {"id": int(r["id"]), "paise": int(r["amount_paise"]), "category": r["category"],
                         "date": r["date"], "note": r["note"]}
                    )
                except (KeyError, TypeError, ValueError):
                    raise ExpenseError(f"the expenses file has a bad row at line {n}; fix or remove it") from None
        return rows

    def _append(self, row: dict) -> None:
        if self._memory is not None:
            self._memory.append(row)
            return
        with self._path.open("a", newline="", encoding="utf-8") as f:
            csv.DictWriter(f, _FIELDS).writerow(
                {"id": row["id"], "amount_paise": row["paise"], "category": row["category"], "date": row["date"],
                 "note": safe_for_spreadsheet(row["note"]),
                 "created_at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
            )

    # --- public API --------------------------------------------------------------------------
    def add(self, amount: object, category: str, spent_on: str, note: str = "") -> dict:
        paise = to_paise(amount)
        cat = check_category(category)
        day = parse_date(spent_on, self._today)
        text = clean_note(note)
        with self._lock:
            new_id = max((r["id"] for r in self._rows()), default=0) + 1
            self._append({"id": new_id, "paise": paise, "category": cat, "date": day, "note": text})
        return {"id": new_id, "amount": rupees(paise), "category": cat, "date": day, "note": text}

    def list(self, month: str | None = None, category: str | None = None, limit: int = 50) -> dict:
        if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= MAX_LIMIT:
            raise ExpenseError(f"limit must be a whole number between 1 and {MAX_LIMIT}")
        m = parse_month(month) if month is not None else None
        c = check_category(category) if category is not None else None
        with self._lock:
            rows = self._rows()
        rows = [r for r in rows if (m is None or r["date"][:7] == m) and (c is None or r["category"] == c)]
        rows.sort(key=lambda r: (r["date"], r["id"]), reverse=True)
        page = rows[:limit]
        return {
            "matching_count": len(rows),
            "matching_total": rupees(sum(r["paise"] for r in rows)),
            "returned": len(page),
            "truncated": len(rows) > len(page),
            "expenses": [
                {"id": r["id"], "amount": rupees(r["paise"]), "category": r["category"], "date": r["date"],
                 "note": r["note"]}
                for r in page
            ],
        }

    def totals(self, month: str) -> dict:
        m = parse_month(month)
        with self._lock:
            rows = [r for r in self._rows() if r["date"][:7] == m]
        by_cat: dict[str, int] = {}
        for r in rows:
            by_cat[r["category"]] = by_cat.get(r["category"], 0) + r["paise"]
        ordered = dict(sorted(by_cat.items(), key=lambda kv: kv[1], reverse=True))
        return {
            "month": m,
            "total": rupees(sum(by_cat.values())),
            "transactions": len(rows),
            "by_category": {k: rupees(v) for k, v in ordered.items()},
        }

    def close(self) -> None:  # kept so callers and tests can treat it like any resource
        pass
