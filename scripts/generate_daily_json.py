"""
每日盤後自動產出靜態選股 JSON 腳本（供 GitHub Actions + Netlify 手機版讀取）。

產出檔案：
  data/screener_US_mode_a.json
  data/screener_US_mode_b.json
  data/screener_TW_mode_a.json
  data/screener_TW_mode_b.json
  data/meta.json

設計原則：
  使用較寬鬆的基礎門檻抓取候選池（不預先排除半導體或手動排除清單），
  讓手機端 Netlify 載入靜態 JSON 後，仍可直接在前端依你調整的
  市值、成交量、日成交金額、量比、20W 乖離、排除半導體與手動排除清單即時過濾。
"""

from __future__ import annotations

import datetime as dt
import json
import sys
from pathlib import Path
import requests

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from server import (  # noqa: E402
    ScreenerRequest,
    TV_HEADERS,
    _clean_float,
    _run_tv_screener,
    _run_yfinance_screener_fallback,
)

DATA_DIR = ROOT_DIR / "data"

# 寬鬆基礎門檻，方便手機端前端再精細過濾
JOBS = [
    (
        "screener_US_mode_a.json",
        ScreenerRequest(
            market="US",
            mode="mode_a",
            min_market_cap_yi=50.0,
            min_volume=200000.0,
            min_turnover=0.0,
            min_rel_vol=0.5,
            enable_bias_filter=True,
            max_bias_pct=35.0,
            exclude_semi_memory=False,
            exclude_symbols=[],
            limit=300,
        ),
    ),
    (
        "screener_US_mode_b.json",
        ScreenerRequest(
            market="US",
            mode="mode_b",
            min_market_cap_yi=50.0,
            min_volume=200000.0,
            min_turnover=0.0,
            min_rel_vol=0.5,
            enable_bias_filter=False,
            max_bias_pct=100.0,
            exclude_semi_memory=False,
            exclude_symbols=[],
            limit=300,
        ),
    ),
    (
        "screener_TW_mode_a.json",
        ScreenerRequest(
            market="TW",
            mode="mode_a",
            min_market_cap_yi=50.0,
            min_volume=500.0,  # 500 張 = 500,000 股
            min_turnover=0.0,
            min_rel_vol=0.5,
            enable_bias_filter=True,
            max_bias_pct=35.0,
            exclude_semi_memory=False,
            exclude_symbols=[],
            limit=300,
        ),
    ),
    (
        "screener_TW_mode_b.json",
        ScreenerRequest(
            market="TW",
            mode="mode_b",
            min_market_cap_yi=50.0,
            min_volume=500.0,
            min_turnover=0.0,
            min_rel_vol=0.5,
            enable_bias_filter=False,
            max_bias_pct=100.0,
            exclude_semi_memory=False,
            exclude_symbols=[],
            limit=300,
        ),
    ),
]


def run_job(req: ScreenerRequest) -> dict:
    try:
        data = _run_tv_screener(req)
    except Exception as tv_err:
        print(f"[WARN] TradingView failed for {req.market}/{req.mode}: {tv_err}; falling back to yfinance")
        data = _run_yfinance_screener_fallback(req, reason=str(tv_err))
    data["static_snapshot"] = True
    return data


def generate_quotes_snapshot(now_tw: str, screener_outputs: list[dict]) -> dict:
    """Fetch compact close + change% snapshot for all TW stocks/ETFs and top 3,000 US stocks/ETFs."""
    quotes: dict[str, list] = {}
    sources: set[str] = set()

    # Seed from already-generated screener outputs as baseline
    for out in screener_outputs:
        mkt = out.get("market")
        for r in out.get("results", []):
            sym = str(r.get("symbol") or "").upper()
            if mkt and sym and r.get("close") is not None:
                quotes[f"{mkt}:{sym}"] = [
                    round(float(r["close"]), 2),
                    round(float(r.get("change_pct") or 0.0), 2),
                    r.get("tv_symbol") or sym,
                ]

    scan_configs = [
        ("TW", "taiwan", ["TWSE", "TPEX"], ["stock", "fund"], 3000),
        ("US", "america", ["NASDAQ", "NYSE", "AMEX"], ["stock", "dr", "fund"], 3000),
    ]
    ex_priority = {"TWSE": 0, "TPEX": 1, "NASDAQ": 0, "NYSE": 1, "AMEX": 2}

    for mkt, tv_mkt, exchanges, types_allowed, max_rows in scan_configs:
        try:
            payload = {
                "columns": ["name", "close", "change", "exchange"],
                "filter": [
                    {"left": "exchange", "operation": "in_range", "right": exchanges},
                    {"left": "type", "operation": "in_range", "right": types_allowed},
                    {"left": "close", "operation": "greater", "right": 0},
                ],
                "sort": {"sortBy": "market_cap_basic", "sortOrder": "desc"},
                "range": [0, max_rows],
            }
            resp = requests.post(
                f"https://scanner.tradingview.com/{tv_mkt}/scan",
                json=payload,
                headers=TV_HEADERS,
                timeout=25,
            )
            resp.raise_for_status()
            rows = resp.json().get("data", [])
            seen_prio: dict[str, int] = {}
            for row in rows:
                d = row.get("d", [])
                if len(d) < 4:
                    continue
                sym, close, chg, exch = d
                sym_str = str(sym or "").strip().upper()
                close_f = _clean_float(close)
                if not sym_str or close_f is None or close_f <= 0:
                    continue
                prio = ex_priority.get(str(exch or ""), 9)
                key = f"{mkt}:{sym_str}"
                if key in seen_prio and seen_prio[key] <= prio:
                    continue
                seen_prio[key] = prio
                chg_f = _clean_float(chg) or 0.0
                tv_sym = row.get("s") or f"{exch}:{sym_str}"
                quotes[key] = [round(close_f, 2), round(chg_f, 2), tv_sym]
            sources.add("tradingview")
            print(f"  -> quotes snapshot fetched {len(seen_prio)} symbols for {mkt}")
        except Exception as err:
            print(f"[WARN] Quotes snapshot fetch failed for {mkt}: {err}")

    return {
        "ok": True,
        "source": "+".join(sorted(sources)) or "screener_seed",
        "updated_at_tw": now_tw,
        "count": len(quotes),
        "format": "[close, change_pct, tv_symbol]",
        "quotes": quotes,
    }


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    taipei_tz = dt.timezone(dt.timedelta(hours=8))
    now_tw = dt.datetime.now(taipei_tz).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")

    summary: dict[str, dict] = {}
    screener_outputs: list[dict] = []
    for filename, req in JOBS:
        print(f"[INFO] Generating {filename} ({req.market} / {req.mode})...")
        result = run_job(req)
        result["generated_at_tw"] = now_tw
        screener_outputs.append(result)
        out_path = DATA_DIR / filename
        out_path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
        summary[filename] = {
            "market": req.market,
            "mode": req.mode,
            "source": result.get("source"),
            "returned": result.get("returned", 0),
            "total_matched": result.get("total_matched", 0),
        }
        print(f"  -> saved {out_path.name}: {result.get('returned')} rows (source={result.get('source')})")

    print("[INFO] Generating quotes_snapshot.json (TW + US close prices)...")
    q_snap = generate_quotes_snapshot(now_tw, screener_outputs)
    q_path = DATA_DIR / "quotes_snapshot.json"
    q_path.write_text(json.dumps(q_snap, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"  -> saved {q_path.name}: {q_snap['count']} symbols ({q_path.stat().st_size:,} bytes)")

    meta = {
        "updated_at_tw": now_tw,
        "quotes_count": q_snap["count"],
        "files": summary,
    }
    (DATA_DIR / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] All static screener & quote JSON files updated at {now_tw}")


if __name__ == "__main__":
    main()
