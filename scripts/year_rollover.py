"""KST rollover. Build and validate the entire plan before a single atomic Sheets update."""
from __future__ import annotations

import argparse
import json
import math
import os
import re
import secrets
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import sheets_fire
import sheets_monthly as sm
from sheets_monthly import _col_a1 as col

KST = timezone(timedelta(hours=9))
EPOCH = date(1899, 12, 30)
LEDGER, MONTH, YEAR = "★가계부", "★월별자산", "★연도별자산(자동수식)"
FLOW, REVIEW, CONTROL, FIRE = "시각화", "연간리뷰", "결산조정", "★종합"
ROOT = Path(__file__).resolve().parents[1]


def require(ok, message):
    if not ok:
        raise ValueError(message)


def cell(grid, r, c):
    # Rows are one-based, columns zero-based.
    return grid[r-1][c] if r <= len(grid) and c < len(grid[r-1]) else None


def number(v):
    require(type(v) in (int, float) and math.isfinite(v), "Missing or invalid numeric cell")
    return v


def day(v):
    return EPOCH + timedelta(days=int(number(v)))


def rect(sid, r, n, c, width):
    return dict(sheetId=sid, startRowIndex=r-1, endRowIndex=r-1+n,
                startColumnIndex=c, endColumnIndex=c+width)


def put(sid, r, c, *values):
    def val(x):
        if isinstance(x, str):
            return {"formulaValue" if x.startswith("=") else "stringValue": x}
        return {"numberValue": number(x)}
    return {"updateCells": {"start": dict(sheetId=sid, rowIndex=r-1, columnIndex=c),
                            "rows": [{"values": [{"userEnteredValue": val(x)} for x in values]}],
                            "fields": "userEnteredValue"}}


def copy(src, dst, kind="PASTE_VALUES"):
    return {"copyPaste": {"source": src, "destination": dst, "pasteType": kind}}


def ranges(book, spec, option="UNFORMATTED_VALUE"):
    result = book.values_batch_get([f"'{name}'!{area}" for name, area in spec],
                                   params={"valueRenderOption":option})
    return [part.get("values", []) for part in result["valueRanges"]]


def read_inputs(book):
    spec = [(LEDGER,"A1:CG"),(FLOW,"A57:E"),(MONTH,"1:40"),(YEAR,"1:2"),
            (REVIEW,"1:1"),(CONTROL,"A63:K")]
    data = {name:grid for (name,_),grid in zip(spec,ranges(book,spec))}
    allocation, story, sim = ranges(book, [(FIRE,"C23:C28"),(FIRE,"B3"),("시뮬레이션","D3:D6")],
                                     "FORMULA")
    data[FIRE] = allocation
    data["calendar"] = {(FIRE,3,1):cell(story,1,0), ("시뮬레이션",3,3):cell(sim,1,0),
                        ("시뮬레이션",6,3):cell(sim,4,0)}
    return data


def ledger_summary(grid, year):
    rows, totals = [], []
    for i in range(12):
        c = 1 + 7*i
        require(day(cell(grid, 2, c)) == date(year, i+1, 1), "Ledger month header mismatch")
        for r, offset, label in [(5, 0, "소득"), (14, 4, "기타"), (16, 4, "총 지출"),
                                 (22, 1, "항목")]:
            require(cell(grid, r, c+offset) == label, "Unexpected ledger labels")
        matches = [r for r in range(24, len(grid)+1) if cell(grid, r, c) == "누계"]
        require(len(matches) == 1 and any(cell(grid, matches[0]+offset, c) == "잔고" for offset in (1,2,3)),
                "Missing or ambiguous subtotal")
        end = matches[0]
        for r in range(23, end):
            stamp = cell(grid, r, c)
            if isinstance(stamp, (int, float)) and stamp > 30000:
                require(day(stamp).year <= year, "New-year transactions already present")
        rows.append({"year": year, "month": i+1, "income": number(cell(grid, 5, c+1)),
                     "expense": number(cell(grid, 14, c+5)) - number(cell(grid, 16, c+5))})
        totals.append(end)
    return rows, totals


def read_dividends(year):
    # Only the last available publication from the closing year is eligible.
    import crypto_util
    candidates = []
    pw = crypto_util.get_passphrase()
    for name in ("latest.enc", "live.enc"):
        path = ROOT / "docs/data" / name
        if path.exists():
            candidates.append(json.loads(crypto_util.decrypt_bytes(path.read_text(encoding="utf8"), pw)))
    try:
        from update_live import _load_prev
        candidates.append(_load_prev()[0])
    except Exception:
        pass
    for obj in sorted(candidates, key=lambda o: o.get("updated_at", ""), reverse=True):
        fin = obj.get("financial") or {}
        holdings = fin.get("holdings") or []
        if fin.get("year") == year and holdings and str(obj.get("updated_at", "")).startswith(str(year)):
            return [sum(number(h[k]) for h in holdings) for k in ("div_krw","div_net_krw")] + [obj["updated_at"]]
    raise ValueError("Closing-year financial snapshot unavailable")


def extend_months(req, ws, grid, year):
    """Grow in 24-column units. Never copy loan payments or positions into future months."""
    first, last = sm.month_col(year, 1), sm.month_col(year, 12)
    if last + 2 > ws.col_count:
        req.append({"appendDimension": {"sheetId":ws.id, "dimension":"COLUMNS",
                                        "length":last + 2 - ws.col_count}})
    for i in range(12):
        j = first + i*2
        a, prev = col(j), col(j-2)
        header = cell(grid, 1, j)
        if header not in (None, ""):
            require(day(header) == date(year, i+1, 1), "Unexpected month column")
        else:
            require(all(cell(grid, r, k) in (None, "") for r in range(1,41) for k in (j,j+1)),
                    "Future month columns occupied")
            req.append(copy(rect(ws.id,1,40,first-2,2),rect(ws.id,1,40,j,2),"PASTE_FORMAT"))
            req.append(put(ws.id,1,j,f"=DATE({year},{i+1},1)"))
            for r, expr in {16:"SUM(@3:@15)",19:"SUM(@17:@18)",24:"SUM(@20:@23)",
                            25:"@16+@19+@24",33:"SUM(@26:@32)",36:"SUM(@34:@35)",
                            37:"@33+@36",38:'IF(AND(@16>0,COUNT(@26:@35)>0),@25-@37,"")',
                            39:f'IF(COUNT(@38,{prev}38)=2,@38-{prev}38,"")',
                            40:f'IFERROR(@39/{prev}38,"")'}.items():
                req.append(put(ws.id,r,j,"="+expr.replace("@", a)))
            req.append({"repeatCell":{"range":rect(ws.id,3,36,j+1,1),
                        "cell":{"userEnteredValue":{"formulaValue":
                            f'=IFERROR(IF({a}3="","",{a}3/{prev}3-1),"")'}},
                        "fields":"userEnteredValue"}})
            req.append(put(ws.id,40,j+1,f'=IFERROR(IF({a}38="","",{a}38/{col(first-2)}38-1),"")'))
    # January opening = last known balance. Preserve pre-entered rows including explicit zeroes.
    for r in [*range(3,16),17,18,20,21,22,23,*sm.LIAB_ROWS]:
        if cell(grid,r,first) in (None,"") and cell(grid,r,first-2) not in (None,""):
            req.append(put(ws.id,r,first,number(cell(grid,r,first-2))))


def plan(sheets, data, year, dividends, archive_id):
    old = year-1
    book, month, annual, viz, review, control, fire = (
        sheets[n] for n in (LEDGER,MONTH,YEAR,FLOW,REVIEW,CONTROL,FIRE))
    archive = f"결산 {old}"
    require(archive not in sheets, "Archive already exists; refusing replacement")
    rows, ends = ledger_summary(data[LEDGER], old)
    summary = data[FLOW][1]
    require(summary[0] == old and len(summary) >= 4 and
            all(row[0] != old for row in data[FLOW][2:] if row), "Annual summary already rotated")
    for k, i in (("income",2),("expense",3)):
        require(abs(sum(x[k] for x in rows)-number(summary[i])) < 0.01, "Annual totals do not reconcile")
    months = data[MONTH]
    dec = sm.month_col(old,12)
    require(day(cell(months,1,dec)) == date(old,12,1), "December column missing")
    gross, debt, net = [number(cell(months, r, dec)) for r in (25,37,38)]
    require(gross > 0 and abs(gross-debt-net)<0.01, "December balance does not reconcile")
    for i, end in enumerate(ends):
        c = 1+i*7
        require(not any(isinstance(cell(data[LEDGER],r,k),str) and
                        cell(data[LEDGER],r,k).startswith(("#REF!", "#DIV/0!", "#VALUE!", "#N/A"))
                        for k in range(c,c+6) for r in range(2,end+1)), "Ledger formula error")
    require(len(sm._account_rows(months)) == sm.ACCT_ROW_LAST-sm.ACCT_ROW_FIRST+1,
            "Monthly account layout changed")
    # Duplicate and freeze before touching transaction cells. The unique title also
    # prevents two independently queued jobs from applying the reset twice.
    req = [{"duplicateSheet":{"sourceSheetId":book.id, "newSheetId":archive_id,
                              "newSheetName":archive}},
           copy({"sheetId":book.id},{"sheetId":archive_id})]
    # Preserve an independent frozen copy of all asset rows below the ledger.
    start = book.row_count + 1
    req.append({"appendDimension":{"sheetId":archive_id,"dimension":"ROWS","length":42}})
    req.append(put(archive_id,start,0,f"{old}년 월별 자산 마감"))
    for src,width,dst in [(0,5,0),(dec-22,24,5)]:
        req.append(copy(rect(month.id,1,40,src,width), rect(archive_id,start+1,40,dst,width)))
    # Yearly figures, dividend estimates and the monthly series live only in this private book.
    records = data[CONTROL]
    require(not records or records[0][:3] == ["연도","입력 월","소득"], "Closing register occupied")
    require(not any(row and row[0] == old for row in records), "Duplicate closing record")
    if not records:
        req.append(put(control.id,63,0,"연도","입력 월","소득","지출","총자산","부채","순자산",
                       "세전 배당 추정","세후 배당 추정","배당 기준일","월별 집계"))
    slot = 63 + max(1,len(records))
    if slot > control.row_count:
        req.append({"appendDimension":{"sheetId":control.id,"dimension":"ROWS","length":20}})
    req.append(put(control.id,slot,0,old,*summary[1:4],gross,debt,net,*dividends,json.dumps(rows)))
    req.append({"insertDimension":{"range":{"sheetId":viz.id,"dimension":"ROWS",
                "startIndex":58,"endIndex":59},"inheritFromBefore":True}})
    req.append(put(viz.id,59,0,old,*summary[1:4],archive))
    headers = data[REVIEW][0]
    if f"{year}년" not in headers:
        require(headers[2] == f"{old}년", "Review calendar changed")
        req.append({"insertDimension":{"range":{"sheetId":review.id,"dimension":"COLUMNS",
                    "startIndex":2,"endIndex":4},"inheritFromBefore":False}})
        req.append(copy(rect(review.id,1,30,4,2),rect(review.id,1,30,2,2),"PASTE_FORMAT"))
        req.append(put(review.id,1,2,f"{year}년"))
    # Reset just six input columns per month, never the subtotal/footer or the spacer.
    for i, end in enumerate(ends):
        c = 1+i*7
        req.append({"repeatCell":{"range":rect(book.id,23,end-23,c,6),
                                 "cell":{},"fields":"userEnteredValue"}})
        req.append(put(book.id,2,c,f"=DATE({year},{i+1},1)"))
        req.append(put(book.id,23,c,f"={col(c)}2"))
        if i:
            req.append(put(book.id,22,c+2,*(f"={col(c-7+k)}{ends[i-1]}" for k in (2,3,4))))
        else:
            balance = next(r for r in range(end+1,end+4) if cell(data[LEDGER],r,c) == "잔고")
            require(str(cell(data[LEDGER],balance+1,c)).replace(" ","") == "전월대비",
                    "Missing January comparison row")
            req.append(put(book.id,balance+1,c+3,f"=E{balance}-(D22+E22)"))
    req.append(put(book.id,22,3,*(number(cell(data[LEDGER],ends[-1],j)) for j in (80,81,82))))
    extend_months(req, month, months, year)
    ycol = 5+year-2021
    require(cell(data[YEAR],1,ycol-1)==f"{old}년", "Yearly column layout changed")
    if cell(data[YEAR],1,ycol) != f"{year}년":
        req.append({"insertDimension":{"range":{"sheetId":annual.id,"dimension":"COLUMNS",
                    "startIndex":ycol,"endIndex":ycol+1},"inheritFromBefore":True}})
        req.append(copy(rect(annual.id,1,40,ycol-1,1),rect(annual.id,1,40,ycol,1),"PASTE_FORMAT"))
    # Freeze the prior column from the December ledger, not a forecast formula.
    req.append(copy(rect(month.id,3,36,dec,1),rect(annual.id,3,36,ycol-1,1)))
    req.append(put(annual.id,1,ycol,f"{year}년"))
    req.append(put(annual.id,2,ycol,f"{year-1987}살&{year-1995}살"))
    current, prior = col(ycol),col(ycol-1)
    for r in range(3,39):
        req.append(put(annual.id,r,ycol,f"=INDEX('★월별자산'!{r}:{r},1,'결산조정'!$C$8)"))
    req.append(put(annual.id,39,ycol,f"={current}38-{prior}38"))
    req.append(put(annual.id,40,ycol,f'=IFERROR({current}39/{prior}38,"")'))
    req.append(put(control.id,6,0,f"{year}-01-01"))
    req.append(put(control.id,6,2,f"=MAX(TODAY(),DATE({year},1,1))"))
    stop = col(sm.month_col(year,12))
    req.append(put(control.id,8,2,
        f"=MAX(FILTER(COLUMN('★월별자산'!K1:{stop}1),ISNUMBER('★월별자산'!K1:{stop}1),"
        f"'★월별자산'!K1:{stop}1<=C6,'★월별자산'!K16:{stop}16>0,ISNUMBER('★월별자산'!K38:{stop}38)))"))
    req.append(put(control.id,10,2,"=INDEX('★월별자산'!1:1,1,C8)"))
    # Extend the existing allocation formulas without altering their row selection.
    for i, row in enumerate(data[FIRE],23):
        require(row and isinstance(row[0], str) and row[0].startswith("="), "FIRE layout changed")
        expr = re.sub(r"('★월별자산'!)A([0-9]+):[A-Z]+([0-9]+)", r"\g<1>\2:\3", row[0])
        if expr != row[0]:
            req.append(put(fire.id,i,2,expr))
    for (title, row, c), formula in data["calendar"].items():
        if not isinstance(formula, str) or not formula.startswith("="):
            continue
        if title == FIRE:
            fixed = formula.replace("G18+G19","G18+C19-'결산조정'!$C$7")
        else:
            offset = "'★종합'!C19-'결산조정'!$C$7"
            fixed = formula.replace(","+offset+",",",MAX(0,"+offset+"),")
        if fixed != formula:
            req.append(put(sheets[title].id,row,c,fixed))
    return req


def verify(book, year):
    old = year - 1
    dec = col(sm.month_col(old,12))
    spec = [(CONTROL,"A64:K"), (f"결산 {old}","A1:CF"), (FLOW,"A59:D59"),
            (REVIEW,"C1"),(LEDGER,"B2"),(FIRE,"G18"), (MONTH,dec+"38"), (CONTROL,"C8")]
    results = dict(zip(spec, ranges(book, spec)))
    def values(title, region):
        return results[title, region]
    record = next(row for row in values(CONTROL, "A64:K") if row and row[0] == old)
    archived, _ = ledger_summary(values(f"결산 {old}", "A1:CF"), old)
    require(json.loads(record[10]) == archived, "Archived months changed")
    require(values(FLOW,"A59:D59")[0][:4] == record[:4], "Annual flow mismatch")
    require(values(REVIEW,"C1")[0][0] == f"{year}년", "Review header missing")
    require(day(values(LEDGER,"B2")[0][0]).year == year, "Ledger not advanced")
    require(int(values(FIRE,"G18")[0][0]) == year, "FIRE year not advanced")
    require(abs(number(values(MONTH,dec+"38")[0][0]) - record[6]) < 0.01, "Closing assets changed")
    require(values(CONTROL,"C8")[0][0] >= sm.month_col(year,1)+1, "No new-year asset baseline")
    print("::notice title=Year rollover::Verified closed year and new ledger")


def run(book, today, apply=False, rehearse=False):
    sheets = {w.title:w for w in book.worksheets()}
    source = day(sheets[LEDGER].get("B2", value_render_option="UNFORMATTED_VALUE")[0][0]).year
    if source == today.year and not rehearse:
        if today.month == 1 and today.day == 1 and f"결산 {source-1}" in sheets:
            verify(book, source)
            if os.getenv("GITHUB_ENV") and datetime.now(KST).hour == 0:
                with open(os.environ["GITHUB_ENV"],"a",encoding="utf8") as env:
                    env.write("YEAR_ROLLED=true\n")
        return
    require(source == today.year-1 or (rehearse and source == today.year), "Unexpected ledger year")
    year = source+1
    data = read_inputs(book)
    if rehearse:
        # In-memory only. Use the most recent complete balance for an unfinished December.
        grid = [list(row) for row in data[MONTH]]
        j = sm.month_col(source,12)
        if not cell(grid,38,j):
            c, _, _ = sm.latest_complete_month(grid, today)
            require(c is not None, "No rehearsal balance")
            for r in range(3,39):
                grid[r-1].extend([None] * max(0,j+1-len(grid[r-1])))
                grid[r-1][j] = cell(grid,r,c)
        data[MONTH] = grid
    dividends = [0,0,"rehearsal"] if rehearse else read_dividends(source)
    requests = plan(sheets, data, year, dividends, secrets.randbelow(2**30)+1)
    print(f"Validated {source} -> {year}: {len(requests)} operations, 12 ledger blocks")
    if not apply or rehearse:
        return
    # Optimistic guard for edits while preparing the transaction. Archive and reset
    # are in one batch, so a failed request never leaves a half-cleared ledger.
    require(read_inputs(book) == data, "Input changed during preparation")
    book.batch_update({"requests":requests})
    if os.getenv("GITHUB_ENV"):
        with open(os.environ["GITHUB_ENV"],"a",encoding="utf8") as env:
            env.write("YEAR_ROLLED=true\n")
    for attempt in range(3):
        time.sleep(5)
        try:
            verify(book,year)
            return
        except Exception:
            if attempt == 2:
                raise


if __name__ == "__main__":
    import gspread
    parser = argparse.ArgumentParser()
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--apply",action="store_true")
    group.add_argument("--rehearse",action="store_true")
    args = parser.parse_args()
    now = datetime.now(KST).date()
    if args.apply and os.getenv("GITHUB_ACTIONS") == "true":
        require(os.getenv("GITHUB_REF") == "refs/heads/main", "Only main can rotate")
    try:
        gc = sheets_fire._authorize(gspread)
        run(gc.open_by_key(sheets_fire.SPREADSHEET_ID), now, args.apply, args.rehearse)
    except Exception as error:
        if not os.getenv("GITHUB_ACTIONS"):
            raise
        raise SystemExit(f"::error title=Year rollover::Verification failed ({type(error).__name__}). Check private ledger before retry.")
