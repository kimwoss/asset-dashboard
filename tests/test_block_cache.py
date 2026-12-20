from datetime import datetime, timezone
from block_cache import read_block


def test_empty_success_replaces_previous_result():
    fetched, statuses = {}, {}
    result, changed = read_block("liabilities", lambda: [], (), {"liabilities": [1]}, fetched, statuses, datetime.now(timezone.utc), False)
    assert result == [] and changed
    assert statuses["liabilities"]["state"] == "ok"


def test_failure_retains_previous_value_and_time():
    fetched, statuses = {"liabilities": "old"}, {}
    def fail():
        raise TimeoutError("private details must not be published")
    result, changed = read_block("liabilities", fail, (), {"liabilities": [1]}, fetched, statuses, datetime.now(timezone.utc), False)
    assert result == [1] and not changed
    assert fetched["liabilities"] == "old"
    assert statuses["liabilities"]["reason"] == "TimeoutError"


def test_empty_cache_is_reused():
    result, changed = read_block("news", lambda: [1], (), {"news": []}, {}, {}, datetime.now(timezone.utc), True)
    assert result == [] and not changed


def test_live_main_publishes_aggregate_without_logging_value(tmp_path, capsys):
    # Drive the real publication function with synthetic data and no provider or secret access.
    import ast
    import json
    from pathlib import Path
    from types import SimpleNamespace
    from unittest.mock import patch

    source = Path(__file__).resolve().parents[1] / "scripts" / "update_live.py"
    scope = {key: SimpleNamespace() for key in (
        "crypto_util", "sheets_holdings", "sheets_checkpoint", "sheets_fire",
        "sheets_monthly", "sheets_yearly", "sheets_cities", "real_estate",
        "sheets_sim", "sheets_review", "sheets_family",
    )}
    for module, fn in (
        ("sheets_checkpoint", "fetch_checkpoint"), ("sheets_fire", "fetch_fire_summary"),
        ("sheets_monthly", "fetch_monthly"), ("sheets_yearly", "fetch_asset_history"),
        ("sheets_cities", "fetch_cities"), ("real_estate", "fetch_real_estate"),
        ("sheets_sim", "fetch_simulation"), ("sheets_review", "fetch_review"),
        ("sheets_family", "fetch_family"),
    ):
        setattr(scope[module], fn, lambda *a: None)
    holdings = [
        {"owner": "sample", "account": "demo", "value_krw": 987654300},
        {"owner": "sample", "account": "demo", "value_krw": 210},
    ]
    scope["real_estate"].refresh_due = lambda *a: False
    scope["sheets_holdings"].fetch_holdings = lambda: {"holdings": holdings}
    scope["crypto_util"].get_passphrase = lambda: "synthetic"
    scope["crypto_util"].encrypt_file = lambda source, dest, _: dest.write_bytes(b"synthetic")
    family_fixture = {"settings": [[2099]], "sample": 123456789}
    scope.update(
        datetime=datetime, KST=timezone.utc, json=json, os=SimpleNamespace(getenv=lambda *a: ""),
        _US=[], _KR=[], _FX=[], _quotes=lambda *a: {}, _rows=lambda *a: [],
        _load_prev=lambda: ({}, {}), _code_fingerprint=lambda: "test",
        _fresh=lambda *a: True, read_block=lambda key, *a, **kw: (family_fixture if key == "family" else None, True),
        _all_markets_closed=lambda: False, TTL_MIN={}, DATA_DIR=tmp_path,
        fetch_account_performance=lambda _: {},
    )
    function = next(n for n in ast.parse(source.read_text()).body
                    if isinstance(n, ast.FunctionDef) and n.name == "main")
    exec(compile(ast.Module(body=[function], type_ignores=[]), str(source), "exec"), scope)
    with patch.dict("sys.modules", {
        "quotes": SimpleNamespace(_symbols=lambda _: {}, apply_live_prices=lambda fin, **kw: fin),
        "market_quotes": SimpleNamespace(fetch_points=lambda _: {}),
    }):
        scope["main"]()
    payload = json.loads((tmp_path / "live.json").read_text())
    assert payload["financial_total"] == payload["accounts"]["sample|demo"] == 987654510
    assert (tmp_path / "live.enc").exists()
    assert payload["family"] == family_fixture
    logs = capsys.readouterr().out
    assert "9.88억" not in logs and "123456789" not in logs


def test_family_ledger_projection():
    from sheets_family import parse_family

    parents = ["A", "B", "C", "D"]
    settings = [[2027, 40, 10, 20, 20, 4, 50, 200, 90, 0, 10, 0, 70]]
    additional = [[2027, p, 0, 0, 0, 0, 0, 0] for p in ("other A", "other B")]
    reserve = [[2027, p, 70, 0, 0, 70] for p in ("side A", "side B")]
    support = [[2027, p, 90, 0, 20, 70, 0, 0, 0, 0] for p in parents]
    visits = [[2027, p, 4, 0, 1, 1.5, 2, 1, 1, 1, 0, 0, 0, 2.5] for p in ("side A", "side B")]
    health = [[2027, 2028, p, 50, 0, 0, 50, 0, None, "unused"] for p in parents]
    records = [
        ["2027-01-01", "A", "정기지원", "생신", 20],
        ["2027-01-02", "sample", "특별성과급", "성과급", 200],
        ["2027-01-03", "side A", "가족예비비", "가족여행", 20, None, None, "private memo", "private recorder", None, None, None, None, 60],
    ]
    data = parse_family([{"values": v} for v in (settings, support, visits, health, records, [], additional, reserve)])
    assert data["support"][0][5] == 70
    assert data["additional"][0][7] == 0
    assert data["reserve"][0][5] == 70
    assert sum(r[2] for r in data["support"])+sum(r[2]+r[3] for r in data["additional"])+sum(r[2] for r in data["reserve"]) == 500
    assert data["schema"] == 2
    assert data["visits"][0][13] == 2.5
    assert data["visits"][0][5] == 1.5
    assert data["events"]["2027"]["A"]["생신"] == 20
    assert data["bonus"]["2027"]["sample"] == 200
    assert data["record_counts"]["2027"] == 3
    assert data["records"]["2027"][0][0] == "2027-01-03"
    assert data["records"]["2027"][0][7] == 60
    assert "private" not in repr(data["records"])


def test_family_resolves_private_config_without_drive_listing():
    from types import SimpleNamespace
    from sheets_family import _resolve_id

    key = "example_" + "x" * 32
    def fail(*args, **kwargs):
        raise AssertionError("Drive API must not be used when configured")
    mock = SimpleNamespace(
        open_by_key=lambda _: SimpleNamespace(
            worksheet=lambda _: SimpleNamespace(get=lambda _: [[key]])
        ),
        list_spreadsheet_files=fail,
    )
    assert _resolve_id(mock) == key


def test_monthly_balance_rejects_partial_data(monkeypatch):
    from datetime import date
    import pytest
    import sheets_yearly as sheets
    grid = [["", "", "", ""] for _ in range(38)]
    for row, name, value in [(16, "", 110), (17, "회사주식", 30), (20, "A", 400),
                             (23, "B 전세", 100), (25, "", 640), (28, "loan", 40),
                             (37, "", 40), (38, "", 600)]:
        grid[row - 1] = ["", "", name, "test", value]
    monkeypatch.setattr(sheets, "_current", lambda day: (grid, 4, "2026-12"))
    balance = sheets.fetch_balance(date(2026, 12, 20))
    assert balance["monthly_net"] == 600
    assert sum(a["value_krw"] for a in balance["assets"]) == 530
    grid[19][4] = 0
    with pytest.raises(ValueError):
        sheets.fetch_balance(date(2026, 12, 20))
