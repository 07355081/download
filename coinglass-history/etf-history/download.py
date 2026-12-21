"""Download Coinglass /api/etf/{market}/history (per-ticker historical data).

/history 对不少 ticker 会停在某一天（ARKB 停在 2026-10-06，FBTC 停在
2026-06-17），但 /price/history 的收盘价仍每天更新，且在停更日与
market_price 一致。停更日之后只补收盘价，不补净值、持仓和净资产：
那些字段这个端点没有，不能用收盘价冒充。

Endpoint:  GET /api/etf/{market}/history?ticker=&range=all
Markets:   bitcoin, ethereum, solana, xrp
Tickers:   loaded from ../etf-list/cache/<market>.json — needs etf-list to run first.

Response shape (non-OHLC; custom extractor below):
    [{ "market_date": <ms>, "assets_date": <ms>,
       "market_price": <usd>, "nav": <usd>, "net_assets": <usd>,
       "btc_holdings"|"eth_holdings"|...: <coin>,
       "premium_discount": <pct>, "shares_outstanding": <int>,
       "name": <str>, "ticker": <str> }, ...]

Cache:     cache/<market>_<ticker>.csv  (OHLC schema abused:
             close = market_price   (main price series)
             open  = nav             (for premium/discount comparison)
             all other fields preserved in extra_json)
Output:    output/_run_status.csv

Usage:  python download.py [--market bitcoin] [--ticker IBIT,FBTC] [--force]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _common as C  # noqa: E402


def extract_etf_rows(data) -> list[dict]:
    """Custom ETF-history extractor. Time key is market_date (fallback assets_date);
    close=market_price, open=nav; everything else stored in extra_json.
    """
    out: list[dict] = []
    if not isinstance(data, list):
        return out
    for item in data:
        if not isinstance(item, dict):
            continue
        ts_ms = None
        for k in ("market_date", "assets_date"):
            ts_ms = C.normalize_ts_ms(item.get(k))
            if ts_ms is not None:
                break
        if ts_ms is None:
            continue
        row: dict = {"time_ms": ts_ms}
        extra: dict = {}
        for key, dst in (("market_price", "close"), ("nav", "open")):
            v = item.get(key)
            if v is None or v == "":
                continue
            try:
                row[dst] = float(v)
            except (ValueError, TypeError):
                pass
        for k, v in item.items():
            if k in ("market_date", "assets_date", "market_price", "nav"):
                continue
            if v is None or v == "":
                continue
            if isinstance(v, bool):
                extra[k] = v
            elif isinstance(v, (int, float)):
                extra[k] = v
            elif isinstance(v, str):
                extra[k] = v
        row["extra_json"] = json.dumps(extra, ensure_ascii=False, separators=(",", ":")) if extra else ""
        out.append(row)
    return out

HERE = C.module_dir(__file__)
CACHE_DIR = HERE / "cache"
OUTPUT_DIR = HERE / "output"
STATUS_CSV = OUTPUT_DIR / "_run_status.csv"
LIST_CACHE_DIR = HERE.parent / "etf-list" / "cache"


NY = ZoneInfo("America/New_York")


def _as_float(value) -> float | None:
    if value in (None, ""):
        return None
    try:
        number = float(value)
    except (TypeError, ValueError):
        return None
    if number != number or number <= 0:
        return None
    return number


def _session_midnight(ms: int) -> int:
    """Label the bar by its New York trading date, stored as that date's UTC midnight.

    Winter bars are often stamped 04:00 UTC, which is still the previous evening
    in New York. Using the UTC date puts those closes on the next day and the
    join no longer matches the history file.
    """
    dt = datetime.fromtimestamp(ms / 1000, NY)
    midnight = datetime(dt.year, dt.month, dt.day, tzinfo=timezone.utc)
    return int(midnight.timestamp() * 1000)


def _drop_price_only(cached: dict) -> dict:
    kept = {}
    for ts, row in cached.items():
        if "coinglass-price-history" in str(row.get("extra_json") or ""):
            continue
        kept[ts] = row
    return kept


def _last_complete_session(now: datetime | None = None):
    """价格接口会给当天未收盘的 K 线。美东 16:30 之前不把当天写进去。"""
    now = now or datetime.now(NY)
    closed = now.hour > 16 or (now.hour == 16 and now.minute >= 30)
    return now.date() if closed else now.date() - timedelta(days=1)


def _extra_name(row: dict) -> str:
    raw = row.get("extra_json") or ""
    if not raw:
        return ""
    try:
        extra = json.loads(raw)
    except json.JSONDecodeError:
        return ""
    if isinstance(extra, dict):
        return str(extra.get("name") or "")
    return ""


DAY_MS = 86400 * 1000


def _align_price_days(cached: dict, emax: int, by_day: dict[int, float]) -> dict[int, float] | None:
    """Put price/history onto the same dates and share scale as /history.

    BITB's price bars are labeled one day late. BITO's closes are exactly
    double the history market price. Recent overlaps decide; older splits
    (ARKB before 2025-11) are left alone.
    """
    recent: list[tuple[int, float]] = []
    for ts in sorted(cached.keys(), reverse=True):
        if emax - ts > 120 * DAY_MS:
            break
        close = _as_float(cached[ts].get("close"))
        if close is None:
            continue
        recent.append((ts, close))
        if len(recent) >= 12:
            break
    if len(recent) < 4:
        # 像 BITS 这样一年只有几笔净值，最近一笔对得上就接。
        if recent and recent[0][0] in by_day:
            ts, close = recent[0]
            if abs(by_day[ts] - close) / close <= 0.005:
                return by_day
        return None

    def hits(offset_days: int, scale: float) -> int:
        matched = 0
        for ts, close in recent:
            price = by_day.get(ts + offset_days * DAY_MS)
            if price is None:
                continue
            if abs(price * scale - close) / close <= 0.005:
                matched += 1
        return matched

    same = hits(0, 1.0)
    lagged = hits(1, 1.0)
    if same >= 4 and same >= lagged:
        return by_day
    if lagged >= 4 and lagged > same:
        return {ts - DAY_MS: price for ts, price in by_day.items()}

    ratios = [by_day[ts] / close for ts, close in recent if ts in by_day]
    if len(ratios) >= 4:
        median = sorted(ratios)[len(ratios) // 2]
        for scale, target in ((0.5, 2.0), (2.0, 0.5)):
            if abs(median - target) / target <= 0.01 and hits(0, scale) >= 4:
                return {ts: price * scale for ts, price in by_day.items()}
    return None


def fill_price_tails(
    tuples: list[tuple[str, str]],
    *,
    api_key: str,
    retries: int,
    sleep_s: float,
) -> int:
    """Append market closes after /history stopped. Returns the number of failures."""
    failures = 0
    last_session = _last_complete_session()
    print(
        f"price-tail  /api/etf/bitcoin/price/history  "
        f"through {last_session.isoformat()}  tickers={len(tuples)}"
    )
    for idx, (market, ticker) in enumerate(tuples, 1):
        if market != "bitcoin":
            continue
        cf = CACHE_DIR / f"{C.safe_filename(market, ticker)}.csv"
        cached = _drop_price_only(C.read_ohlc_cache(cf))
        emax = C.latest_ohlc_ts_ms(cached)
        if not cached or emax is None:
            print(f"[price {idx:04d}] {ticker}  no history cache, skip")
            continue
        status, payload = C.fetch_etf_endpoint(
            market, "price/history", {"ticker": ticker, "range": "all"},
            api_key=api_key, retries=retries,
        )
        if status != 200 or not isinstance(payload, dict) or str(payload.get("code")) != "0":
            failures += 1
            print(f"[price {idx:04d}] {ticker}  FAIL status={status}")
            time.sleep(sleep_s)
            continue
        bars = payload.get("data") or []
        by_day: dict[int, float] = {}
        for bar in bars:
            if not isinstance(bar, dict):
                continue
            try:
                ts = int(bar.get("time"))
            except (TypeError, ValueError):
                continue
            close = _as_float(bar.get("close"))
            if close is None:
                continue
            by_day[_session_midnight(ts)] = close

        aligned = _align_price_days(cached, emax, by_day)
        if aligned is None:
            print(f"[price {idx:04d}] {ticker}  join mismatch, skip")
            time.sleep(sleep_s)
            continue
        by_day = aligned

        cutoff = int(datetime(last_session.year, last_session.month, last_session.day, tzinfo=timezone.utc).timestamp() * 1000)
        name = _extra_name(cached[emax])
        extra = {"ticker": ticker, "market_price_source": "coinglass-price-history"}
        if name:
            extra["name"] = name
        new_rows: list[dict] = []
        for ts in sorted(by_day):
            if ts <= emax or ts > cutoff:
                continue
            new_rows.append({
                "time_ms": ts,
                "close": by_day[ts],
                "extra_json": json.dumps(extra, ensure_ascii=False, separators=(",", ":")),
            })
        if not new_rows:
            print(f"[price {idx:04d}] {ticker}  already through {C.ts_to_date(emax)}")
            time.sleep(sleep_s)
            continue
        merged, added = C.merge_ohlc_rows(cached, new_rows, 0, emax)
        C.write_ohlc_cache(cf, merged)
        print(
            f"[price {idx:04d}] {ticker}  +{added} closes  "
            f"{C.ts_to_date(emax)} -> {C.ts_to_date(max(r['time_ms'] for r in new_rows))}"
        )
        time.sleep(sleep_s)
    return failures


def list_tickers(market: str) -> list[str]:
    p = LIST_CACHE_DIR / f"{market}.json"
    if not p.exists():
        return []
    items = json.loads(p.read_text(encoding="utf-8"))
    if not isinstance(items, list):
        return []
    return [it.get("ticker") for it in items if isinstance(it, dict) and it.get("ticker")]


def main():
    p = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("--market", default=None, help=f"Subset of {C.ETF_MARKETS}")
    p.add_argument("--ticker", default=None, help="Comma-separated tickers")
    p.add_argument("--force", action="store_true")
    p.add_argument("--recheck-days", type=int, default=C.ETF_RECHECK_DAYS)
    p.add_argument("--retry", type=int, default=3); p.add_argument("--sleep", type=float, default=0.3)
    p.add_argument("--max-failures", type=int, default=20); p.add_argument("--max-tuples", type=int, default=0)
    p.add_argument("--api-key", default=None)
    args = p.parse_args()

    api_key = C.resolve_api_key(args.api_key)
    CACHE_DIR.mkdir(parents=True, exist_ok=True); OUTPUT_DIR.mkdir(parents=True, exist_ok=True)
    # Coinglass v4 only exposes /history for bitcoin (ethereum/solana/xrp 404).
    SUPPORTED = ("bitcoin",)
    markets = list(SUPPORTED) if not args.market else [m.strip() for m in args.market.split(",")]
    t_filter = set(t.strip() for t in args.ticker.split(",")) if args.ticker else None

    tuples: list[tuple[str, str]] = []
    for market in markets:
        for tk in list_tickers(market):
            if t_filter and tk not in t_filter: continue
            tuples.append((market, tk))
    if args.max_tuples and args.max_tuples > 0: tuples = tuples[: args.max_tuples]
    if not tuples:
        sys.exit("No tickers found. Run etf-list/download.py first.")
    print(f"endpoint=/api/etf/<market>/history  tuples={len(tuples)}  cache={CACHE_DIR}")

    status_rows = []; failures = 0; new_n = 0; skipped = 0
    for idx, (market, ticker) in enumerate(tuples, 1):
        cf = CACHE_DIR / f"{C.safe_filename(market, ticker)}.csv"
        cached = {} if args.force else C.read_ohlc_cache(cf)
        emax = C.latest_ohlc_ts_ms(cached)
        latest_date = C.ts_to_date(emax) if emax else ""
        row = {
            "index": idx,
            "exchange": "",
            "symbol": f"{market}/{ticker}",
            "interval": "1d",
            "status_code": 0,
        }

        if C.should_skip_api_fetch(emax, "1d", force=args.force, recheck_days=args.recheck_days):
            skipped += 1
            row.update({
                "ok": True,
                "rows_added": 0,
                "cache_total": len(cached),
                "latest_date": latest_date,
                "skipped_fresh": True,
            })
            status_rows.append(row)
            print(
                f"[{idx:04d}/{len(tuples)}] {market}/{ticker}  skipped fresh  "
                f"(cached {len(cached)}, latest {latest_date})",
                flush=True,
            )
            continue

        status, payload = C.fetch_etf_endpoint(market, "history", {"ticker": ticker, "range": "all"},
                                                api_key=api_key, retries=args.retry)
        row["status_code"] = status
        if status != 200 or not isinstance(payload, dict) or str(payload.get("code")) != "0":
            failures += 1
            err = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)[:300]
            row.update({"ok": False, "cache_total": len(cached), "error_body": err})
            status_rows.append(row); C.write_status_csv(STATUS_CSV, status_rows)
            print(f"[{idx:04d}/{len(tuples)}] {market}/{ticker}  FAIL status={status}")
            if failures > args.max_failures:
                print(f"\nSTOPPED: failures={failures} > limit={args.max_failures}"); break
            time.sleep(args.sleep); continue

        rows = extract_etf_rows(payload.get("data") or [])
        if not rows and not cached:
            row.update({"ok": True, "rows_added": 0, "cache_total": 0, "latest_date": ""})
            status_rows.append(row); time.sleep(args.sleep); continue

        merged, added = C.merge_ohlc_rows(cached, rows, 2, emax)
        C.write_ohlc_cache(cf, merged)
        latest_ms = max(merged.keys()) if merged else None
        latest_date = C.ts_to_date(latest_ms) if latest_ms else ""
        row.update({"ok": True, "rows_added": added, "cache_total": len(merged), "latest_date": latest_date})
        status_rows.append(row)
        if added == 0 and emax is not None:
            skipped += 1
            print(f"[{idx:04d}/{len(tuples)}] {market}/{ticker}  up-to-date  (latest {latest_date})")
        else:
            new_n += 1
            print(f"[{idx:04d}/{len(tuples)}] {market}/{ticker}  +{added} new  (cached {len(merged)}, latest {latest_date})")
        if idx % 20 == 0: C.write_status_csv(STATUS_CSV, status_rows)
        time.sleep(args.sleep)

    C.write_status_csv(STATUS_CSV, status_rows)
    price_failures = fill_price_tails(tuples, api_key=api_key, retries=args.retry, sleep_s=args.sleep)
    print(f"\nDONE.  fetched={new_n}  skipped_fresh={skipped}  failed={failures}  price_failed={price_failures}")
    print(f"       status -> {STATUS_CSV}\n       cache  -> {CACHE_DIR}")
    if failures or price_failures:
        sys.exit(2)


if __name__ == "__main__":
    main()

