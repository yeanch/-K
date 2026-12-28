"""
裸K交易系統 v2.1 PWA + TradingView 盤後自動選股工具
FastAPI 輕量後端：
- 直接託管同目錄的 index.html
- POST /api/screener：TradingView Scanner API（優先）+ yfinance 備援
- POST /api/quotes：批次抓取美股／台股最新收盤價與漲跌幅
- GET /api/health：供前端偵測是否為本機後端模式或靜態離線模式
"""

from __future__ import annotations

import datetime as dt
import math
import re
from pathlib import Path
from typing import Any, Literal

import requests
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, Field

# Optional support if tradingview-screener package is installed locally
try:
    import tradingview_screener  # type: ignore  # noqa: F401
    HAS_TV_PACKAGE = True
except Exception:
    HAS_TV_PACKAGE = False

BASE_DIR = Path(__file__).resolve().parent
INDEX_FILE = BASE_DIR / "index.html"

TV_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/128.0.0.0 Safari/537.36"
    ),
    "Content-Type": "application/json",
    "Origin": "https://www.tradingview.com",
    "Referer": "https://www.tradingview.com/",
}

SEMI_MEMORY_KEYWORDS = (
    "semiconductor",
    "memory",
    "dram",
    "nand",
    "sandisk",
    "micron",
    "hynix",
    "半導體",
    "記憶體",
    "南亞科",
    "華邦電",
    "旺宏",
    "群聯",
    "威剛",
    "創見",
    "晶豪科",
    "十銓",
    "宇瞻",
)

SEMI_MEMORY_EXTRA_TICKERS = {
    "MU", "SNDK", "SKHY", "WDC", "STX",
    "2408", "2344", "2337", "8299", "3260", "4967", "5289", "3006", "2451",
}

# Representative high-liquidity baskets for yfinance fallback when TradingView is unreachable
YF_FALLBACK_US = [
    "AAPL", "MSFT", "GOOGL", "AMZN", "META", "NVDA", "AVGO", "TSLA", "ORCL", "CRM",
    "AMD", "NFLX", "COST", "WMT", "JPM", "BAC", "GS", "V", "MA", "UNH",
    "LLY", "JNJ", "XOM", "CVX", "CAT", "GE", "ETN", "VRT", "PLTR", "APP",
    "ANET", "PANW", "CRWD", "NOW", "IBM", "UBER", "SPOT", "BKNG", "HD", "LOW",
]

YF_FALLBACK_TW = [
    "2330", "2317", "2454", "2308", "2382", "2881", "2882", "2412", "3711", "2891",
    "2303", "3231", "2357", "2345", "3008", "3034", "2603", "2609", "2615", "2002",
    "1216", "2207", "2912", "2379", "2395", "3661", "3017", "2360", "2383", "6669",
    "2327", "2301", "2376", "2356", "2408", "2344", "6488", "5274", "3293", "8299",
]

app = FastAPI(title="裸K交易系統 v2.1 + TradingView 選股後端", version="2.1.0")

app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


class ScreenerRequest(BaseModel):
    market: Literal["US", "TW"] = "US"
    mode: Literal["mode_a", "mode_b"] = "mode_a"
    min_market_cap_yi: float = Field(default=100.0, ge=0)
    min_volume: float = Field(
        default=500000.0,
        ge=0,
        description="US: 股數 (shares); TW: 張數 (lots, 1張 = 1,000股)",
    )
    min_turnover: float = Field(
        default=0.0,
        ge=0,
        description="日成交金額門檻；US: 百萬美元 (M USD); TW: 億台幣 (億 TWD)",
    )
    min_rel_vol: float = Field(default=1.2, ge=0)
    enable_bias_filter: bool = True
    max_bias_pct: float = Field(default=15.0, ge=0, le=200)
    exclude_semi_memory: bool = False
    exclude_symbols: list[str] = Field(default_factory=lambda: ["MU", "SNDK", "SKHY"])
    limit: int = Field(default=120, ge=1, le=300)


class QuoteItem(BaseModel):
    market: Literal["US", "TW"] = "US"
    symbol: str


class QuotesRequest(BaseModel):
    items: list[QuoteItem] | None = None
    market: Literal["US", "TW"] | None = None
    symbols: list[str] | None = None


def _clean_float(val: Any) -> float | None:
    if val is None:
        return None
    try:
        f = float(val)
        if math.isnan(f) or math.isinf(f):
            return None
        return f
    except (TypeError, ValueError):
        return None


def _normalize_symbol(raw: str, market: str) -> str:
    s = (raw or "").strip().upper()
    if ":" in s:
        s = s.split(":", 1)[1]
    if market == "TW":
        s = re.sub(r"\.(TW|TWO)$", "", s)
    return s


def _is_semi_or_memory(symbol: str, name: str, industry: str, sector: str) -> bool:
    sym_upper = symbol.upper()
    if sym_upper in SEMI_MEMORY_EXTRA_TICKERS:
        return True
    blob = f"{name} {industry} {sector}".lower()
    return any(kw in blob for kw in SEMI_MEMORY_KEYWORDS)


def _tv_chart_url(tv_symbol: str) -> str:
    return f"https://www.tradingview.com/chart/?symbol={tv_symbol}"


def _run_tv_screener(req: ScreenerRequest) -> dict[str, Any]:
    is_tw = req.market == "TW"
    tv_market = "taiwan" if is_tw else "america"
    currency = "TWD" if is_tw else "USD"
    min_mcap_raw = req.min_market_cap_yi * 1e8
    # TW volume input is in 張 (lots); TradingView Taiwan volume field is in 股 (shares)
    min_vol_shares = req.min_volume * 1000.0 if is_tw else req.min_volume

    exchanges = ["TWSE", "TPEX"] if is_tw else ["NASDAQ", "NYSE", "AMEX"]
    types_allowed = ["stock"] if is_tw else ["stock", "dr"]

    filters: list[dict[str, Any]] = [
        {"left": "exchange", "operation": "in_range", "right": exchanges},
        {"left": "type", "operation": "in_range", "right": types_allowed},
        {"left": "market_cap_basic", "operation": "egreater", "right": min_mcap_raw},
        {"left": "volume", "operation": "egreater", "right": min_vol_shares},
        {"left": "relative_volume_10d_calc", "operation": "egreater", "right": req.min_rel_vol},
        {"left": "close", "operation": "greater", "right": 0},
    ]

    if req.mode == "mode_a":
        filters.append({"left": "close", "operation": "greater", "right": "SMA20|1W"})

    columns = [
        "name",
        "description",
        "close",
        "change",
        "volume",
        "market_cap_basic",
        "SMA20|1W",
        "SMA5",
        "SMA20",
        "SMA60",
        "relative_volume_10d_calc",
        "industry",
        "sector",
        "exchange",
        "type",
        "subtype",
        "currency",
    ]

    payload: dict[str, Any] = {
        "columns": columns,
        "filter": filters,
        "sort": {"sortBy": "relative_volume_10d_calc", "sortOrder": "desc"},
        "range": [0, 800],
    }
    if is_tw:
        payload["options"] = {"lang": "zh_TW"}

    url = f"https://scanner.tradingview.com/{tv_market}/scan"
    resp = requests.post(url, json=payload, headers=TV_HEADERS, timeout=18)
    resp.raise_for_status()
    raw_json = resp.json()
    raw_rows = raw_json.get("data", [])

    manual_excludes = {
        _normalize_symbol(s, req.market)
        for s in req.exclude_symbols
        if (s or "").strip()
    }

    results: list[dict[str, Any]] = []
    seen_symbols: set[str] = set()

    for row in raw_rows:
        tv_sym = row.get("s", "")
        d = row.get("d", [])
        if len(d) < len(columns):
            continue

        (
            sym, desc, close, change, volume, mcap,
            sma20_w, sma5, sma20, sma60, rel_vol,
            industry, sector, exchange, sym_type, subtype, row_curr,
        ) = d

        sym_str = str(sym or "").strip().upper()
        if not sym_str or sym_str in seen_symbols:
            continue

        # Exclude preferred shares / ETFs / non-common oddities
        sub_str = str(subtype or "").lower()
        if sub_str in ("preferred", "etf", "closed-end", "fund", "trust"):
            continue

        # Manual exclude list
        if sym_str in manual_excludes:
            continue

        desc_str = str(desc or sym_str)
        ind_str = str(industry or "-")
        sec_str = str(sector or "-")

        if req.exclude_semi_memory and _is_semi_or_memory(sym_str, desc_str, ind_str, sec_str):
            continue

        close_f = _clean_float(close)
        mcap_f = _clean_float(mcap)
        vol_f = _clean_float(volume)
        rel_vol_f = _clean_float(rel_vol)
        sma20w_f = _clean_float(sma20_w)
        sma5_f = _clean_float(sma5)
        sma20_f = _clean_float(sma20)
        sma60_f = _clean_float(sma60)
        chg_f = _clean_float(change)

        if close_f is None or close_f <= 0:
            continue

        bias_20w = None
        if sma20w_f is not None and sma20w_f > 0:
            bias_20w = ((close_f - sma20w_f) / sma20w_f) * 100.0

        signals: list[str] = []

        if req.mode == "mode_a":
            if sma20w_f is None or sma20w_f <= 0 or close_f <= sma20w_f:
                continue
            if req.enable_bias_filter and bias_20w is not None and bias_20w > req.max_bias_pct:
                continue
            signals.append("站上20W")
            if rel_vol_f is not None and rel_vol_f >= req.min_rel_vol:
                signals.append("放量")
        else:
            # Mode B: Below 20W SMA (or 60D SMA), AND above 5D or 20D SMA, AND volume expansion
            below_long = (
                (sma20w_f is not None and sma20w_f > 0 and close_f < sma20w_f)
                or (sma60_f is not None and sma60_f > 0 and close_f < sma60_f)
            )
            above_short = (
                (sma5_f is not None and sma5_f > 0 and close_f > sma5_f)
                or (sma20_f is not None and sma20_f > 0 and close_f > sma20_f)
            )
            if not (below_long and above_short):
                continue
            if sma20w_f is not None and close_f < sma20w_f:
                signals.append("低於20W")
            elif sma60_f is not None and close_f < sma60_f:
                signals.append("低於60D")
            if sma20_f is not None and close_f > sma20_f:
                signals.append("站上20D")
            elif sma5_f is not None and close_f > sma5_f:
                signals.append("站上5D")

        seen_symbols.add(sym_str)
        tv_full = tv_sym if ":" in tv_sym else f"{exchange}:{sym_str}"
        mcap_yi = round(mcap_f / 1e8, 2) if mcap_f is not None else None
        vol_shares = int(round(vol_f)) if vol_f is not None else 0
        vol_lots = round(vol_shares / 1000.0, 1) if is_tw else None
        turnover_raw = close_f * vol_shares
        turnover_val = round(turnover_raw / (1e8 if is_tw else 1e6), 2)
        if req.min_turnover > 0 and turnover_val < req.min_turnover:
            continue

        results.append({
            "symbol": sym_str,
            "tv_symbol": tv_full,
            "name": desc_str,
            "industry": ind_str,
            "sector": sec_str,
            "exchange": str(exchange or ""),
            "close": round(close_f, 2),
            "change_pct": round(chg_f, 2) if chg_f is not None else 0.0,
            "rel_vol": round(rel_vol_f, 2) if rel_vol_f is not None else 0.0,
            "volume_shares": vol_shares,
            "volume_lots": vol_lots,
            "volume_unit": "張" if is_tw else "股",
            "turnover_val": turnover_val,
            "turnover_unit": "億 TWD" if is_tw else "M USD",
            "market_cap": mcap_f,
            "market_cap_yi": mcap_yi,
            "currency": str(row_curr or currency),
            "sma20_w": round(sma20w_f, 2) if sma20w_f is not None else None,
            "bias_20w_pct": round(bias_20w, 2) if bias_20w is not None else None,
            "signals": signals,
            "tv_url": _tv_chart_url(tv_full),
        })

    results.sort(key=lambda x: (x["rel_vol"] or 0.0), reverse=True)
    truncated = results[: req.limit]

    return {
        "ok": True,
        "source": "tradingview",
        "source_label": "TradingView 即時盤後掃描",
        "source_note": (
            f"資料來源：TradingView Scanner API（{tv_market}）｜"
            f"幣別：{currency}｜成交量單位：{'張 (1張=1,000股)' if is_tw else '股 (shares)'}"
        ),
        "market": req.market,
        "mode": req.mode,
        "currency": currency,
        "volume_unit": "張" if is_tw else "股",
        "total_matched": len(results),
        "returned": len(truncated),
        "updated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "results": truncated,
    }


def _run_yfinance_screener_fallback(req: ScreenerRequest, reason: str) -> dict[str, Any]:
    import yfinance as yf

    is_tw = req.market == "TW"
    currency = "TWD" if is_tw else "USD"
    min_mcap_raw = req.min_market_cap_yi * 1e8
    min_vol_shares = req.min_volume * 1000.0 if is_tw else req.min_volume
    manual_excludes = {
        _normalize_symbol(s, req.market)
        for s in req.exclude_symbols
        if (s or "").strip()
    }

    universe = YF_FALLBACK_TW if is_tw else YF_FALLBACK_US
    yf_tickers = [f"{s}.TW" if is_tw else s for s in universe if s not in manual_excludes]

    hist = yf.download(
        tickers=yf_tickers,
        period="9mo",
        interval="1d",
        group_by="ticker",
        auto_adjust=False,
        progress=False,
        threads=True,
    )

    results: list[dict[str, Any]] = []
    for sym_raw in universe:
        if sym_raw in manual_excludes:
            continue
        yf_sym = f"{sym_raw}.TW" if is_tw else sym_raw
        try:
            df = hist[yf_sym].dropna(subset=["Close", "Volume"]) if len(yf_tickers) > 1 else hist.dropna(subset=["Close", "Volume"])
        except Exception:
            continue
        if len(df) < 65:
            continue

        close_s = df["Close"].astype(float)
        vol_s = df["Volume"].astype(float)
        close_f = float(close_s.iloc[-1])
        prev_close = float(close_s.iloc[-2]) if len(close_s) >= 2 else close_f
        chg_f = ((close_f - prev_close) / prev_close * 100.0) if prev_close > 0 else 0.0
        vol_f = float(vol_s.iloc[-1])
        avg_vol_10 = float(vol_s.iloc[-11:-1].mean()) if len(vol_s) >= 11 else float(vol_s.mean())
        rel_vol_f = (vol_f / avg_vol_10) if avg_vol_10 > 0 else 0.0

        if vol_f < min_vol_shares or rel_vol_f < req.min_rel_vol:
            continue

        weekly_close = close_s.resample("W-FRI").last().dropna()
        sma20w_f = float(weekly_close.tail(20).mean()) if len(weekly_close) >= 20 else float(close_s.tail(100).mean())
        sma5_f = float(close_s.tail(5).mean())
        sma20_f = float(close_s.tail(20).mean())
        sma60_f = float(close_s.tail(60).mean())
        bias_20w = ((close_f - sma20w_f) / sma20w_f * 100.0) if sma20w_f > 0 else None

        signals: list[str] = []
        if req.mode == "mode_a":
            if close_f <= sma20w_f:
                continue
            if req.enable_bias_filter and bias_20w is not None and bias_20w > req.max_bias_pct:
                continue
            signals.extend(["站上20W", "放量"])
        else:
            below_long = (close_f < sma20w_f) or (close_f < sma60_f)
            above_short = (close_f > sma5_f) or (close_f > sma20_f)
            if not (below_long and above_short):
                continue
            signals.append("低於20W" if close_f < sma20w_f else "低於60D")
            signals.append("站上20D" if close_f > sma20_f else "站上5D")

        # Fetch metadata lazily only for matched rows
        name_str = sym_raw
        industry_str = "-"
        sector_str = "-"
        mcap_f: float | None = None
        try:
            info = yf.Ticker(yf_sym).info or {}
            name_str = info.get("shortName") or info.get("longName") or sym_raw
            industry_str = info.get("industry") or "-"
            sector_str = info.get("sector") or "-"
            mcap_f = _clean_float(info.get("marketCap"))
        except Exception:
            pass

        if mcap_f is not None and mcap_f < min_mcap_raw:
            continue
        if req.exclude_semi_memory and _is_semi_or_memory(sym_raw, name_str, industry_str, sector_str):
            continue

        tv_full = f"TWSE:{sym_raw}" if is_tw else sym_raw
        vol_shares = int(round(vol_f))
        turnover_raw = close_f * vol_shares
        turnover_val = round(turnover_raw / (1e8 if is_tw else 1e6), 2)
        if req.min_turnover > 0 and turnover_val < req.min_turnover:
            continue
        results.append({
            "symbol": sym_raw,
            "tv_symbol": tv_full,
            "name": name_str,
            "industry": industry_str,
            "sector": sector_str,
            "exchange": "TWSE" if is_tw else "US",
            "close": round(close_f, 2),
            "change_pct": round(chg_f, 2),
            "rel_vol": round(rel_vol_f, 2),
            "volume_shares": vol_shares,
            "volume_lots": round(vol_shares / 1000.0, 1) if is_tw else None,
            "volume_unit": "張" if is_tw else "股",
            "turnover_val": turnover_val,
            "turnover_unit": "億 TWD" if is_tw else "M USD",
            "market_cap": mcap_f,
            "market_cap_yi": round(mcap_f / 1e8, 2) if mcap_f is not None else None,
            "currency": currency,
            "sma20_w": round(sma20w_f, 2),
            "bias_20w_pct": round(bias_20w, 2) if bias_20w is not None else None,
            "signals": signals,
            "tv_url": _tv_chart_url(tv_full),
        })

    results.sort(key=lambda x: (x["rel_vol"] or 0.0), reverse=True)
    truncated = results[: req.limit]

    return {
        "ok": True,
        "source": "yfinance_fallback",
        "source_label": "yfinance 備援模式",
        "source_note": f"TradingView 連線受阻（{reason}），已自動切換為 yfinance 備援資料池。",
        "market": req.market,
        "mode": req.mode,
        "currency": currency,
        "volume_unit": "張" if is_tw else "股",
        "total_matched": len(results),
        "returned": len(truncated),
        "updated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
        "results": truncated,
    }


def _fetch_quotes_tv(market: Literal["US", "TW"], symbols: list[str]) -> dict[str, dict[str, Any]]:
    if not symbols:
        return {}
    is_tw = market == "TW"
    tv_market = "taiwan" if is_tw else "america"
    exchanges = ["TWSE", "TPEX"] if is_tw else ["NASDAQ", "NYSE", "AMEX", "CBOE"]

    payload: dict[str, Any] = {
        "columns": ["name", "description", "close", "change", "volume", "currency", "exchange"],
        "filter": [
            {"left": "name", "operation": "in_range", "right": symbols},
            {"left": "exchange", "operation": "in_range", "right": exchanges},
        ],
        "range": [0, max(50, len(symbols) * 4)],
    }
    if is_tw:
        payload["options"] = {"lang": "zh_TW"}

    resp = requests.post(
        f"https://scanner.tradingview.com/{tv_market}/scan",
        json=payload,
        headers=TV_HEADERS,
        timeout=15,
    )
    resp.raise_for_status()
    rows = resp.json().get("data", [])

    # Prefer primary exchange ordering
    ex_priority = {"TWSE": 0, "TPEX": 1, "NASDAQ": 0, "NYSE": 1, "AMEX": 2, "CBOE": 3}
    best: dict[str, tuple[int, dict[str, Any]]] = {}

    for row in rows:
        d = row.get("d", [])
        if len(d) < 7:
            continue
        sym, desc, close, change, volume, curr, exch = d
        sym_str = str(sym or "").upper()
        close_f = _clean_float(close)
        if not sym_str or close_f is None:
            continue
        prio = ex_priority.get(str(exch or ""), 9)
        if sym_str in best and best[sym_str][0] <= prio:
            continue
        vol_f = _clean_float(volume) or 0.0
        vol_shares = int(round(vol_f))
        best[sym_str] = (
            prio,
            {
                "market": market,
                "symbol": sym_str,
                "tv_symbol": row.get("s", f"{exch}:{sym_str}"),
                "name": str(desc or sym_str),
                "close": round(close_f, 2),
                "change_pct": round(_clean_float(change) or 0.0, 2),
                "volume_shares": vol_shares,
                "volume_lots": round(vol_shares / 1000.0, 1) if is_tw else None,
                "volume_unit": "張" if is_tw else "股",
                "currency": str(curr or ("TWD" if is_tw else "USD")),
                "source": "tradingview",
            },
        )

    return {k: v[1] for k, v in best.items()}


def _fetch_quote_yfinance(market: Literal["US", "TW"], symbol: str) -> dict[str, Any] | None:
    import yfinance as yf

    is_tw = market == "TW"
    candidates = [f"{symbol}.TW", f"{symbol}.TWO"] if is_tw else [symbol]
    for cand in candidates:
        try:
            hist = yf.Ticker(cand).history(period="5d", auto_adjust=False)
            if hist is None or hist.empty:
                continue
            close_f = float(hist["Close"].iloc[-1])
            prev_f = float(hist["Close"].iloc[-2]) if len(hist) >= 2 else close_f
            chg_f = ((close_f - prev_f) / prev_f * 100.0) if prev_f > 0 else 0.0
            vol_shares = int(round(float(hist["Volume"].iloc[-1])))
            return {
                "market": market,
                "symbol": symbol,
                "tv_symbol": f"TWSE:{symbol}" if is_tw else symbol,
                "name": symbol,
                "close": round(close_f, 2),
                "change_pct": round(chg_f, 2),
                "volume_shares": vol_shares,
                "volume_lots": round(vol_shares / 1000.0, 1) if is_tw else None,
                "volume_unit": "張" if is_tw else "股",
                "currency": "TWD" if is_tw else "USD",
                "source": "yfinance_fallback",
            }
        except Exception:
            continue
    return None


@app.get("/")
def serve_index():
    return FileResponse(
        INDEX_FILE,
        media_type="text/html; charset=utf-8",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/data/{filename}")
def serve_static_data(filename: str):
    if not re.fullmatch(r"[A-Za-z0-9_.\-]+\.json", filename):
        return JSONResponse(status_code=400, content={"ok": False, "error": "Invalid filename"})
    target = BASE_DIR / "data" / filename
    if not target.exists():
        return JSONResponse(status_code=404, content={"ok": False, "error": "Not found"})
    return FileResponse(
        target,
        media_type="application/json; charset=utf-8",
        headers={"Cache-Control": "no-store, max-age=0"},
    )


@app.get("/api/health")
def health_check():
    return {
        "ok": True,
        "mode": "local_fastapi",
        "version": "2.1-integrated",
        "has_tv_package": HAS_TV_PACKAGE,
        "server_time": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


@app.post("/api/screener")
def api_screener(req: ScreenerRequest):
    try:
        return _run_tv_screener(req)
    except Exception as tv_err:
        try:
            return _run_yfinance_screener_fallback(req, reason=str(tv_err))
        except Exception as yf_err:
            return JSONResponse(
                status_code=502,
                content={
                    "ok": False,
                    "source": "error",
                    "error": f"TradingView 與 yfinance 備援皆無法取得資料：{tv_err} / {yf_err}",
                },
            )


@app.post("/api/quotes")
def api_quotes(req: QuotesRequest):
    normalized: list[tuple[Literal["US", "TW"], str, str]] = []
    if req.items:
        for it in req.items:
            norm = _normalize_symbol(it.symbol, it.market)
            if norm:
                normalized.append((it.market, norm, it.symbol))
    elif req.market and req.symbols:
        for s in req.symbols:
            norm = _normalize_symbol(s, req.market)
            if norm:
                normalized.append((req.market, norm, s))

    if not normalized:
        return {
            "ok": True,
            "source": "none",
            "updated_at": dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
            "quotes": {},
            "items": [],
        }

    by_market: dict[Literal["US", "TW"], list[str]] = {"US": [], "TW": []}
    for mkt, norm, _ in normalized:
        if norm not in by_market[mkt]:
            by_market[mkt].append(norm)

    tv_results: dict[str, dict[str, Any]] = {}
    used_sources: set[str] = set()
    tv_errors: list[str] = []

    for mkt in ("US", "TW"):
        syms = by_market[mkt]
        if not syms:
            continue
        try:
            found = _fetch_quotes_tv(mkt, syms)
            for sym, q in found.items():
                tv_results[f"{mkt}:{sym}"] = q
            if found:
                used_sources.add("tradingview")
        except Exception as e:
            tv_errors.append(f"{mkt}:{e}")

    # Fallback to yfinance for any missing symbols
    for mkt, norm, _ in normalized:
        key = f"{mkt}:{norm}"
        if key not in tv_results:
            q_yf = _fetch_quote_yfinance(mkt, norm)
            if q_yf:
                tv_results[key] = q_yf
                used_sources.add("yfinance_fallback")

    updated_at = dt.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    ordered_items = []
    for mkt, norm, orig in normalized:
        key = f"{mkt}:{norm}"
        if key in tv_results:
            item = dict(tv_results[key])
            item["requested_symbol"] = orig
            item["updated_at"] = updated_at
            ordered_items.append(item)

    source_summary = (
        "tradingview"
        if used_sources == {"tradingview"}
        else "yfinance_fallback"
        if used_sources == {"yfinance_fallback"}
        else "+".join(sorted(used_sources)) or "none"
    )

    return {
        "ok": True,
        "source": source_summary,
        "note": "; ".join(tv_errors) if tv_errors else "",
        "updated_at": updated_at,
        "quotes": tv_results,
        "items": ordered_items,
    }


def _open_browser_when_ready(url: str = "http://127.0.0.1:8000") -> None:
    import time
    import webbrowser

    for _ in range(60):
        try:
            r = requests.get(f"{url}/api/health", timeout=1)
            if r.status_code == 200:
                webbrowser.open(url)
                return
        except Exception:
            time.sleep(0.3)


if __name__ == "__main__":
    import sys
    import threading
    import uvicorn

    if "--open-browser" in sys.argv:
        threading.Thread(target=_open_browser_when_ready, daemon=True).start()
    uvicorn.run(app, host="127.0.0.1", port=8000)
