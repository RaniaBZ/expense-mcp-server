from datetime import date

import pytest

from expense_mcp.store import CATEGORIES, ExpenseError, ExpenseStore, parse_date, parse_month, to_paise

TODAY = date(2026, 12, 8)


@pytest.fixture
def store():
    s = ExpenseStore(":memory:", today=lambda: TODAY)
    yield s
    s.close()


@pytest.mark.parametrize("value,paise", [(450, 45000), (99.5, 9950), ("12.34", 1234), (0.01, 1), ("1e2", 10000)])
def test_to_paise_valid(value, paise):
    assert to_paise(value) == paise


@pytest.mark.parametrize("bad", [0, -5, "abc", "", None, True, float("nan"), float("inf"), 1.005, 10_000_001])
def test_to_paise_rejects(bad):
    with pytest.raises(ExpenseError):
        to_paise(bad)


@pytest.mark.parametrize("bad", ["2026-13-01", "2026-02-30", "05-12-2026", "2026/12/05", "", "2026-12-9", "tomorrow"])
def test_parse_date_rejects_bad_format_or_calendar(bad):
    with pytest.raises(ExpenseError):
        parse_date(bad, lambda: TODAY)


def test_parse_date_rejects_future_but_allows_today():
    assert parse_date("2026-12-08", lambda: TODAY) == "2026-12-08"
    with pytest.raises(ExpenseError, match="future"):
        parse_date("2026-12-09", lambda: TODAY)


@pytest.mark.parametrize("bad", ["2026-00", "2026-13", "202612", "2026-1", "Dec 2026"])
def test_parse_month_rejects(bad):
    with pytest.raises(ExpenseError):
        parse_month(bad)


def test_add_normalises_and_validates(store):
    e = store.add(450, " FOOD ", "2026-12-05", "  Swiggy   dinner ")
    assert e == {"id": 1, "amount": 450.0, "category": "food", "date": "2026-12-05", "note": "Swiggy dinner"}
    with pytest.raises(ExpenseError, match="category"):
        store.add(10, "groceries", "2026-12-05")
    with pytest.raises(ExpenseError, match="note"):
        store.add(10, "food", "2026-12-05", "x" * 201)
    assert store.list()["matching_count"] == 1  # failed adds stored nothing


def test_money_is_exact(store):
    for _ in range(3):
        store.add("10.10", "food", "2026-12-01")
    assert store.totals("2026-12")["total"] == 30.30  # 0.1 + 0.1 + 0.1 style float drift would break this


def test_list_filters_order_and_truncation(store):
    store.add(100, "food", "2026-11-30")
    store.add(200, "food", "2026-12-01")
    store.add(300, "transport", "2026-12-02")
    store.add(50, "food", "2026-12-02")
    r = store.list(month="2026-12")
    assert [e["date"] for e in r["expenses"]] == ["2026-12-02", "2026-12-02", "2026-12-01"]
    assert r["expenses"][0]["amount"] == 50.0  # same day: newest entry first
    assert store.list(category="food")["matching_total"] == 350.0
    small = store.list(limit=2)
    assert small["returned"] == 2 and small["truncated"] and small["matching_count"] == 4
    assert small["matching_total"] == 650.0  # total covers all matches, not just the page


@pytest.mark.parametrize("limit", [0, 201, -1, "5", True])
def test_list_rejects_bad_limit(store, limit):
    with pytest.raises(ExpenseError, match="limit"):
        store.list(limit=limit)


def test_totals_by_category_sorted_and_sum(store):
    store.add(450, "food", "2026-12-05")
    store.add(12000, "rent", "2026-12-01")
    store.add(150, "food", "2026-12-06")
    store.add(999, "food", "2026-11-30")  # other month, excluded
    t = store.totals("2026-12")
    assert t["by_category"] == {"rent": 12000.0, "food": 600.0}
    assert list(t["by_category"]) == ["rent", "food"]
    assert t["total"] == 12600.0 and t["transactions"] == 3
    assert sum(t["by_category"].values()) == t["total"]


def test_totals_empty_month(store):
    assert store.totals("2026-01") == {"month": "2026-01", "total": 0.0, "transactions": 0, "by_category": {}}


def test_odd_text_is_stored_as_plain_data_and_bad_filters_rejected(store):
    store.add(10, "food", "2026-12-01", "'); DROP TABLE expenses; --")
    store.add(10, "food", "2026-12-01", 'quotes " and, commas')
    assert store.list()["matching_count"] == 2
    assert {e["note"] for e in store.list()["expenses"]} == {"'); DROP TABLE expenses; --", 'quotes " and, commas'}
    with pytest.raises(ExpenseError):
        store.list(month="2026-12' OR '1'='1")
    with pytest.raises(ExpenseError):
        store.list(category="food' OR '1'='1")


def test_all_categories_accepted(store):
    for c in CATEGORIES:
        store.add(1, c, "2026-12-01")
    assert store.list()["matching_count"] == len(CATEGORIES)


def test_concurrent_adds_from_threads_lose_nothing(tmp_path):
    """The MCP SDK runs sync tools in worker threads, so the store must be thread-safe."""
    import threading

    s = ExpenseStore(tmp_path / "t.csv", today=lambda: TODAY)
    errors = []

    def worker():
        try:
            for _ in range(25):
                s.add(1, "food", "2026-12-01")
        except Exception as e:  # noqa: BLE001
            errors.append(e)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    assert not errors and s.list()["matching_count"] == 200
    s.close()


def test_default_path_is_in_home_not_cwd(monkeypatch, tmp_path):
    monkeypatch.setenv("HOME", str(tmp_path))  # Linux/macOS
    monkeypatch.setenv("USERPROFILE", str(tmp_path))  # Windows
    monkeypatch.chdir(tmp_path / ".")
    s = ExpenseStore(today=lambda: TODAY)
    s.add(1, "food", "2026-12-01")
    s.close()
    assert (tmp_path / ".expense-mcp" / "expenses.csv").exists()


def test_data_persists_across_restarts_and_manual_edits_are_seen(tmp_path):
    f = tmp_path / "e.csv"
    s1 = ExpenseStore(f, today=lambda: TODAY)
    s1.add(100, "food", "2026-12-01", "first")
    s2 = ExpenseStore(f, today=lambda: TODAY)  # a "restart"
    assert s2.list()["matching_count"] == 1
    assert s2.add(50, "food", "2026-12-02")["id"] == 2  # ids continue, not restart at 1
    with f.open("a", encoding="utf-8", newline="") as fh:  # someone adds a row by hand in a spreadsheet
        fh.write("9,7000,rent,2026-12-03,by hand,2026-12-03T00:00:00+00:00\n")
    assert s1.totals("2026-12")["by_category"]["rent"] == 70.0


def test_spreadsheet_formula_in_note_is_neutralised_on_disk(tmp_path):
    f = tmp_path / "e.csv"
    s = ExpenseStore(f, today=lambda: TODAY)
    s.add(10, "food", "2026-12-01", "=HYPERLINK(\"http://evil\")")
    assert "'=HYPERLINK" in f.read_text(encoding="utf-8")  # a spreadsheet will show it as text, not run it


def test_corrupt_row_gives_a_clear_error(tmp_path):
    f = tmp_path / "e.csv"
    s = ExpenseStore(f, today=lambda: TODAY)
    s.add(10, "food", "2026-12-01")
    with f.open("a", encoding="utf-8") as fh:
        fh.write("oops,not,a,row\n")
    with pytest.raises(ExpenseError, match="bad row at line 3"):
        s.list()
