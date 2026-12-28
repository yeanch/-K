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

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from server import (  # noqa: E402
    ScreenerRequest,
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


def main() -> None:
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    taipei_tz = dt.timezone(dt.timedelta(hours=8))
    now_tw = dt.datetime.now(taipei_tz).strftime("%Y-%m-%d %H:%M:%S (UTC+8)")

    summary: dict[str, dict] = {}
    for filename, req in JOBS:
        print(f"[INFO] Generating {filename} ({req.market} / {req.mode})...")
        result = run_job(req)
        result["generated_at_tw"] = now_tw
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

    meta = {
        "updated_at_tw": now_tw,
        "files": summary,
    }
    (DATA_DIR / "meta.json").write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[DONE] All static screener JSON files updated at {now_tw}")


if __name__ == "__main__":
    main()
