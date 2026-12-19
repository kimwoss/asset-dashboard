"""Read the private family ledger; publish only inside the existing encrypted payload.

The service account has read-only access. Resolve the title through Drive rather
than embedding the private spreadsheet ID in this public repository.
"""
from datetime import datetime, timedelta, timezone
from collections import defaultdict
import re

from sheets_fire import _authorize

TITLE = "분당부부 양가관리"
RANGES = [
    "'연간설정'!B7:J16",
    "'연간정산'!B7:K46",
    "'연간정산'!B50:M69",
    "'검진정산'!B7:K26",
    "'기록'!B7:H1006",
    "'운영규약'!B6:D19",
]
KST = timezone(timedelta(hours=9))


def _rows(values, width, numeric=()):
    result = []
    for raw in values:
        if not raw or raw[0] in ("", None):
            continue
        row = (list(raw) + [None] * width)[:width]
        for i in numeric:
            if not isinstance(row[i], (int, float)) or isinstance(row[i], bool):
                raise ValueError("Invalid numeric ledger field")
        result.append(row)
    return result


def _date(value):
    if isinstance(value, (int, float)):
        return (datetime(1899, 12, 30) + timedelta(days=value)).date().isoformat()
    if value:
        m = re.match(r"^(\d{4})[-./년 ]+(\d{1,2})[-./월 ]+(\d{1,2})", str(value))
        if m:
            return datetime(*map(int, m.groups())).date().isoformat()
    return None


def parse_family(value_ranges):
    if len(value_ranges) != len(RANGES):
        raise ValueError("Missing ledger ranges")
    vals = [v.get("values", []) for v in value_ranges]
    settings = _rows(vals[0], 9, range(9))
    support = _rows(vals[1], 10, [0, *range(2, 10)])
    visits = _rows(vals[2], 12, [0, *range(2, 12)])
    health = _rows(vals[3], 10, [0, 1, *range(3, 8)])
    if not settings or any(
        sum(r[0] == y[0] for r in support) != 4
        or sum(r[0] == y[0] for r in visits) != 2
        or sum(r[0] <= y[0] <= r[1] for r in health) != 4
        for y in settings
    ):
        raise ValueError("Incomplete annual ledger")
    for row in health:
        row[8] = _date(row[8])
    # Records are factual inputs; balance and carryover come from sheet formulas.
    # Omit private free text and record author; retain each year's latest 25 rows.
    by_year = defaultdict(list)
    bonus = defaultdict(lambda: defaultdict(float))
    events = defaultdict(lambda: defaultdict(lambda: defaultdict(float)))
    for row in _rows(vals[4], 7):
        date = _date(row[0])
        if not date or not row[1] or not row[2]:
            continue
        row[0] = date
        year = date[:4]
        by_year[year].append(row)
        amount = row[4] if isinstance(row[4], (int, float)) else 0
        if row[2] == "특별성과급":
            bonus[year][row[1]] += amount
        if row[2] == "정기지원":
            events[year][row[1]][str(row[3] or "기타")] += amount
    rules = _rows(vals[5], 3)
    return {
        "as_of": datetime.now(KST).isoformat(timespec="seconds"),
        "settings": settings,
        "support": support,
        "visits": visits,
        "health": health,
        "bonus": {y: dict(x) for y, x in bonus.items()},
        "events": {y: {p: dict(e) for p, e in x.items()} for y, x in events.items()},
        "records": {y: sorted(x, key=lambda r: r[0], reverse=True)[:25]
                    for y, x in by_year.items()},
        "record_counts": {y: len(x) for y, x in by_year.items()},
        "rules": rules,
    }


def fetch_family():
    try:
        import gspread
        gc = _authorize(gspread)
        if gc is None:
            return {}
        matches = gc.list_spreadsheet_files(title=TITLE)
        ids = {f["id"] for f in matches if (f.get("name") or f.get("title")) == TITLE}
        if len(ids) != 1:
            print("WARN: Family ledger not uniquely accessible")
            return {}
        ss = gc.open_by_key(ids.pop())
        result = ss.values_batch_get(
            RANGES, params={"valueRenderOption": "UNFORMATTED_VALUE",
                            "dateTimeRenderOption": "FORMATTED_STRING"}
        )
        return parse_family(result.get("valueRanges", []))
    except Exception as e:
        # Do not expose identifiers, sensitive amounts or API response details.
        print(f"WARN: Family ledger unavailable ({type(e).__name__})")
        return {}
