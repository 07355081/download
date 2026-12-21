"""BTC、ETH 全网账户多空比日序列（CoinGlass Binance global account）。

只保留 UTC 日频，输出给 flash 做 50% 穿越判断。
输出：output/json/futures_long_short.json
"""
from __future__ import annotations

import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT / "coinglass-history"))

import _common as C  # noqa: E402

OUT_PATH = HERE / "output" / "json" / "futures_long_short.json"
ENDPOINT = "/api/futures/global-long-short-account-ratio/history"
SYMBOLS = (("BTC", "BTCUSDT"), ("ETH", "ETHUSDT"))
EXCHANGE = "Binance"
INTERVAL = "1d"
LIMIT = "4500"


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_series(symbol: str, api_key: str) -> list[dict[str, Any]]:
    status, body = C.http_get_json(
        C.API_BASE + ENDPOINT,
        params={
            "exchange": EXCHANGE,
            "symbol": symbol,
            "interval": INTERVAL,
            "limit": LIMIT,
        },
        api_key=api_key,
        retries=3,
    )
    if status != 200 or not isinstance(body, dict) or str(body.get("code")) != "0":
        raise RuntimeError(f"{symbol} 拉取失败 status={status}")
    rows: list[dict[str, Any]] = []
    for item in body.get("data") or []:
        if not isinstance(item, dict):
            continue
        day = C.ts_to_date(int(item.get("time") or 0))
        long_pct = item.get("global_account_long_percent")
        short_pct = item.get("global_account_short_percent")
        if len(day) != 10 or not isinstance(long_pct, (int, float)):
            continue
        rows.append(
            {
                "day": day,
                "long_pct": round(float(long_pct), 4),
                "short_pct": round(float(short_pct), 4)
                if isinstance(short_pct, (int, float))
                else round(100.0 - float(long_pct), 4),
            }
        )
    by_day = {row["day"]: row for row in rows}
    return [by_day[day] for day in sorted(by_day)]


def main() -> int:
    api_key = C.resolve_api_key()
    series: dict[str, list[dict[str, Any]]] = {}
    for asset, symbol in SYMBOLS:
        rows = fetch_series(symbol, api_key)
        if not rows:
            raise SystemExit(f"{symbol} 无数据")
        series[asset] = rows
        print(f"[futures-long-short] {asset} days={len(rows)} last={rows[-1]}")
    payload = {
        "updated_at": now_iso(),
        "source": "CoinGlass global-long-short-account-ratio/history",
        "exchange": EXCHANGE,
        "interval": INTERVAL,
        "note": "全网账户多空比，Binance 口径，日频。不是持仓量加权，也不是大户账户。",
        "series": series,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OUT_PATH)
    print(f"[futures-long-short] wrote {OUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
