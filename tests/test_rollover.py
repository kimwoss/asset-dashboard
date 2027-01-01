from datetime import date
import sheets_review
import sheets_spending
import sheets_monthly


def test_shifted_review_columns():
    assert sheets_review.year_columns(["", "연도", "2027년", "", "2026년", "", "2025년"]) == {
        2027: (2, 3), 2026: (4, 5), 2025: (6, 7)}


def test_past_ledger_removes_misc_transfers():
    grid = [[None] * 84 for _ in range(15)]
    for m in range(12):
        i = m * 7
        grid[0][i+1] = (date(2026,m+1,1)-date(1899,12,30)).days
        grid[3][i+2] = 200
        grid[12][i+5:i+7] = ["기타", 1000]
        grid[14][i+5:i+7] = ["총 지출", 950]
    rows = sheets_spending.archived_spending(grid)
    assert len(rows) == 12
    assert sum(row["expense"] for row in rows) == 600


def test_january_closes_use_december_not_legacy_column(monkeypatch):
    grid = [[0]*35 for _ in range(38)]
    grid[2][2:4] = ["CMA","우현"]
    grid[2][9], grid[2][32], grid[2][34] = 5, 10, 17
    grid[37][9], grid[37][32], grid[37][34] = 5, 10, 17
    monkeypatch.setattr(sheets_monthly, "sheet_grid", lambda: grid)
    m = sheets_monthly.fetch_monthly(date(2027,1,1))
    assert m["closes"]["2026-12-31"] == 10
    assert "2027-01-31" not in m["closes"]
    h = sheets_monthly.fetch_asset_history(date(2027,1,1))
    assert h["totals"]["net"] == {"m1":10, "y1":10}
