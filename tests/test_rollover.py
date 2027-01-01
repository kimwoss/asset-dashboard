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


from types import SimpleNamespace
import json
import pytest
import year_rollover as yr


def fixture(year):
    old = year-1
    sheets = {t:SimpleNamespace(id=i,row_count=200,col_count=82)
              for i,t in enumerate([yr.LEDGER,yr.FLOW,yr.MONTH,yr.YEAR,yr.CONTROL,yr.REVIEW,yr.FIRE,"시뮬레이션"],1)}
    ledger = [[None]*85 for _ in range(40)]
    for i in range(12):
        c = 1+i*7
        ledger[1][c] = (date(old,i+1,1)-yr.EPOCH).days
        ledger[4][c:c+2] = ["소득",100]
        ledger[13][c+4:c+6] = ["기타",10]
        ledger[15][c+4:c+6] = ["총 지출",-40]
        ledger[21][c+1] = "항목"
        ledger[22][c] = ledger[1][c]
        ledger[24][c:c+5] = ["누계",None,21,-8,9]
        ledger[25+(i==1)][c] = "잔고"
        ledger[26+(i==1)][c] = "전월대비"
    dec = sheets_monthly.month_col(old,12)
    grid = [[None]*(dec+2) for _ in range(40)]
    for i in range(2,15):
        grid[i][2:4] = [str(i),"test"]
        grid[i][dec] = 1
    grid[0][dec] = (date(old,12,1)-yr.EPOCH).days
    grid[15][dec], grid[24][dec], grid[26][dec], grid[36][dec], grid[37][dec] = 13,13,3,3,10
    annual = [[None]*5+[f"{y}년" for y in range(2021,year)]]
    return sheets,{yr.LEDGER:ledger,yr.FLOW:[[],[old,12,1200,600]], yr.YEAR:annual,
                   yr.REVIEW:[["","연도",f"{old}년"]],yr.MONTH:grid, yr.CONTROL:[],
                   yr.FIRE:[["=INDEX('★월별자산'!A3:BN3,1,1)"]],"calendar":{}}


@pytest.mark.parametrize("year",[2028,2029,2030,2032,2040])
def test_rollover_plan_is_bounded_and_grows_calendar(year):
    sheets,data=fixture(year)
    req=yr.plan(sheets,data,year,[3,2,"snapshot"],500)
    assert req[0]["duplicateSheet"]["newSheetName"]==f"결산 {year-1}"
    assert req[1]["copyPaste"]["pasteType"]=="PASTE_VALUES"
    clears=[r["repeatCell"]["range"] for r in req if r.get("repeatCell",{}).get("cell")=={}]
    assert len(clears)==12
    assert all(c["startRowIndex"]==22 and c["endRowIndex"]==24 and
               c["endColumnIndex"]-c["startColumnIndex"]==6 for c in clears)
    def values(tab,r,c):
        start={"sheetId":sheets[tab].id,"rowIndex":r-1,"columnIndex":c}
        item=next(x["updateCells"] for x in req if x.get("updateCells",{}).get("start")==start)
        return [next(iter(x["userEnteredValue"].values())) for x in item["rows"][0]["values"]]
    assert values(yr.LEDGER,22,3)==[21,-8,9]
    assert values(yr.FLOW,59,0)[:4]==[year-1,12,1200,600]
    assert len(json.loads(values(yr.CONTROL,64,0)[-1]))==12
    assert values(yr.REVIEW,1,2)==[f"{year}년"]
    assert values(yr.LEDGER,2,78)==[f"=DATE({year},12,1)"]
    assert values(yr.MONTH,3,sheets_monthly.month_col(year,1))==[1]
    assert values(yr.FIRE,23,2)==["=INDEX('★월별자산'!3:3,1,1)"]
    grows = any(r.get("appendDimension",{}).get("dimension")=="COLUMNS" for r in req)
    assert grows == (sheets_monthly.month_col(year,12)+2 > sheets[yr.MONTH].col_count)


@pytest.mark.parametrize("problem",["archive","partial","flow","future","layout","duplicate"])
def test_unsafe_inputs_stop_before_any_reset(problem):
    sheets,data=fixture(2028)
    if problem=="archive": sheets["결산 2027"]=True
    if problem=="partial": data[yr.MONTH][37][-2]=None
    if problem=="flow": data[yr.FLOW][1][2]=100
    if problem=="future": data[yr.LEDGER][23][1]=(date(2028,1,2)-yr.EPOCH).days
    if problem=="layout": data[yr.LEDGER][24][1]=""
    if problem=="duplicate": data[yr.CONTROL]=[["year"],[2027]]
    with pytest.raises(ValueError):
        yr.plan(sheets,data,2028,[3,2,"snapshot"],500)


def test_rollover_on_an_already_open_year_is_read_only():
    sheet=SimpleNamespace(title=yr.LEDGER,get=lambda *a,**k:[[(date(2030,1,1)-yr.EPOCH).days]])
    book=SimpleNamespace(worksheets=lambda:[sheet])
    yr.run(book,date(2030,1,1),apply=True)
