"""HIP-3 按币种日序列。不再整包下载 Dune query 8077453。

历史行原样保留。缺口用 Hyperliquid candleSnapshot 的日 K 补成交额
(收盘价 × 成交量)。当天用 metaAndAssetCtxs 的 dayNtlVlm / (openInterest × markPx)，
这是取样时刻的滚动 24 小时，不是自然日。日期写成取样时的 UTC 日。

分类和 Unified Symbol 与 ASXN query 8077453 的规则一致，这样新旧行能接在同一个币上。
"""
from __future__ import annotations

import http.client
import json
import re
import time
import urllib.error
import urllib.request
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

INFO_URL = "https://api.hyperliquid.xyz/info"
HISTORY_START = date(2025, 10, 13)
CANDLE_SOURCE = "hyperliquid_candleSnapshot"
SNAPSHOT_SOURCE = "hyperliquid_info_dayNtlVlm"

INDEX_EXACT = {
    "xyz:XYZ100",
    "vntl:MAG7",
    "vntl:SEMIS",
    "vntl:INFOTECH",
    "vntl:ROBOT",
    "vntl:NUCLEAR",
    "vntl:DEFENSE",
    "vntl:BIOTECH",
    "vntl:ENERGY",
    "km:US500",
    "km:USTECH",
    "km:USENERGY",
    "km:SMALL2000",
    "km:GLDMINE",
}
INDEX_SUFFIX = re.compile(r":(EWY|EWJ|USA500|USA100|JP225|JPN225|SP500|KR200|VIX|DXY|XLE|URNM)$")
COMMODITY_SUFFIX = re.compile(
    r":(COPPER|SILVER|GOLD|OIL|PLATINUM|PALLADIUM|WTI|USOIL|BRENTOIL|CL|NATGAS|URANIUM|ALUMINIUM|TTF|GAS)$"
)
FX_SUFFIX = re.compile(r":(JPY|EUR)$")
STOCK_PREFIX = re.compile(r"^(xyz|flx|km|cash):")
KNOWN_PREFIX = {"xyz", "flx", "vntl", "hyna", "km", "cash", "para"}
# 与旧 Dune hip3_by_market 的 Market 列对齐。
MARKET_LABEL = {
    "xyz": "trade.xyz",
    "flx": "Felix",
    "vntl": "Ventuals",
    "hyna": "hyENA",
    "km": "Markets",
    "mkts": "Markets",
    "cash": "Dreamcash",
    "para": "Paragon",
    "io": "EntropyIO",
    "abcd": "ABCDEx",
}
CRYPTO_EXACT = {"flx:XMR", "flx:BTC", "cash:BTC", "cash:ETH"}


def dune_day(day: date) -> str:
    return day.strftime("%Y-%m-%d 00:00:00.000 UTC")


def day_key(value: object) -> str:
    return str(value)[:10] if value else ""


def coin_symbol_of(coin: str) -> str:
    return coin.split(":", 1)[1] if ":" in coin else coin


def unified_symbol(coin_symbol: str) -> str:
    upper = coin_symbol.upper()
    if upper in {"CL", "OIL"}:
        return "WTI"
    if upper == "BZ":
        return "BRENTOIL"
    if upper == "SILVER":
        return "XAG"
    if upper == "GOLD":
        return "XAU"
    if upper in {"SP500", "US500", "USA500", "SPX500"}:
        return "SPX"
    if upper in {"US100", "USA100", "USTECH", "NAS100"}:
        return "NDX"
    if upper in {"JP225", "JPN225", "NIKJPY"}:
        return "Nikkei 225"
    return upper


def category_of(coin: str) -> str:
    if coin in INDEX_EXACT or INDEX_SUFFIX.search(coin):
        return "Indices/ETFs"
    if coin == "km:USBOND":
        return "Bonds"
    if COMMODITY_SUFFIX.search(coin):
        return "Commodities"
    if FX_SUFFIX.search(coin):
        return "FX"
    if coin.startswith("hyna") or coin.startswith("para") or coin in CRYPTO_EXACT:
        return "Crypto"
    if STOCK_PREFIX.match(coin) and coin != "flx:USDE":
        return "Stocks"
    if coin.startswith("vntl"):
        return "Pre-IPO"
    prefix = coin.split(":", 1)[0]
    if ":" in coin and prefix not in KNOWN_PREFIX:
        return "Stocks"
    return "Crypto"


def info(body: dict) -> object:
    data = json.dumps(body).encode("utf-8")
    last_error: Exception | None = None
    for attempt in range(4):
        req = urllib.request.Request(INFO_URL, data=data, headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=60) as resp:
                raw = resp.read()
            return json.loads(raw)
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code not in (429, 500, 502, 503):
                raise
            time.sleep(1.5 * (attempt + 1))
        except (
            urllib.error.URLError,
            TimeoutError,
            json.JSONDecodeError,
            http.client.IncompleteRead,
            ConnectionError,
            OSError,
        ) as exc:
            last_error = exc
            time.sleep(1.5 * (attempt + 1))
    raise RuntimeError(f"Hyperliquid info 失败: {last_error}")


def list_assets() -> list[tuple[str, dict]]:
    """返回 (coin, asset_ctx)。主 perp 盘口不在 HIP-3 里。"""
    dexes = info({"type": "perpDexs"})
    assets: list[tuple[str, dict]] = []
    if not isinstance(dexes, list):
        return assets
    for dex in dexes:
        if not isinstance(dex, dict) or not dex.get("name"):
            continue
        payload = info({"type": "metaAndAssetCtxs", "dex": dex["name"]})
        if not isinstance(payload, list) or len(payload) < 2:
            continue
        meta, ctxs = payload[0], payload[1]
        universe = meta.get("universe") if isinstance(meta, dict) else None
        if not isinstance(universe, list) or not isinstance(ctxs, list):
            continue
        for asset, ctx in zip(universe, ctxs):
            if isinstance(asset, dict) and isinstance(ctx, dict) and asset.get("name"):
                assets.append((str(asset["name"]), ctx))
        time.sleep(0.05)
    return assets


def _num(value: object) -> float:
    try:
        return float(value)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


def load_rows(path: Path) -> list[dict]:
    if not path.exists():
        return []
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = payload.get("data") if isinstance(payload, dict) else None
    return rows if isinstance(rows, list) else []


def update_hip3_by_symbol(out_dir: Path) -> None:
    dest = out_dir / "hip3_by_symbol.json"
    old_rows = load_rows(dest)
    today = datetime.now(timezone.utc).date()
    today_key = today.isoformat()
    # 滚动 24h 只代表取样当天。日期一过完,丢掉这份快照,改用已经收盘的日 K。
    history = [
        row for row in old_rows
        if not (
            row.get("source") == SNAPSHOT_SOURCE
            and day_key(row.get("Date")) < today_key
        )
    ]
    present = {day_key(row.get("Date")) for row in history}
    present.discard("")
    gap_start = date.fromisoformat(max(present)) + timedelta(days=1) if present else HISTORY_START

    last_oi: dict[str, float] = {}
    for row in sorted(history, key=lambda item: day_key(item.get("Date"))):
        symbol = row.get("Unified Symbol")
        oi = row.get("Open Interest")
        if isinstance(symbol, str) and isinstance(oi, (int, float)):
            last_oi[symbol] = float(oi)

    assets = list_assets()
    print(f"  hip3_by_symbol 官方接口 {len(assets)} 个币,缺口 {gap_start} → {today - timedelta(days=1)}", flush=True)

    candle_acc: dict[tuple, float] = {}
    if gap_start < today:
        start_ms = int(datetime(gap_start.year, gap_start.month, gap_start.day, tzinfo=timezone.utc).timestamp() * 1000)
        end_ms = int(datetime(today.year, today.month, today.day, tzinfo=timezone.utc).timestamp() * 1000)
        for index, (coin, _ctx) in enumerate(assets, 1):
            try:
                candles = info({
                    "type": "candleSnapshot",
                    "req": {"coin": coin, "interval": "1d", "startTime": start_ms, "endTime": end_ms},
                })
            except (urllib.error.URLError, RuntimeError, TimeoutError) as exc:
                print(f"    candle {coin} 跳过: {exc}", flush=True)
                continue
            if isinstance(candles, list):
                for candle in candles:
                    if not isinstance(candle, dict):
                        continue
                    opened = datetime.fromtimestamp(int(candle["t"]) / 1000, timezone.utc).date()
                    if opened < gap_start or opened >= today:
                        continue
                    symbol = coin_symbol_of(coin)
                    key = (opened, symbol, unified_symbol(symbol), category_of(coin))
                    candle_acc[key] = candle_acc.get(key, 0.0) + _num(candle.get("v")) * _num(candle.get("c"))
            if index % 50 == 0:
                print(f"    candles {index}/{len(assets)}", flush=True)
            time.sleep(0.08)

    candle_rows = []
    for (opened, symbol, unified, category), volume in candle_acc.items():
        if volume <= 0 and unified not in last_oi:
            continue
        candle_rows.append({
            "Date": dune_day(opened),
            "Coin": symbol,
            "Unified Symbol": unified,
            "Category": category,
            "Daily Volume": volume,
            "Open Interest": last_oi.get(unified),
            "source": CANDLE_SOURCE,
        })

    snapshot_acc: dict[tuple, list[float]] = {}
    for coin, ctx in assets:
        volume = _num(ctx.get("dayNtlVlm"))
        oi = _num(ctx.get("openInterest")) * _num(ctx.get("markPx"))
        if volume <= 0 and oi <= 0:
            continue
        symbol = coin_symbol_of(coin)
        key = (symbol, unified_symbol(symbol), category_of(coin))
        slot = snapshot_acc.setdefault(key, [0.0, 0.0])
        slot[0] += volume
        slot[1] += oi

    kept = [row for row in history if day_key(row.get("Date")) != today_key]
    kept_days = {day_key(row.get("Date")) for row in kept}
    candle_rows = [row for row in candle_rows if day_key(row.get("Date")) not in kept_days]
    snapshot_rows = [
        {
            "Date": dune_day(today),
            "Coin": symbol,
            "Unified Symbol": unified,
            "Category": category,
            "Daily Volume": volume,
            "Open Interest": oi,
            "source": SNAPSHOT_SOURCE,
        }
        for (symbol, unified, category), (volume, oi) in snapshot_acc.items()
    ]
    data = kept + candle_rows + snapshot_rows
    data.sort(key=lambda row: (day_key(row.get("Date")), str(row.get("Unified Symbol") or "")))

    payload = {
        "code": "0",
        "msg": "success",
        "query_id": None,
        "name": "hip3_by_symbol",
        "description": "Hyperliquid HIP-3 按具体资产分类的交易量和持仓量",
        "source_url": "https://api.hyperliquid.xyz/info",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "execution_id": None,
        "execution_ended_at": None,
        "executed_by_us": False,
        "row_count": len(data),
        "columns": ["Date", "Coin", "Unified Symbol", "Category", "Daily Volume", "Open Interest"],
        "snapshot_note": "当天 source=hyperliquid_info_dayNtlVlm 是取样时的滚动 24 小时成交额;更早的缺口来自 1 日 K 线",
        "data": data,
    }
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
    tmp.replace(dest)
    print(f"    rows={len(data)} candle_days={len({day_key(r['Date']) for r in candle_rows})} snapshot={len(snapshot_rows)}", flush=True)
    rebuild_hip3_aggregates(out_dir)


def _write_payload(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        json.dump(payload, handle, ensure_ascii=False, separators=(",", ":"))
    tmp.replace(path)


def _market_of(coin: object) -> str:
    if not isinstance(coin, str) or not coin or ":" not in coin:
        return ""
    prefix = coin.split(":", 1)[0]
    return MARKET_LABEL.get(prefix, prefix)


def rebuild_hip3_aggregates(out_dir: Path) -> None:
    """用按币种日序列重算总览和类别表。

    ASXN 的 dataset_hyperliquid_daily_metrics 现在执行结果是 0 行，Dune 小表补不出来。
    按币种文件来自官方 K 线，9 月 21 日与旧总览逐项对齐，所以这里按日加总。
    部署市场表由 rebuild_hip3_by_market 单独拉官方日 K（Coin 带 dex 前缀）。
    当天滚动 24h 快照不进这两张表。日 K 补上的持仓是该资产上一笔已知持仓，不是当天实测。
    """
    rows = load_rows(out_dir / "hip3_by_symbol.json")
    today = datetime.now(timezone.utc).date().isoformat()
    by_day: dict[str, list[float]] = {}
    by_cat: dict[tuple[str, str], float] = {}
    for row in rows:
        if row.get("source") == SNAPSHOT_SOURCE:
            continue
        day = day_key(row.get("Date"))
        if not day or day >= today:
            continue
        volume = _num(row.get("Daily Volume"))
        slot = by_day.setdefault(day, [0.0, 0.0, 0.0])
        slot[0] += volume
        oi = row.get("Open Interest")
        if isinstance(oi, (int, float)):
            slot[1] += float(oi)
            slot[2] += 1
        category = row.get("Category")
        if isinstance(category, str) and category:
            by_cat[(day, category)] = by_cat.get((day, category), 0.0) + volume

    if not by_day:
        raise RuntimeError("hip3_by_symbol 没有可汇总的完整交易日")

    check_day = "2026-09-21"
    overview_path = out_dir / "hip3_overview.json"
    previous = load_rows(overview_path)
    for row in previous:
        if day_key(row.get("time")) != check_day:
            continue
        old_vol = row.get("Daily Volume")
        new_vol = by_day.get(check_day, [None])[0]
        if isinstance(old_vol, (int, float)) and isinstance(new_vol, (int, float)):
            if abs(float(old_vol) - float(new_vol)) > 1.0:
                raise RuntimeError(
                    f"{check_day} 总览成交量对不上: 旧 {old_vol} 新 {new_vol}，拒绝覆盖"
                )
        break

    days = sorted(by_day)
    cum = 0.0
    overview_rows = []
    for day in days:
        volume, oi, oi_n = by_day[day]
        cum += volume
        overview_rows.append({
            "time": dune_day(date.fromisoformat(day)),
            "Daily Volume": volume,
            "Open Interest": oi if oi_n else None,
            "Cum. Volume": cum,
        })
    overview_rows.reverse()

    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    backup = overview_path.with_name(overview_path.name + f".bak-{stamp}")
    if overview_path.exists() and not backup.exists():
        backup.write_bytes(overview_path.read_bytes())

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_payload(overview_path, {
        "code": "0",
        "msg": "success",
        "query_id": None,
        "name": "hip3_overview",
        "description": "Hyperliquid HIP-3 整体交易量和持仓量（由官方按币种日序列加总）",
        "source_url": "https://api.hyperliquid.xyz/info",
        "source": "hyperliquid_hip3_by_symbol",
        "updated_at": now,
        "executed_by_us": False,
        "row_count": len(overview_rows),
        "columns": ["time", "Daily Volume", "Open Interest", "Cum. Volume"],
        "oi_note": "日 K 补齐的日期，持仓沿用该资产上一笔已知持仓；当天滚动 24h 不计入",
        "data": overview_rows,
    })
    print(
        f"    hip3_overview {days[0]} → {days[-1]} rows={len(overview_rows)}",
        flush=True,
    )

    category_rows = [
        {
            "Date": dune_day(date.fromisoformat(day)),
            "Category": category,
            "Daily Volume": volume,
        }
        for (day, category), volume in sorted(by_cat.items())
    ]
    category_rows.reverse()
    category_path = out_dir / "hip3_by_category.json"
    category_backup = category_path.with_name(category_path.name + f".bak-{stamp}")
    if category_path.exists() and not category_backup.exists():
        category_backup.write_bytes(category_path.read_bytes())
    _write_payload(category_path, {
        "code": "0",
        "msg": "success",
        "query_id": None,
        "name": "hip3_by_category",
        "description": "Hyperliquid HIP-3 按资产类别分类交易量（由官方按币种日序列加总）",
        "source_url": "https://api.hyperliquid.xyz/info",
        "source": "hyperliquid_hip3_by_symbol",
        "updated_at": now,
        "executed_by_us": False,
        "row_count": len(category_rows),
        "columns": ["Date", "Category", "Daily Volume"],
        "data": category_rows,
    })
    print(f"    hip3_by_category rows={len(category_rows)}", flush=True)


def rebuild_hip3_by_market(out_dir: Path) -> None:
    """按部署市场重算。Coin 必须带 dex 前缀；按币种文件已去掉前缀，所以直接拉官方日 K。"""
    today = datetime.now(timezone.utc).date()
    assets = list_assets()
    if not assets:
        raise RuntimeError("没有 HIP-3 资产，无法重算市场表")
    start_ms = int(datetime(HISTORY_START.year, HISTORY_START.month, HISTORY_START.day, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(datetime(today.year, today.month, today.day, tzinfo=timezone.utc).timestamp() * 1000)
    by_mkt: dict[tuple[str, str], float] = {}
    print(f"  hip3_by_market 官方日 K {len(assets)} 个币 {HISTORY_START} → {today - timedelta(days=1)}", flush=True)
    for index, (coin, _ctx) in enumerate(assets, 1):
        market = _market_of(coin)
        if not market:
            continue
        try:
            candles = info({
                "type": "candleSnapshot",
                "req": {"coin": coin, "interval": "1d", "startTime": start_ms, "endTime": end_ms},
            })
        except (urllib.error.URLError, RuntimeError, TimeoutError) as exc:
            print(f"    candle {coin} 跳过: {exc}", flush=True)
            continue
        if isinstance(candles, list):
            for candle in candles:
                if not isinstance(candle, dict):
                    continue
                opened = datetime.fromtimestamp(int(candle["t"]) / 1000, timezone.utc).date()
                if opened < HISTORY_START or opened >= today:
                    continue
                volume = _num(candle.get("v")) * _num(candle.get("c"))
                if volume <= 0:
                    continue
                key = (opened.isoformat(), market)
                by_mkt[key] = by_mkt.get(key, 0.0) + volume
        if index % 40 == 0:
            print(f"    candles {index}/{len(assets)}", flush=True)
        time.sleep(0.08)

    if not by_mkt:
        raise RuntimeError("官方日 K 没有可汇总的市场成交")

    check_day = "2026-09-21"
    old_rows = load_rows(out_dir / "hip3_by_market.json")
    old_by = {}
    for row in old_rows:
        if day_key(row.get("Date")) != check_day:
            continue
        market = row.get("Market")
        vol = row.get("Daily Volume")
        if isinstance(market, str) and isinstance(vol, (int, float)):
            old_by[market] = float(vol)
    if old_by:
        new_by = {
            market: volume
            for (day, market), volume in by_mkt.items()
            if day == check_day
        }
        for market, old_vol in old_by.items():
            new_vol = new_by.get(market, 0.0)
            if abs(old_vol - new_vol) > max(1.0, abs(old_vol) * 0.05):
                raise RuntimeError(
                    f"{check_day} 市场 {market} 对不上: 旧 {old_vol} 新 {new_vol}，拒绝覆盖"
                )

    running: dict[str, float] = {}
    market_rows = []
    for (day, market), volume in sorted(by_mkt.items()):
        running[market] = running.get(market, 0.0) + volume
        market_rows.append({
            "Date": dune_day(date.fromisoformat(day)),
            "Market": market,
            "Daily Volume": volume,
            "Open Interest": None,
            "Cum. Volume": running[market],
        })
    market_rows.reverse()
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d")
    market_path = out_dir / "hip3_by_market.json"
    market_backup = market_path.with_name(market_path.name + f".bak-{stamp}")
    if market_path.exists() and not market_backup.exists():
        market_backup.write_bytes(market_path.read_bytes())
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    last_day = max((day for day, _market in by_mkt), default="")
    _write_payload(market_path, {
        "code": "0",
        "msg": "success",
        "query_id": None,
        "name": "hip3_by_market",
        "description": "Hyperliquid HIP-3 按部署市场分类的交易量（由官方日 K 按 dex 前缀加总）",
        "source_url": "https://api.hyperliquid.xyz/info",
        "source": "hyperliquid_candleSnapshot",
        "updated_at": now,
        "executed_by_us": False,
        "row_count": len(market_rows),
        "columns": ["Date", "Market", "Daily Volume", "Open Interest", "Cum. Volume"],
        "oi_note": "官方日 K 不含持仓，Open Interest 留空",
        "data": market_rows,
    })
    print(f"    hip3_by_market {last_day} rows={len(market_rows)} markets={sorted(running)}", flush=True)


# Dune 8077513 停在这一天。这一天官方主盘日 K 名义成交额与 Crypto 成交量相差约 1.3%。
CRYPTO_ANCHOR_DAY = "2026-09-21"
CRYPTO_ANCHOR_TOLERANCE = 0.05
CORE_VOLUME_CACHE = "crypto_core_daily_volume.json"


def _core_coins() -> list[str]:
    meta = info({"type": "meta"})
    universe = meta.get("universe") if isinstance(meta, dict) else None
    coins: list[str] = []
    if not isinstance(universe, list):
        return coins
    for asset in universe:
        if not isinstance(asset, dict):
            continue
        name = asset.get("name")
        if isinstance(name, str) and name and ":" not in name:
            coins.append(name)
    return coins


def _core_daily_notional(start: date, end_exclusive: date) -> dict[str, float]:
    """主盘永续日 K 的收盘价 × 成交量。end_exclusive 当天不计入。"""
    coins = _core_coins()
    if not coins:
        raise RuntimeError("官方 meta 没有主盘永续")
    start_ms = int(datetime(start.year, start.month, start.day, tzinfo=timezone.utc).timestamp() * 1000)
    end_ms = int(datetime(end_exclusive.year, end_exclusive.month, end_exclusive.day, tzinfo=timezone.utc).timestamp() * 1000)
    totals: dict[str, float] = {}
    failed = 0
    print(f"  crypto 主盘日 K {len(coins)} 个币 {start} → {end_exclusive - timedelta(days=1)}", flush=True)
    for index, coin in enumerate(coins, 1):
        try:
            candles = info({
                "type": "candleSnapshot",
                "req": {"coin": coin, "interval": "1d", "startTime": start_ms, "endTime": end_ms},
            })
        except (urllib.error.URLError, RuntimeError, TimeoutError, json.JSONDecodeError) as exc:
            failed += 1
            print(f"    candle {coin} 跳过: {exc}", flush=True)
            time.sleep(1.0)
            continue
        if isinstance(candles, list):
            for candle in candles:
                if not isinstance(candle, dict):
                    continue
                opened = datetime.fromtimestamp(int(candle.get("t") or 0) / 1000, timezone.utc).date()
                if opened < start or opened >= end_exclusive:
                    continue
                volume = _num(candle.get("v")) * _num(candle.get("c"))
                if volume <= 0:
                    continue
                key = opened.isoformat()
                totals[key] = totals.get(key, 0.0) + volume
        if index % 40 == 0:
            print(f"    crypto candles {index}/{len(coins)}", flush=True)
        time.sleep(1.0)
    if failed:
        print(f"    crypto 日 K 失败 {failed}/{len(coins)}", flush=True)
    return totals


def _load_volume_cache(path: Path) -> dict[str, float]:
    if not path.exists():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    raw = payload.get("notional") if isinstance(payload, dict) else None
    if not isinstance(raw, dict):
        return {}
    out: dict[str, float] = {}
    for day, volume in raw.items():
        if isinstance(day, str) and isinstance(volume, (int, float)):
            out[day] = float(volume)
    return out


def _save_volume_cache(path: Path, notional: dict[str, float]) -> None:
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    _write_payload(path, {
        "source": "hyperliquid_candleSnapshot",
        "updated_at": now,
        "notional": {day: notional[day] for day in sorted(notional)},
    })


def extend_hip3_and_crypto(out_dir: Path) -> None:
    """把 HIP-3 与 Crypto 的成交量续到最近一个完整日。

    2026-09-21 及以前沿用 Dune 8077513，持仓也留在这些行里。
    之后 HIP-3 成交量用官方按币种加总，Crypto 成交量用主盘日 K。
    官方接口没有历史持仓，新行的 Open Interest 留空，不编造。
    锚点日对不上就拒绝续写。
    """
    path = out_dir / "hip3_and_crypto.json"
    if not path.exists():
        raise RuntimeError("没有 hip3_and_crypto.json，无法保留 9 月 21 日之前的持仓")
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise RuntimeError(f"hip3_and_crypto.json 读不了: {exc}") from exc
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("hip3_and_crypto.json 没有历史行")

    hip3_vol: dict[str, float] = {}
    for row in load_rows(out_dir / "hip3_overview.json"):
        day = day_key(row.get("time"))
        volume = row.get("Daily Volume")
        if day and isinstance(volume, (int, float)):
            hip3_vol[day] = float(volume)
    if not hip3_vol or max(hip3_vol) <= CRYPTO_ANCHOR_DAY:
        print("    hip3_and_crypto 总览没有锚点之后的成交量，不续写", flush=True)
        return

    today = datetime.now(timezone.utc).date()
    yesterday = today - timedelta(days=1)
    anchor = date.fromisoformat(CRYPTO_ANCHOR_DAY)
    cache_path = out_dir.parent / CORE_VOLUME_CACHE
    notional = _load_volume_cache(cache_path)
    refetch_from = anchor
    recent = yesterday - timedelta(days=2)
    if notional.get(CRYPTO_ANCHOR_DAY) and recent > anchor:
        refetch_from = recent
    fresh = _core_daily_notional(refetch_from, today)
    notional.update(fresh)
    if notional:
        _save_volume_cache(cache_path, notional)

    historical: list[dict] = []
    anchor_crypto: float | None = None
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = day_key(row.get("Date"))
        if not day or day > CRYPTO_ANCHOR_DAY:
            continue
        historical.append(row)
        if day == CRYPTO_ANCHOR_DAY and row.get("Category") == "Crypto":
            volume = row.get("Daily Volume")
            if isinstance(volume, (int, float)):
                anchor_crypto = float(volume)
    candle_anchor = notional.get(CRYPTO_ANCHOR_DAY)
    if anchor_crypto is None or not candle_anchor:
        raise RuntimeError(
            f"{CRYPTO_ANCHOR_DAY} 缺少对照: Dune Crypto={anchor_crypto} 日 K={candle_anchor}"
        )
    gap = abs(candle_anchor - anchor_crypto) / anchor_crypto
    print(
        f"    {CRYPTO_ANCHOR_DAY} Crypto 日 K {candle_anchor:.2f} / Dune {anchor_crypto:.2f} = {gap:.2%}",
        flush=True,
    )
    if gap > CRYPTO_ANCHOR_TOLERANCE:
        raise RuntimeError(
            f"{CRYPTO_ANCHOR_DAY} Crypto 成交量对不上(差 {gap:.2%})，拒绝续写"
        )

    extended: list[dict] = []
    day = anchor + timedelta(days=1)
    while day < today:
        key = day.isoformat()
        crypto = notional.get(key)
        hip3 = hip3_vol.get(key)
        if crypto and hip3 is not None and hip3 > 0:
            stamp = dune_day(day)
            extended.append({
                "Category": "Crypto",
                "Daily Volume": crypto,
                "Date": stamp,
                "Open Interest": None,
            })
            extended.append({
                "Category": "HIP-3",
                "Daily Volume": hip3,
                "Date": stamp,
                "Open Interest": None,
            })
        day += timedelta(days=1)
    if not extended:
        print("    hip3_and_crypto 没有可续写的完整交易日", flush=True)
        return

    combined = historical + extended
    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    last_day = day_key(extended[-1].get("Date"))
    backup = path.with_name(path.name + f".bak-{datetime.now(timezone.utc).strftime('%Y%m%d')}")
    if not backup.exists():
        backup.write_bytes(path.read_bytes())
    written = dict(payload)
    written.update({
        "query_id": payload.get("query_id"),
        "name": "hip3_and_crypto",
        "description": "Hyperliquid HIP-3 和 Crypto 分类交易量；2026-09-22 起成交量改由官方日 K 续写",
        "source_url": "https://api.hyperliquid.xyz/info",
        "source": "dune_8077513+hyperliquid_candleSnapshot",
        "updated_at": now,
        "executed_by_us": False,
        "row_count": len(combined),
        "columns": ["Category", "Daily Volume", "Date", "Open Interest"],
        "volume_note": (
            "2026-09-21 及以前是 Dune 8077513。"
            "之后 Crypto 为主盘永续日 K 收盘价×成交量，HIP-3 为官方按币种加总；"
            f"锚点日两者相差 {gap:.2%}。"
        ),
        "oi_note": "2026-09-22 起官方接口没有历史持仓，Open Interest 留空，页面不展示持仓对比",
        "data": combined,
    })
    _write_payload(path, written)
    print(
        f"    hip3_and_crypto {CRYPTO_ANCHOR_DAY} → {last_day} rows={len(combined)}",
        flush=True,
    )
