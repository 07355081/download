# -*- coding: utf-8 -*-
"""加密指数历史。

全市场：CoinMarketCap 日频总市值减去 DefiLlama 稳定币流通。
同一条响应里的比特币占比、以太坊占比和 24 小时成交额一并留下。
板块和市值分层：当天成分与市值写入快照，之后靠每日任务累加。
当前成分各自的流通市值：CoinGecko market_chart，最近约 365 天。
不用今天的名单回填更早的指数成分。

输出：
  output/json/history.json

用法：
  python download.py
"""
from __future__ import annotations

import json
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OUT_PATH = HERE / "output" / "json" / "history.json"
SMALL_OUT = HERE / "output" / "json" / "small.json"
UA = "wushuo-dashboard/crypto-indices"
TIMEOUT = 45
CMC_CHART = "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/detail/chart?id={id}&range=1Y"
CMC_LIST = (
    "https://api.coinmarketcap.com/data-api/v3/cryptocurrency/listing"
    "?start={start}&limit=200&sortBy=market_cap&sortType=desc&convert=USD"
)
CMC = (
    "https://api.coinmarketcap.com/data-api/v3/global-metrics/quotes/historical"
    "?convert=USD&interval=1d&timeStart={start}&timeEnd={end}"
)
LLAMA = "https://stablecoins.llama.fi/stablecoincharts/all"
LIVE = "https://data.wublock123.com/api/crypto-indices"
SMALL_HISTORY = "https://data.wublock123.com/json/crypto-indices/small.json"
MARKET_START = datetime(2020, 1, 1, tzinfo=timezone.utc)
CHUNK_DAYS = 1500
MAX_LINES = 8


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def utc_day(moment: datetime | None = None) -> str:
    return (moment or datetime.now(timezone.utc)).strftime("%Y-%m-%d")


def http_json(url: str, attempts: int = 4) -> Any:
    last: Exception | None = None
    headers = {"User-Agent": UA, "Accept": "application/json"}
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except urllib.error.HTTPError as exc:
            last = exc
            if exc.code == 429 and attempt < attempts:
                time.sleep(min(2**attempt, 20))
                continue
            if attempt < attempts:
                time.sleep(min(2**attempt, 8))
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < attempts:
                time.sleep(min(2**attempt, 8))
    raise RuntimeError(f"GET failed: {last}")


def load_existing() -> dict[str, Any]:
    if not OUT_PATH.is_file():
        return {"market": {"series": []}, "coins": {}, "snapshots": []}
    try:
        doc = json.loads(OUT_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"market": {"series": []}, "coins": {}, "snapshots": []}
    if not isinstance(doc, dict):
        return {"market": {"series": []}, "coins": {}, "snapshots": []}
    market = doc.get("market") if isinstance(doc.get("market"), dict) else {}
    series = market.get("series") if isinstance(market.get("series"), list) else []
    coins = doc.get("coins") if isinstance(doc.get("coins"), dict) else {}
    snapshots = doc.get("snapshots") if isinstance(doc.get("snapshots"), list) else []
    return {"market": {"series": series}, "coins": coins, "snapshots": snapshots}


def llama_usd_by_day() -> dict[str, float]:
    rows = http_json(LLAMA)
    out: dict[str, float] = {}
    if not isinstance(rows, list):
        return out
    for row in rows:
        if not isinstance(row, dict):
            continue
        raw_day = row.get("date")
        try:
            day = datetime.fromtimestamp(int(raw_day), timezone.utc).strftime("%Y-%m-%d")
        except (TypeError, ValueError, OSError):
            continue
        usd = (row.get("totalCirculatingUSD") or {}).get("peggedUSD")
        if isinstance(usd, (int, float)) and usd > 0:
            out[day] = float(usd)
    return out


def _num(value: Any) -> float | None:
    if isinstance(value, (int, float)) and value > 0:
        return float(value)
    return None


def cmc_total_by_day() -> dict[str, dict[str, float]]:
    """日频总市值，以及同一条免费响应里的比特币/以太坊占比和成交额。"""
    out: dict[str, dict[str, float]] = {}
    cursor = MARKET_START
    end = datetime.now(timezone.utc)
    while cursor < end:
        chunk_end = min(cursor + timedelta(days=CHUNK_DAYS), end)
        url = CMC.format(start=int(cursor.timestamp()), end=int(chunk_end.timestamp()))
        payload = http_json(url)
        status = payload.get("status") if isinstance(payload, dict) else {}
        message = str((status or {}).get("error_message") or "")
        if message and message.upper() != "SUCCESS":
            raise RuntimeError(f"CMC historical: {message}")
        quotes = ((payload.get("data") or {}).get("quotes")) or []
        for row in quotes:
            if not isinstance(row, dict):
                continue
            stamp = str(row.get("timestamp") or "")[:10]
            quote = row.get("quote") or []
            usd = next((item for item in quote if isinstance(item, dict) and item.get("name") == "USD"), None)
            total = usd.get("totalMarketCap") if isinstance(usd, dict) else None
            if not stamp or not isinstance(total, (int, float)) or total <= 0:
                continue
            point: dict[str, float] = {"total": float(total)}
            for src, key in (
                (row.get("btcDominance"), "btc_dom"),
                (row.get("ethDominance"), "eth_dom"),
                (usd.get("totalVolume24H") if isinstance(usd, dict) else None, "volume"),
            ):
                parsed = _num(src)
                if parsed is not None:
                    point[key] = parsed
            out[stamp] = point
        cursor = chunk_end + timedelta(days=1)
        time.sleep(0.4)
    return out


def market_series(totals: dict[str, dict[str, float]], stables: dict[str, float]) -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    last_stable: float | None = None
    last_stable_day: str | None = None
    for day in sorted(totals):
        if day in stables:
            last_stable = stables[day]
            last_stable_day = day
        if last_stable is None or last_stable_day is None:
            continue
        gap = (
            datetime.strptime(day, "%Y-%m-%d") - datetime.strptime(last_stable_day, "%Y-%m-%d")
        ).days
        if gap > 3:
            continue
        point = totals[day]
        mcap = point["total"] - last_stable
        if mcap <= 0:
            continue
        row: dict[str, Any] = {"date": day, "mcap": round(mcap, 2)}
        if "btc_dom" in point:
            row["btc_dom"] = round(point["btc_dom"], 4)
        if "eth_dom" in point:
            row["eth_dom"] = round(point["eth_dom"], 4)
        if "volume" in point:
            row["volume"] = round(point["volume"], 2)
        rows.append(row)
    if not rows:
        raise RuntimeError("market series empty")
    return rows


def book_rows(rows: list[dict[str, Any]], symbol_key: str) -> list[dict[str, Any]]:
    book: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        symbol = str(row.get(symbol_key) or row.get("symbol") or row.get("name") or "").upper()
        if not symbol:
            continue
        item: dict[str, Any] = {
            "symbol": symbol,
            "name": row.get("cmc_name") or row.get("name") or symbol,
        }
        if isinstance(row.get("mcap"), (int, float)):
            item["mcap"] = float(row["mcap"])
        book.append(item)
    return book


def live_snapshot() -> dict[str, Any]:
    payload = http_json(LIVE)
    indices: dict[str, Any] = {}
    market = payload.get("market") if isinstance(payload, dict) else None
    if isinstance(market, dict) and isinstance(market.get("mcap"), (int, float)):
        indices["market"] = {"mcap": float(market["mcap"]), "book": []}
    tiers = payload.get("tiers") if isinstance(payload, dict) else None
    baskets = (tiers or {}).get("baskets") if isinstance(tiers, dict) else []
    for basket in baskets or []:
        if not isinstance(basket, dict) or not basket.get("id"):
            continue
        entry: dict[str, Any] = {"book": book_rows(basket.get("book") or [], "name")}
        if isinstance(basket.get("mcap"), (int, float)):
            entry["mcap"] = float(basket["mcap"])
        indices[str(basket["id"])] = entry
    sectors = payload.get("sectors") if isinstance(payload, dict) else []
    for sector in sectors or []:
        if not isinstance(sector, dict) or not sector.get("id"):
            continue
        entry = {"book": book_rows(sector.get("book") or [], "symbol")}
        if isinstance(sector.get("mcap"), (int, float)):
            entry["mcap"] = float(sector["mcap"])
        indices[str(sector["id"])] = entry
    if len(indices) < 4:
        raise RuntimeError("live snapshot short")
    return indices


def merge_small_history(snapshots: list[dict[str, Any]]) -> list[dict[str, Any]]:
    try:
        payload = http_json(SMALL_HISTORY)
    except Exception as exc:  # noqa: BLE001
        print(f"  WARN small history: {exc}")
        return snapshots
    history = payload.get("history") if isinstance(payload, dict) else None
    if not isinstance(history, list):
        return snapshots
    by_date = {str(row.get("date")): row for row in snapshots if isinstance(row, dict) and row.get("date")}
    for day in history:
        if not isinstance(day, dict) or not day.get("date"):
            continue
        date = str(day["date"])
        bases = [str(item).upper() for item in (day.get("bases") or []) if item]
        if not bases:
            continue
        current = by_date.get(date)
        if current is None:
            current = {"date": date, "indices": {}}
            by_date[date] = current
        indices = current.setdefault("indices", {})
        existing = indices.get("small") if isinstance(indices.get("small"), dict) else {}
        existing_book = existing.get("book") if isinstance(existing.get("book"), list) else []
        if existing_book:
            continue
        indices["small"] = {"book": [{"symbol": symbol, "name": symbol} for symbol in bases]}
    return sorted(by_date.values(), key=lambda row: str(row.get("date")))


def small_document(snapshots: list[dict[str, Any]]) -> dict[str, Any] | None:
    """小市值「近期调整」读的是 small.json，不读 history.json 里的快照。"""
    history: list[dict[str, Any]] = []
    for row in snapshots:
        if not isinstance(row, dict) or not row.get("date"):
            continue
        small = ((row.get("indices") or {}).get("small") or {}) if isinstance(row.get("indices"), dict) else {}
        book = small.get("book") if isinstance(small, dict) else []
        bases: list[str] = []
        for item in book or []:
            if isinstance(item, dict) and item.get("symbol"):
                bases.append(str(item["symbol"]).upper())
            elif isinstance(item, str) and item:
                bases.append(item.upper())
        if bases:
            history.append({"date": str(row["date"]), "bases": bases})
    if not history:
        return None
    history.sort(key=lambda item: item["date"], reverse=True)
    return {"asof": history[0]["date"], "history": history}


def upsert_snapshot(snapshots: list[dict[str, Any]], day: str, indices: dict[str, Any]) -> list[dict[str, Any]]:
    kept = [row for row in snapshots if isinstance(row, dict) and str(row.get("date")) != day]
    kept.append({"date": day, "indices": indices})
    kept.sort(key=lambda row: str(row.get("date")))
    return kept


def chart_symbols(snapshots: list[dict[str, Any]]) -> list[str]:
    if not snapshots:
        return []
    indices = snapshots[-1].get("indices") if isinstance(snapshots[-1], dict) else None
    if not isinstance(indices, dict):
        return []
    symbols: list[str] = []
    seen: set[str] = set()
    for key, entry in indices.items():
        if key == "market" or not isinstance(entry, dict):
            continue
        book = [row for row in (entry.get("book") or []) if isinstance(row, dict)]
        book.sort(key=lambda row: float(row.get("mcap") or 0), reverse=True)
        for row in book[:MAX_LINES]:
            symbol = str(row.get("symbol") or "").upper()
            if not symbol or symbol in seen:
                continue
            seen.add(symbol)
            symbols.append(symbol)
    return symbols


def series_last(series: list[dict[str, Any]]) -> str:
    dates = [str(row.get("date")) for row in series if isinstance(row, dict) and row.get("date")]
    return max(dates) if dates else ""


def cmc_ids(symbols: list[str]) -> dict[str, dict[str, Any]]:
    want = {symbol.upper() for symbol in symbols}
    found: dict[str, dict[str, Any]] = {}
    start = 1
    while want - set(found) and start <= 801:
        payload = http_json(CMC_LIST.format(start=start))
        rows = ((payload.get("data") or {}).get("cryptoCurrencyList")) or []
        if not rows:
            break
        for row in rows:
            symbol = str(row.get("symbol") or "").upper()
            if symbol in want and symbol not in found and row.get("id"):
                found[symbol] = {"id": int(row["id"]), "name": str(row.get("name") or symbol)}
        start += 200
        time.sleep(0.3)
    return found


def coin_series(coin_id: int) -> list[dict[str, Any]]:
    payload = http_json(CMC_CHART.format(id=coin_id))
    points = ((payload.get("data") or {}).get("points")) or {}
    by_day: dict[str, float] = {}
    for stamp, point in points.items():
        values = (point or {}).get("v") or []
        if len(values) < 3:
            continue
        try:
            day = datetime.fromtimestamp(int(stamp), timezone.utc).strftime("%Y-%m-%d")
            mcap = float(values[2])
        except (TypeError, ValueError, OSError):
            continue
        if mcap > 0:
            by_day[day] = mcap
    return [{"date": day, "mcap": round(by_day[day], 2)} for day in sorted(by_day)]


def refresh_coins(
    coins: dict[str, Any],
    symbols: list[str],
    save,
) -> dict[str, Any]:
    if not symbols:
        return coins
    yesterday = utc_day(datetime.now(timezone.utc) - timedelta(days=1))
    stale = []
    for symbol in symbols:
        current = coins.get(symbol) if isinstance(coins.get(symbol), dict) else {}
        series = current.get("series") if isinstance(current.get("series"), list) else []
        if series_last(series) < yesterday:
            stale.append(symbol)
    print(f"[crypto-indices] coin charts {len(stale)}/{len(symbols)} to refresh", flush=True)
    if not stale:
        return coins
    ids = cmc_ids(stale)
    for symbol in stale:
        meta = ids.get(symbol)
        if not meta:
            print(f"  WARN no cmc id {symbol}", flush=True)
            continue
        try:
            series = coin_series(meta["id"])
        except Exception as exc:  # noqa: BLE001
            print(f"  WARN {symbol}: {exc}", flush=True)
            time.sleep(1)
            continue
        if series:
            coins[symbol] = {"id": meta["id"], "name": meta["name"], "series": series}
            save(coins)
            print(f"  {symbol} {len(series)}d", flush=True)
        time.sleep(0.35)
    return coins


def main() -> None:
    prev = load_existing()
    print("[crypto-indices] market history …")
    totals = cmc_total_by_day()
    stables = llama_usd_by_day()
    series = market_series(totals, stables)
    print(f"  market {series[0]['date']} → {series[-1]['date']} n={len(series)}")

    snapshots = [row for row in prev["snapshots"] if isinstance(row, dict)]
    try:
        print("[crypto-indices] live snapshot …")
        snapshots = upsert_snapshot(snapshots, utc_day(), live_snapshot())
    except Exception as exc:  # noqa: BLE001
        print(f"  WARN live snapshot: {exc}")
    snapshots = merge_small_history(snapshots)

    def write(coins: dict[str, Any]) -> None:
        payload = {
            "updated_at": now_iso(),
            "market": {
                "source": "coinmarketcap-total-minus-defillama-stables",
                "series": series,
            },
            "coins": coins,
            "snapshots": snapshots,
        }
        OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = OUT_PATH.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(OUT_PATH)

    coins = dict(prev["coins"])
    write(coins)
    coins = refresh_coins(coins, chart_symbols(snapshots), write)
    small = small_document(snapshots)
    if small:
        SMALL_OUT.parent.mkdir(parents=True, exist_ok=True)
        tmp = SMALL_OUT.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(small, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
        tmp.replace(SMALL_OUT)
        print(f"  small {small['history'][-1]['date']} → {small['asof']} n={len(small['history'])}")
    print(
        f"[crypto-indices] wrote {OUT_PATH} market={len(series)} "
        f"snapshots={len(snapshots)} coins={len(coins)}"
    )


if __name__ == "__main__":
    main()
