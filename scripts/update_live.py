# -*- coding: utf-8 -*-
"""실시간 시세 — 10분마다 갱신해 live.enc를 굽는다.

무거운 잡(update_data.py, AI·KB시세·배당·이력)과 분리한 가벼운 잡.
블록마다 수명(TTL_MIN)이 달라 만료된 것만 다시 읽으므로, 주기를 10분으로 당겨도
매 실행 시트 왕복은 T1 두 블록뿐이다.

담는 것: 지수·환율(yfinance) + 계좌 평가액(수량은 시트, 가격은 quotes.py가 직접)
소요: 시트 2~3콜 + yfinance 2콜 ≈ 30초

산출: docs/data/live.json → live.enc (같은 AES-GCM 봉투 = 대시보드가 같은 비밀번호로 해독)
배포: live-data 고아 브랜치에 매번 새 커밋 + force push → 히스토리 1커밋 고정,
      main이 30분마다 더럽혀지지 않는다. 브라우저는 raw.githubusercontent.com에서
      직접 받는다 (CORS 허용 + 5분 캐시 확인 완료).

※ 무료로 실시간 시세를 주는 곳은 없다. 정직하게 적어 둔다.
  · 미국 ETF/주식 : Yahoo 사실상 실시간 → 10분 주기면 화면은 ~10분 이내
  · 국내 ETF(.KS) : Yahoo도 15~20분 지연 → 화면은 ~25~30분
  종전에는 시트 GOOGLEFINANCE(15~20분 지연) + 시트 재계산 시점 불확실 + 30분 주기라
  최대 ~50분 전 값이었다. quotes.py가 가격을 직접 받아 그 사슬을 끊었다.
"""
import hashlib
import json
import os
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.stdout.reconfigure(encoding="utf-8")

import crypto_util
from block_cache import read_block
import news_feed
import sheets_checkpoint
import sheets_holdings
import sheets_fire
import sheets_monthly
import sheets_spending
import sheets_cities
import sheets_officetel
import sheets_sim
import sheets_review
import sheets_family
import sheets_yearly
import sheets_annual
import real_estate
from account_performance import fetch_account_performance

ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = ROOT / "docs" / "data"
KST = timezone(timedelta(hours=9))

# 직전 발행본 — 캐시 재사용의 원본. live-data 브랜치는 public이라 인증 없이 받는다.
PREV_URL = "https://raw.githubusercontent.com/kimwoss/asset-dashboard/live-data/live.enc"

# ── 블록별 수명(TTL) ───────────────────────────────────────────────────────────
# 크론은 */30이지만 GitHub이 실제로 주는 주기는 중앙값 100분이다(실측 2026-07, 기대의 27%).
# 그 100분마다 시트 블록 9개를 전부 다시 읽어봐야 대부분은 같은 값이다 — live/latest를
# 12시간 차이로 비교했을 때 7개(asset_history·cities·liabilities·monthly·review·spending·
# checkpoint)가 완전히 동일했다. 그래서 '얼마나 자주 실제로 바뀌는가'로 수명을 나눈다.
#   0분  = 매 실행 (시세 연동이라 늘 바뀜)
#   그 외 = 그 시간이 지나야 다시 읽는다. 그 전에는 직전 발행본 값을 그대로 싣는다.
# 값이 아니라 '읽기'를 아끼는 것이므로 페이로드는 항상 완전하다.
TTL_MIN = {
    # ── T1 실시간 (목표 ≤5분) — 매 실행 ───────────────────────────────────
    "financial":     0,     # ★주식계좌 원화 평가액
    "real_estate":   60,    # 금 08시 경계·미갱신이면 아래 refresh_due로 재조회
    "checkpoint":    0,     # 셀 1개라 저렴 + 모닝 리포트를 늦추지 않으려고
    # 뉴스는 RSS 6곳을 두드린다. 주기를 5분으로 당기면서 그대로 두면 언론사에 가는 요청이
    # 두 배가 된다 — 기사 갱신 속도로는 10분이면 충분하고, 종전과 같은 부하를 유지한다.
    "news":          10,
    # ── T2 30분 — 사람이 시트를 고치면 그 안에 반영된다 ──────────────────────
    # 종전 180분. 가계부를 고치고 3시간 뒤에야 보이는 건 '실시간 대시보드'가 아니다.
    # 블록마다 시트 읽기 1회라, 30분이면 하루 8블록 × 48회 = 384회 — 분당 60회 한도에
    # 비하면 없는 것과 같다. 방금 고친 걸 당장 보려면 live 워크플로를 fresh 입력으로 돌린다.
    "fire":          0,    # ★종합 목표치. 달성률은 프론트가 순자산으로 재계산
    "simulation":    0,    # 은퇴 지도 — 매 수집 시 갱신
    "spending":      0,    # 가계부
    "annual_flow":   0,    # 연도별 소득·지출
    "asset_history": 0,
    "balance":        0,    # 월별자산과 부채는 한 번에 검증
    "monthly":        0,
    "baselines":     0,    # 전일·전월·전년 기준 — 달 바뀜을 놓치지 않게
    # ── T3 1시간 — 바깥이 하루 몇 번 바뀌는 것 ─────────────────────────────
    "officetel":     60,    # 국토부 실거래 신고. 아래 주석의 API 한도 계산 참고
    # ── T4 3시간 — 사람이 손댈 때만 바뀐다 ────────────────────────────────
    "cities":         30,   # 🌍이주 대시보드 — 원본 수식·현지 물가 변경도 반영
    "review":        15,   # 연간 리뷰
    "family":         15,   # 별도 비공개 양가관리 장부
}
# 등급을 나누는 기준은 '얼마나 자주 바뀌는가'가 아니라 **'얼마나 어긋나도 되는가'**다.
# 부동산 KB시세는 주 1회(금)만 바뀌므로 일별 잡(update.yml)이 맡고 여기엔 없다.
# 값이 아니라 '읽기'를 아끼는 것이라 페이로드는 언제나 완전하다.
#
# officetel 주기의 상한은 국토부 실거래 API다. 이 블록은 실행마다 24콜(2개 지역 × 12개월)을
# 두드린다. 개발계정 한도는 하루 10,000콜.
#   240분(종전) → 하루 144콜 (1.4%)
#    60분(지금) → 하루 576콜 (5.8%)   ← 신고는 수시로 올라오지만 분 단위로 바뀌진 않는다
#     5분(매실행)→ 하루 6,912콜 (69%) ← 다른 잡이 같은 키를 쓰면 한도에 닿는다. 하지 않는다
#
# 2026-10 주기 조정의 원칙 — 이 잡이 도는 asset-dashboard는 공개 레포라 Actions가 무제한이다.
# 그래서 당길 수 있는 건 전부 여기서 당겼다. 비공개 bundang-market-report는 계정 전체가
# 2,000분/월을 나눠 쓰므로 주기를 늘리지 않는다(PLAYBOOK §7).


def _load_prev():
    """직전 live.enc를 받아 (payload, meta) 로. 실패하면 ({}, {}) — 전체 갱신으로 떨어진다.

    복호화 중간산물은 반드시 임시 디렉터리에 둔다. docs/data 안에 두면 일별 잡의
    `git add docs/data`에 평문 금융데이터가 딸려 들어갈 수 있다.
    """
    import tempfile
    import urllib.request
    try:
        raw = urllib.request.urlopen(PREV_URL + "?t=" + str(int(datetime.now().timestamp())),
                                     timeout=30).read()
        with tempfile.TemporaryDirectory() as td:
            enc, out = Path(td) / "prev.enc", Path(td) / "prev.json"
            enc.write_bytes(raw)
            crypto_util.decrypt_file(enc, out, crypto_util.get_passphrase())
            prev = json.loads(out.read_text(encoding="utf-8"))
        return prev, (prev.get("_fetched") or {})
    except Exception as e:  # noqa: BLE001
        print(f"WARN: 직전 live.enc 불러오기 실패 ({type(e).__name__}: {e}) — 전체 갱신")
        return {}, {}


def _delta_baselines(today, asset_history=None) -> dict:
    """KPI 전일·전월·전년 기준값 {prev_day, prev_month, prev_year}.

    일별 잡(update_data)의 함수를 그대로 빌려 쓴다 — 같은 숫자를 두 벌로 계산하면
    언젠가 어긋난다. history.csv는 레포에 암호화본만 있으니 임시로 풀어서 넘긴다.
    """
    import tempfile
    import update_data as ud

    hist_enc = DATA_DIR / "history.enc"
    with tempfile.TemporaryDirectory() as td:
        hist = Path(td) / "history.csv"
        if hist_enc.exists():
            try:
                crypto_util.decrypt_file(hist_enc, hist, crypto_util.get_passphrase())
            except Exception as e:  # noqa: BLE001 — 이력 없이도 시트 소계로 낼 수 있다
                print(f"WARN: history 복호화 실패 ({type(e).__name__}: {e}) — 시트 소계로 대체")
        pm = ud.prev_month_baseline(today, hist)
        pd_ = ud.prev_day_baseline(today, hist)

    py = {}
    ah = asset_history or sheets_yearly.fetch_asset_history(today) or {}
    tot = ah.get("totals") or {}
    if tot.get("net", {}).get("y1"):
        py = {"key": ah.get("prev_year") or str(today.year - 1),
              "gross_krw": tot.get("gross", {}).get("y1", 0),
              "debt_krw": tot.get("debt", {}).get("y1", 0),
              "net_krw": tot["net"]["y1"]}
    out = {k: v for k, v in
           (("prev_day", pd_), ("prev_month", pm), ("prev_year", py)) if v}
    if out:
        print("OK: KPI 기준 — " + " · ".join(
            f"{k.replace('prev_', '')} {v.get('key')}" for k, v in out.items()))
    return out


def _code_fingerprint() -> str:
    """시트 파싱 코드의 지문 — 코드가 바뀌면 TTL이 남아 있어도 블록을 다시 읽는다.

    캐시 키가 '시각'뿐이라, 파싱 로직을 고쳐도 최대 TTL(3시간)까지 옛 로직의 결과가
    live.enc에 그대로 실려 나갔다. 2026-08-09: '기타' 제외 수정을 배포하고 일별 잡까지
    돌려 latest.enc는 바로잡혔는데, applyLive가 옛 spending으로 덮어써 화면은 계속
    틀린 값을 보여줬다. 스냅샷은 맞고 라이브만 틀리니 원인을 짚기도 어려웠다.
    """
    h = hashlib.sha1()
    here = Path(__file__).parent
    # sheets_* 외에 molit_deals도 넣는다 — officetel 블록의 실거래 부분이 여기서 나오므로
    # 이 파일만 고치면 지문이 그대로라 최대 4시간 동안 옛 결과가 계속 실려 나간다.
    for f in sorted([*here.glob("sheets_*.py"), *[here / name for name in ("molit_deals.py", "real_estate.py", "kb_api.py", "market_quotes.py", "quotes.py")]]):
        if f.exists():
            h.update(f.read_bytes())
    return h.hexdigest()[:12]


def _fresh(key: str, meta: dict, now: datetime) -> bool:
    """이 블록을 지금 다시 읽어야 하나? (수명 만료 또는 직전 값 없음)"""
    ttl = TTL_MIN.get(key, 0)
    if ttl <= 0:
        return True
    stamp = meta.get(key)
    if not stamp:
        return True
    try:
        age = (now - datetime.fromisoformat(stamp)).total_seconds() / 60
    except ValueError:
        return True
    return age >= ttl

# 체크포인트 탭 시세. (심볼, 표시명, 단위, 배수)
#   배수: yfinance 원값 보정 — JPYKRW=X는 1엔당 원화(≈9.1)라 100엔 기준으로 환산
_US = [
    ("^GSPC", "S&P500", "pt", 1),
    ("^NDX", "NASDAQ100", "pt", 1),
    ("SCHD", "SCHD", "$", 1),
]
_KR = [
    # ^KS200 지수는 넣지 않는다 — 보유 중인 RISE200이 같은 지수를 추종해 중복이고,
    # yfinance의 ^KS200 종가는 ETF보다 며칠씩 밀려 '1일'이 서로 다른 날을 비교했다.
    ("360750.KS", "TIGER 미국S&P500", "₩", 1),
    ("379810.KS", "KODEX 미국나스닥100", "₩", 1),
    ("435420.KS", "TIGER 미국나스닥100채권혼합50", "₩", 1),
    ("458730.KS", "TIGER 미국배당다우존스", "₩", 1),
    ("148020.KS", "RISE200", "₩", 1),
    ("161510.KS", "PLUS 고배당주", "₩", 1),
]
_FX = [
    ("KRW=X", "원/달러", "₩", 1),
    ("JPYKRW=X", "원/엔(100엔)", "₩", 100),
]

# 수익률 구간 (키, 일수) — 증권사 시세 화면과 같은 기준
_HORIZONS = (("d1", 1), ("w1", 7), ("m1", 30), ("y1", 365))


# 시세표와 보유 평가액이 같은 규칙으로 빈 종가를 채우도록 한 곳(quotes)에 둔다
from quotes import fill_missing_closes as _fill_missing_closes  # noqa: E402


def _all_markets_closed() -> bool:
    """국내·미국·외환이 모두 닫혀 있으면 True. 하나라도 열려 있으면 False."""
    try:
        import quotes
        return not any(quotes._is_open(m) for m in ("KRX", "US", "FX"))
    except Exception:  # noqa: BLE001 — 판단 못 하면 '열려 있다'고 본다(과한 단정 금지)
        return False


def _quotes(symbols, points=None):
    """{symbol: {price, asof, d1, w1, m1, y1}} — 각 기준일 '이전 마지막 거래일' 종가 대비 %.

    2년치를 한 번에 받는다 (yfinance 1콜). period='1y'로 받으면 가장 이른 행이
    365일에 살짝 못 미쳐 1년 수익률이 통째로 비는 종목이 생긴다.
    """
    import pandas as pd
    import yfinance as yf
    out = {}
    try:
        full = yf.download(symbols, period="2y", auto_adjust=False, progress=False, threads=False)
        # 주말 행은 버린다 — 야후는 환율(KRW=X)에 토·일 행을 만든다. 실제로 거래된 날이
        # 아닌데 값이 흔들려, 장이 닫힌 주말에도 시세표와 환율이 계속 바뀌어 보였다.
        full = full[[d.weekday() < 5 for d in pd.DatetimeIndex(full.index)]]
        df = full["Close"]
        # 그날 거래가 있었나 — 거래량(수정주가 영향 없음) 또는 시가. 환율은 거래량이 늘 0이다.
        traded = (full["Volume"].fillna(0) > 0) | full["Open"].notna()
    except Exception as e:  # noqa: BLE001
        print(f"WARN: 시세 조회 실패 ({e})")
        df, traded = pd.DataFrame(), pd.DataFrame()
    for s in symbols:
        try:
            col = df[s] if isinstance(df, pd.DataFrame) and s in df else df if isinstance(df, pd.Series) else pd.Series(dtype=float)
            trd = traded[s] if isinstance(traded, pd.DataFrame) and s in traded else traded if isinstance(traded, pd.Series) else pd.Series(dtype=bool)
            col, filled = _fill_missing_closes(s, col, trd) if len(col) else (col, [])
            ser = col.dropna()
            point = (points or {}).get(s) or {}
            if ser.empty and not point:
                print(f"WARN: {s} 시세 없음")
                continue
            price = point.get("price") or float(ser.iloc[-1])
            last_dt = pd.Timestamp(point["asof"]) if point.get("asof") else ser.index[-1]
            q = {"price": price, "asof": last_dt.strftime("%Y-%m-%d")}
            q.update({key: point.get(key) for key in ("price_at", "price_kind", "quote_state", "source")})
            if not point:
                import quotes
                q.update(price_kind="close", source="Yahoo Finance", quote_state="awaiting" if quotes._is_open(quotes._market(s)) else "ok")
            if not point and q["asof"] in filled:
                q["filled"] = True     # 공식 종가가 아니라 5분봉 마지막 값 — 화면에 밝힌다
            for key, days in _HORIZONS:
                # 기준일 이전(포함) 마지막 거래일 — 주말·휴장 자동 처리
                prior = ser[[d.date() <= (last_dt - pd.Timedelta(days=days)).date() for d in ser.index]]
                base = float(prior.iloc[-1]) if len(prior) else None
                q[key] = round((price - base) / base * 100, 2) if base else None
            out[s] = q
        except Exception as e:  # noqa: BLE001
            print(f"WARN: {s} 처리 실패 ({e})")
    return out


def _rows(spec, q, latest=None):
    """(심볼,이름,단위,배수) 명세 + 시세 → 대시보드 행.

    stale: 이 종목의 종가 날짜가 다른 종목보다 뒤처짐 — 그러면 '1일'이 서로 다른 날을
    비교하게 된다. 실제로 ^KS200 지수가 ETF보다 며칠 밀려, 지수 +2.3% / ETF −6.8%로
    보이는 일이 있었다. 숨기지 말고 기준일을 밝힌다.
    """
    rows = []
    for sym, name, unit, mul in spec:
        if sym not in q:
            continue
        v = q[sym]
        rows.append({
            "name": name, "unit": unit, "price": v["price"] * mul, "asof": v["asof"],
            "stale": bool(latest and v["asof"] < latest),
            "filled": bool(v.get("filled")),
            **{key: v.get(key) for key in ("price_at", "price_kind", "quote_state", "source")},
            **{k: v[k] for k, _ in _HORIZONS},
            "change_pct": v["d1"],  # 구버전 렌더러 호환
        })
    return rows


def main():
    now = datetime.now(KST)

    # 2) 금융자산 상세 (★주식계좌) — 계좌 평가액·투자 포트폴리오·자산현황 '주식'이
    #    모두 이 '한 번의 읽기'에서 나온다.
    #    예전엔 여기서 배당 제외로 한 번, 아래 5)에서 배당 포함으로 또 한 번 읽었다.
    #    GOOGLEFINANCE는 읽을 때마다 값이 미세하게 달라지고, 둘 중 하나만 실패하면
    #    자산현황(스냅샷 유지)과 투자 포트폴리오(스케일 폴백)의 금액이 어긋났다.
    try:
        financial = sheets_holdings.fetch_holdings()          # 배당 포함
    except Exception as e:  # noqa: BLE001 — 시세·나머지 블록은 계속 나가야 한다
        print(f"WARN: 금융자산 상세 조회 실패 ({type(e).__name__}: {e})")
        financial = None
    fin = financial or {}
    # External quotes are for the market briefing only.
    from market_quotes import fetch_points
    table_symbols = [s for s, _, _, _ in _US + _KR + _FX]
    points = fetch_points(sorted(set(table_symbols)))
    q = _quotes(table_symbols, points)
    latest = lambda spec: max((q[s]["asof"] for s, _, _, _ in spec if s in q), default=None)
    us, kr = _rows(_US, q, latest(_US)), _rows(_KR, q, latest(_KR))
    fx = [{**r, "rate": r["price"]} for r in _rows(_FX, q, latest(_FX))]
    if financial:
        fin["valuation_source"] = "sheet"
        fin["sheet_read_at"] = now.isoformat()
        try:
            fin["account_performance"] = fetch_account_performance(fin)
        except Exception as error:
            print(f"WARN: account market moves unavailable ({type(error).__name__})")
    if not us and not fx and not fin.get("holdings"):
        raise SystemExit("실시간 데이터가 하나도 없음 — 중단 (빈 live.enc 방지)")

    # 4) 직전 발행본 — 수명이 남은 블록은 여기서 그대로 가져다 쓴다.
    prev, meta = _load_prev()
    meta = dict(meta)
    meta["market"] = now.isoformat()
    # 시트를 방금 고쳤을 때 캐시를 건너뛰는 문 — 워크플로 입력 FRESH_BLOCKS로 받는다.
    # 코드 지문(_code)은 파싱 코드가 바뀔 때만 열리는데, 값만 바뀐 경우엔 안 열려서
    # 수명이 끝날 때까지(최대 4시간) 옛 값이 실려 나갔다. 'all' 또는 블록 이름 목록.
    fresh = {b.strip() for b in (os.getenv("FRESH_BLOCKS") or "").split(",") if b.strip()}
    if fresh:
        if "all" in fresh:
            print("INFO: FRESH_BLOCKS=all — 모든 시트 블록을 다시 읽습니다")
            meta = {}
        else:
            hit = fresh & set(meta)
            print(f"INFO: FRESH_BLOCKS={sorted(fresh)} — 해당 블록을 다시 읽습니다"
                  + (f" (수명 무시: {sorted(hit)})" if hit else ""))
            for b in fresh:
                meta.pop(b, None)

    code = _code_fingerprint()
    if prev and str(prev.get("updated_at", ""))[:4] != str(now.year):
        # A December cache is not a source for January cards or date-dependent blocks.
        meta = {}
        prev = {k: prev[k] for k in ("real_estate", "cities") if k in prev}
    if prev and prev.get("_code") != code:
        print(f"INFO: 시트 파싱 코드가 바뀌었습니다({prev.get('_code')} -> {code}) "
              f"— 수명이 남은 블록도 전부 다시 읽습니다")
        meta = {}
    reused, refetched = [], []

    statuses = {}
    statuses["market"] = {"state": "ok", "attempted_at": now.isoformat()}

    def _block(key, fn, *a):
        read_at = datetime.now(KST) if key == "real_estate" else now
        reuse = not _fresh(key, meta, now)
        if key == "real_estate":
            reuse = not real_estate.refresh_due(prev.get(key), meta.get(key), read_at)
        value, changed = read_block(key, fn, a, prev, meta, statuses, read_at,
                                    reuse=reuse)
        (refetched if changed else reused).append(key)
        return value

    # 오늘의 체크포인트(인사말·날씨·운세) — 셀 1개 읽기라 매 실행 확인한다.
    # 모닝 리포트가 이른 아침(≈06:00) 시트에 올리면 무거운 일별 잡(07:30)을 기다리지 않고
    # 이 잡이 먼저 웹에 반영한다.
    checkpoint = _block("checkpoint", sheets_checkpoint.fetch_checkpoint, now.date()) or {}

    # 5) 시트 파생 블록 — 수명(TTL_MIN)이 만료된 것만 새로 읽는다.
    #    정적 사이트라 브라우저가 시트를 직접 못 읽으니 서버(이 잡)가 대신 읽어 발행한다.
    #    financial은 2)에서 이미 읽었다(TTL 0 = 매 실행이라 어차피 지금 읽을 차례다).
    #    여기서 또 읽으면 GOOGLEFINANCE가 호출마다 값을 미세하게 달리 주기 때문에
    #    accounts(2번 결과)와 financial(5번 결과)이 어긋난다 — 그 한 번을 그대로 쓴다.
    financial_read_ok = bool(financial)
    if financial:
        meta["financial"] = now.isoformat()
        refetched.append("financial")
    else:
        financial = prev.get("financial")   # 읽기 실패 → 직전 발행본 유지
    if financial_read_ok and os.getenv("SYNC_CURRENT_ACCOUNTS") == "1" and os.getenv("GITHUB_REF") == "refs/heads/main":
        sheets_monthly.write_current_month(financial["holdings"], now.date(), changes_only=True)
    fire          = _block("fire", sheets_fire.fetch_fire_summary)
    monthly       = _block("monthly", sheets_monthly.fetch_monthly, now.date())
    asset_history = _block("asset_history", sheets_yearly.fetch_asset_history, now.date())
    balance = _block("balance", lambda d: sheets_yearly.fetch_balance(d), now.date())
    liabilities = balance["liabilities"] if balance else None
    accounts = {}
    if financial:
        for h in financial.get("holdings", []):
            key = f"{h['owner']}|{h['account']}"
            accounts[key] = accounts.get(key, 0) + h["value_krw"]
    if balance and financial_read_ok and statuses["balance"]["state"] == "ok":
        matched = sum(accounts.values()) == balance["monthly_accounts"]
        print("::notice title=Sheet reconciliation::" + ("Matched" if matched else "Account and monthly totals differ"))
    else:
        print("::warning title=Sheet reconciliation::Current balances could not be verified")
    cities        = _block("cities", sheets_cities.fetch_cities, now.date())
    realestate    = _block("real_estate", real_estate.fetch_real_estate, prev.get("real_estate"))
    officetel     = _block("officetel", lambda _d: sheets_officetel.fetch_officetel(), now.date())
    # 관심 뉴스 — TTL을 탄다(위 TTL_MIN 주석). 실패하면 직전 값을 유지해 빈 칸이 뜨지 않는다.
    news          = _block("news", lambda: news_feed.fetch_news()) or []
    annual_flow   = _block("annual_flow", lambda _d: sheets_annual.fetch_annual_flow(), now.date())
    simulation    = _block("simulation", sheets_sim.fetch_simulation)
    review        = _block("review", sheets_review.fetch_review)
    family        = _block("family", sheets_family.fetch_family)

    # 생활비 = 가계부(시각화) + 은퇴 계획(참조.연간 생활비). 한 블록으로 묶어 수명을 함께 관리한다.
    spending = _block("spending", lambda d: {
        **(sheets_spending.fetch_spending(d) or {}),
        **({"retire": r} if (r := sheets_spending.fetch_retirement_expense(d)) else {}),
    }, now.date())

    # KPI 델타의 기준(전일·전월·전년) — 종전엔 일별 잡만 만들어 하루 한 번(07:30)에야 바뀌었다.
    # 달이 바뀐 8/1 아침에 '전월'이 아직 6월을 가리키는 문제가 여기서 나왔다(일별 잡 전이라
    # 어제 발행본이 그대로 살아 있어서). 30분 잡이 같이 계산해 달이 바뀌면 곧바로 따라간다.
    # 근거는 일별 잡과 완전히 같은 함수를 쓴다 — 두 벌로 갈라져 어긋나는 일을 만들지 않는다.
    baselines = _block("baselines", lambda d: _delta_baselines(d, asset_history), now.date()) or {}

    statuses["financial"] = {"state": "ok" if financial_read_ok else "error", "attempted_at": now.isoformat()}
    meta["market"] = datetime.now(KST).isoformat()
    published = datetime.now(KST)
    live = {
        "updated_at": published.strftime("%Y-%m-%d %H:%M KST"),
        "updated_iso": published.isoformat(),
        "us": us,
        "kr": kr,
        "fx": fx,
        "fx_usdkrw": round(fin.get("fx") or (fx[0]["rate"] if fx else 0), 2),
        # 전 시장이 닫혀 있나 — 화면이 "실시간"이라고 말하면서 값이 안 변하면
        # 고장처럼 보인다. 닫혔으면 닫혔다고 쓰기 위한 플래그.
        "market_closed": _all_markets_closed(),
        "market": {"pending": sum(p.get("quote_state") == "awaiting" for p in q.values()),
                   "delayed": sum(p.get("quote_state") == "delayed" for p in points.values())},
        "accounts": accounts,
        "financial_total": sum(accounts.values()),
        "news": news,
        "checkpoint": checkpoint or None,
        # 시트 파생 블록. 새로 읽었거나(만료) 직전 발행본에서 물려받은 값. None이면 프론트가
        # 일별 스냅샷을 쓴다 — 이제는 읽기에 실패해도 직전 값이 있으면 None으로 떨어지지 않는다.
        "financial": financial or None,
        "fire": fire or None,
        "monthly": monthly or None,
        "asset_history": asset_history or None,
        "balance": balance,
        "liabilities": liabilities,
        "spending": spending or None,
        "annual_flow": annual_flow or None,
        "cities": cities or None,
        "real_estate": realestate,
        "officetel": officetel or None,
        "simulation": simulation or None,
        "review": review or None,
        "family": family or None,
        # KPI 델타 기준 — 일별 스냅샷에만 있어 하루 한 번 바뀌던 것을 30분 잡으로 옮겼다
        # 블록을 제 이름으로도 싣는다 — _block은 수명이 남으면 prev.get("baselines")를
        # 물려주는데, 결과를 prev_* 세 키로 흩어 담기만 하면 물려받을 원본이 없어
        # 만료된 실행에서만 값이 서고 나머지는 전부 null이 된다. 그때마다 프론트가
        # live 기준값과 일별 스냅샷 기준값 사이를 오가서 증감률이 하루에도 몇 번씩
        # 튀었다 (2026-08-02 확인). 아래 prev_*는 프론트 호환용 평면 표기.
        "baselines": baselines or None,
        "prev_day": baselines.get("prev_day") or None,
        "prev_month": baselines.get("prev_month") or None,
        "prev_year": baselines.get("prev_year") or None,
        # 블록별 마지막 '실제 조회' 시각 — 다음 실행이 수명을 재는 기준이자, 화면에 신선도를 밝히는 근거
        "_fetched": meta,
        "_status": statuses,
        # 이 페이로드를 만든 파싱 코드의 지문 — 다음 실행이 캐시 무효화 판단에 쓴다
        "_code": code,
    }
    # 자기점검 — _block(key)로 읽은 것은 반드시 payload[key]로도 실려야 다음 실행이
    # 수명 안에서 물려받는다. 이름이 어긋나면 만료된 실행에서만 값이 서고 나머지는
    # 조용히 비어, 화면이 두 기준값 사이를 오간다. 조용히 틀리느니 시끄럽게 막는다.
    orphan = [k for k in TTL_MIN if TTL_MIN[k] > 0 and k not in live]
    if orphan:
        raise SystemExit(f"ERROR: 블록 {orphan} 이 payload에 없음 — "
                         f"캐시가 물려받을 원본이 없어진다. 같은 이름으로 실어야 한다.")

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    (DATA_DIR / "live.json").write_text(
        json.dumps(live, ensure_ascii=False, indent=1), encoding="utf-8")
    crypto_util.encrypt_file(DATA_DIR / "live.json", DATA_DIR / "live.enc",
                             crypto_util.get_passphrase())
    cp_label = checkpoint.get("date_label", "없음") if checkpoint else "없음"
    sheet_ok = sum(1 for x in (financial, fire, monthly, asset_history, liabilities,
                               spending, cities, officetel, simulation, review, family) if x)
    print(f"OK: live.enc — 미국 {len(us)}건 · 국내 {len(kr)}건 · 환율 {len(fx)}건 · "
          f"계좌 {len(accounts)}개 · 뉴스 {len(news)}건 · "
          f"체크포인트 {cp_label} · 시트블록 {sheet_ok}/11 ({now:%H:%M} KST)")
    print(f"    조회 {len(refetched)}건 {refetched} · 재사용 {len(reused)}건 {reused}")


if __name__ == "__main__":
    main()

