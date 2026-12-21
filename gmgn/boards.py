#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""GMGN 免费只读榜，补在 24h 成交榜旁边。

已接成交榜仍走 download.py，这里不改那份快照。
只读、用现有 Key 就能拉的接口：
  POST /v1/trenches
  POST /v1/market/hot_searches
  POST /v1/market/token_signal
  GET  /v1/cooking/statistics
  POST /v1/callout/global
  GET  /v1/user/kol
  GET  /v1/user/smartmoney
  以及热搜第一名的 info / security / pool / kline / holders / traders / search

钱包签名、下单、发币不拉。
输出：output/json/gmgn_boards.json
"""
from __future__ import annotations

import json
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from download import (  # noqa: E402
    API_BASE,
    HTTP_TIMEOUT,
    USER_AGENT,
    _build_opener,
    api_key,
    load_env_file,
    now_utc_iso,
)

OUT_PATH = HERE / "output" / "json" / "gmgn_boards.json"
CHAIN = "sol"
LIMIT = 12


def _num(value: Any) -> float | None:
    if isinstance(value, bool) or value is None:
        return None
    if isinstance(value, (int, float)):
        return float(value) if value == value else None
    if isinstance(value, str):
        try:
            return float(value)
        except ValueError:
            return None
    return None


def _int(value: Any) -> int | None:
    num = _num(value)
    if num is None:
        return None
    return int(num)


def _text(value: Any, limit: int = 80) -> str:
    if not isinstance(value, str):
        return ""
    text = " ".join(value.split())
    return text[:limit]


def unwrap(payload: Any) -> Any:
    node = payload
    for _ in range(4):
        if not isinstance(node, dict):
            break
        code = node.get("code")
        if code not in (0, "0", None):
            raise RuntimeError(f"code={code} msg={node.get('message') or node.get('msg')}")
        inner = node.get("data")
        if isinstance(inner, (dict, list)):
            node = inner
            continue
        break
    return node


def request_json(method: str, path: str, query: dict[str, Any] | None = None, body: dict[str, Any] | None = None) -> Any:
    opener = _build_opener()
    last_err: Exception | None = None
    for i in range(4):
        params = {k: str(v) for k, v in (query or {}).items()}
        url = f"{API_BASE}{path}"
        if params:
            url = f"{url}?{urllib.parse.urlencode(params)}"
        data = None if body is None else json.dumps(body).encode()
        # timestamp 由 download.http_get_json 重签；这里 POST 也要每次重签，所以自己组请求。
        parsed = urllib.parse.urlparse(url)
        q = urllib.parse.parse_qs(parsed.query, keep_blank_values=True)
        q["timestamp"] = [str(int(time.time()))]
        import uuid

        q["client_id"] = [str(uuid.uuid4())]
        fresh = urllib.parse.urlunparse(
            parsed._replace(query=urllib.parse.urlencode({k: v[0] for k, v in q.items()}))
        )
        req = urllib.request.Request(
            fresh,
            data=data,
            headers={
                "X-APIKEY": api_key(),
                "User-Agent": USER_AGENT,
                "Accept": "application/json",
                "Content-Type": "application/json",
            },
            method=method,
        )
        try:
            with opener.open(req, timeout=HTTP_TIMEOUT) as resp:
                return unwrap(json.loads(resp.read().decode("utf-8", errors="replace")))
        except urllib.error.HTTPError as exc:
            last_err = exc
            wait = 8.0 * (i + 1) if exc.code == 429 else 1.5 * (i + 1)
            time.sleep(wait)
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, RuntimeError) as exc:
            last_err = exc
            time.sleep(1.5 * (i + 1))
    raise RuntimeError(f"{method} {path} failed: {last_err}")


def token_row(item: dict[str, Any], stage: str = "") -> dict[str, Any]:
    return {
        "stage": stage,
        "symbol": _text(item.get("symbol") or item.get("token_symbol"), 32),
        "name": _text(item.get("name") or item.get("token_name"), 48),
        "address": _text(item.get("address") or item.get("token_address"), 80),
        "platform": _text(item.get("launchpad_platform") or item.get("launchpad"), 32),
        "market_cap": _num(item.get("usd_market_cap") or item.get("market_cap") or item.get("marketcap")),
        "volume": _num(item.get("volume") or item.get("volume_24h")),
        "liquidity": _num(item.get("liquidity")),
        "holders": _int(item.get("holder_count")),
        "swaps": _int(item.get("swaps") or item.get("swaps_24h")),
        "price": _num(item.get("price")),
        "change_pct": _num(item.get("price_change_percent")),
        "top10_rate": _num(item.get("top_10_holder_rate")),
    }


def trade_row(item: dict[str, Any]) -> dict[str, Any]:
    token = item.get("base_token") if isinstance(item.get("base_token"), dict) else {}
    maker = _text(item.get("maker"), 80)
    return {
        "symbol": _text(token.get("symbol"), 32),
        "side": _text(item.get("side"), 8),
        "amount_usd": _num(item.get("amount_usd")),
        "price": _num(item.get("price_usd")),
        "timestamp": _int(item.get("timestamp")),
        "maker": maker[:6] + "…" + maker[-4:] if len(maker) > 12 else maker,
    }


def callout_row(item: dict[str, Any]) -> dict[str, Any]:
    thesis = item.get("call_thesis") if isinstance(item.get("call_thesis"), dict) else {}
    translation = thesis.get("translation_content") if isinstance(thesis.get("translation_content"), dict) else {}
    text = _text(translation.get("zh_hans") or thesis.get("source_content"), 60)
    address = _text(item.get("call_token"), 80)
    return {
        "address": address[:6] + "…" + address[-4:] if len(address) > 12 else address,
        "market_cap": _num(item.get("call_mc")),
        "pnl": _num(item.get("call_unrealized_profit_pnl")),
        "timestamp": _int(item.get("create_time")),
        "thesis": text,
    }


def fetch_trenches() -> list[dict[str, Any]]:
    section = {"filters": ["offchain", "onchain"], "launchpad_platform_v2": True, "limit": LIMIT}
    data = request_json(
        "POST",
        "/v1/trenches",
        {"chain": CHAIN},
        {"version": "v2", "new_creation": section, "near_completion": section, "completed": section},
    )
    if not isinstance(data, dict):
        return []
    rows: list[dict[str, Any]] = []
    mapping = (
        ("new_creation", "new"),
        ("near_completion", "near"),
        ("pump", "near"),
        ("completed", "completed"),
    )
    seen = set()
    for key, stage in mapping:
        items = data.get(key)
        if not isinstance(items, list):
            continue
        for item in items[:LIMIT]:
            if not isinstance(item, dict):
                continue
            row = token_row(item, stage)
            mark = (stage, row["address"])
            if mark in seen:
                continue
            seen.add(mark)
            rows.append(row)
    return rows


def fetch_hot() -> list[dict[str, Any]]:
    data = request_json(
        "POST",
        "/v1/market/hot_searches",
        None,
        {"params": [{"label": "hot-search", "chain": CHAIN, "interval": "24h", "limit": LIMIT}]},
    )
    groups = data if isinstance(data, list) else []
    tokens: list[Any] = []
    for group in groups:
        if isinstance(group, dict) and isinstance(group.get("tokens"), list):
            tokens.extend(group["tokens"])
    return [token_row(item) for item in tokens[:LIMIT] if isinstance(item, dict)]


def fetch_signals() -> list[dict[str, Any]]:
    data = request_json("POST", "/v1/market/token_signal", None, {"chain": CHAIN, "groups": [{}]})
    rows = []
    for item in (data if isinstance(data, list) else [])[:LIMIT]:
        if not isinstance(item, dict):
            continue
        nested = item.get("data") if isinstance(item.get("data"), dict) else {}
        rows.append(
            {
                "symbol": _text(nested.get("symbol"), 32),
                "name": _text(nested.get("name"), 48),
                "address": _text(item.get("token_address") or nested.get("address"), 80),
                "signal_type": _int(item.get("signal_type")),
                "market_cap": _num(item.get("market_cap")),
                "trigger_mc": _num(item.get("trigger_mc")),
                "ath": _num(item.get("ath")),
                "timestamp": _int(item.get("trigger_at")),
                "times": _int(item.get("signal_times")),
            }
        )
    return rows


def fetch_cooking() -> list[dict[str, Any]]:
    data = request_json("GET", "/v1/cooking/statistics", None, None)
    rows = []
    for item in data if isinstance(data, list) else []:
        if not isinstance(item, dict):
            continue
        count = _int(item.get("token_count")) or 0
        if count <= 0:
            continue
        rows.append({"platform": _text(item.get("launchapd") or item.get("launchpad"), 32), "tokens": count})
    rows.sort(key=lambda row: row["tokens"], reverse=True)
    return rows[:16]


def fetch_callouts() -> list[dict[str, Any]]:
    data = request_json("POST", "/v1/callout/global", None, {"chains": [CHAIN], "limit": LIMIT})
    items = data.get("list") if isinstance(data, dict) else None
    return [callout_row(item) for item in (items or [])[:LIMIT] if isinstance(item, dict)]


def fetch_trades(path: str) -> list[dict[str, Any]]:
    data = request_json("GET", path, {"chain": CHAIN, "limit": str(LIMIT)}, None)
    items = data.get("list") if isinstance(data, dict) else data
    return [trade_row(item) for item in (items or [])[:LIMIT] if isinstance(item, dict)]


def _pick(source: dict[str, Any], *path: str) -> Any:
    node: Any = source
    for key in path:
        if not isinstance(node, dict):
            return None
        node = node.get(key)
    return node


def fetch_focus(address: str, symbol: str) -> dict[str, Any]:
    info = request_json("GET", "/v1/token/info", {"chain": CHAIN, "address": address}, None)
    time.sleep(1.2)
    security = request_json("GET", "/v1/token/security", {"chain": CHAIN, "address": address}, None)
    time.sleep(1.2)
    pool = request_json("GET", "/v1/token/pool_info", {"chain": CHAIN, "address": address}, None)
    time.sleep(1.2)
    kline = request_json(
        "GET",
        "/v1/market/token_kline",
        {"chain": CHAIN, "address": address, "resolution": "5m"},
        None,
    )
    time.sleep(1.2)
    holders = request_json(
        "GET",
        "/v1/market/token_top_holders",
        {"chain": CHAIN, "address": address, "limit": "8"},
        None,
    )
    time.sleep(1.2)
    traders = request_json(
        "GET",
        "/v1/market/token_top_traders",
        {"chain": CHAIN, "address": address, "limit": "8"},
        None,
    )
    time.sleep(1.2)
    search = request_json("GET", "/v1/market/search", {"q": symbol or address, "chain": CHAIN}, None)
    info = info if isinstance(info, dict) else {}
    security = security if isinstance(security, dict) else {}
    pool = pool if isinstance(pool, dict) else {}
    stat = info.get("stat") if isinstance(info.get("stat"), dict) else {}
    candles_raw = kline.get("list") if isinstance(kline, dict) else kline
    if not isinstance(candles_raw, list) and isinstance(kline, dict):
        candles_raw = kline.get("kline") or kline.get("data") or []
    candles = []
    for item in (candles_raw if isinstance(candles_raw, list) else [])[-8:]:
        if not isinstance(item, dict):
            continue
        candles.append(
            {
                "time": _int(item.get("time") or item.get("timestamp") or item.get("t")),
                "close": _num(item.get("close") or item.get("c")),
                "volume": _num(item.get("volume") or item.get("v")),
            }
        )
    holder_rows = holders.get("list") if isinstance(holders, dict) else holders
    holder_out = []
    for item in (holder_rows if isinstance(holder_rows, list) else [])[:8]:
        if not isinstance(item, dict):
            continue
        addr = _text(item.get("address") or item.get("wallet_address") or item.get("account_address"), 80)
        holder_out.append(
            {
                "address": addr[:6] + "…" + addr[-4:] if len(addr) > 12 else addr,
                "rate": _num(item.get("amount_percentage") or item.get("hold_rate") or item.get("percentage")),
                "usd": _num(item.get("usd_value") or item.get("amount_usd")),
            }
        )
    trader_rows = traders.get("list") if isinstance(traders, dict) else traders
    trader_out = []
    for item in (trader_rows if isinstance(trader_rows, list) else [])[:8]:
        if not isinstance(item, dict):
            continue
        addr = _text(item.get("address") or item.get("account_address") or item.get("wallet_address"), 80)
        trader_out.append(
            {
                "address": addr[:6] + "…" + addr[-4:] if len(addr) > 12 else addr,
                "profit": _num(item.get("profit") or item.get("realized_profit")),
                "buys": _int(item.get("buy_tx_count_cur") or item.get("buy_tx_count") or item.get("buys")),
                "sells": _int(item.get("sell_tx_count_cur") or item.get("sell_tx_count") or item.get("sells")),
            }
        )
    search_rows = []
    search_list = None
    if isinstance(search, dict):
        search_list = search.get("coins") or search.get("tokens") or search.get("list")
    elif isinstance(search, list):
        search_list = search
    for item in (search_list if isinstance(search_list, list) else [])[:5]:
        if isinstance(item, dict):
            search_rows.append(token_row(item))
    return {
        "symbol": _text(info.get("symbol") or symbol, 32),
        "name": _text(info.get("name"), 48),
        "address": address,
        "price": _num(_pick(info, "price", "price") if isinstance(info.get("price"), dict) else info.get("price")),
        "liquidity": _num(_pick(info, "pool", "liquidity") or info.get("liquidity") or _pick(pool, "liquidity")),
        "holders": _int(info.get("holder_count") or stat.get("holder_count")),
        "top10_rate": _num(stat.get("top_10_holder_rate") or info.get("top_10_holder_rate") or security.get("top_10_holder_rate")),
        "honeypot": _text(security.get("is_honeypot"), 8),
        "buy_tax": _num(security.get("buy_tax")),
        "sell_tax": _num(security.get("sell_tax")),
        "rug_ratio": _num(security.get("rug_ratio")),
        "candles": candles,
        "holders_top": holder_out,
        "traders_top": trader_out,
        "search": search_rows,
    }


def main() -> int:
    load_env_file(HERE.parent / ".env")
    errors: list[str] = []
    board: dict[str, Any] = {
        "fetched_at": now_utc_iso(),
        "source": "openapi.gmgn.ai",
        "chain": CHAIN,
        "trenches": [],
        "hot": [],
        "signals": [],
        "cooking": [],
        "callouts": [],
        "kol": [],
        "smart": [],
        "focus": None,
        "errors": errors,
    }
    steps: list[tuple[str, Any]] = [
        ("trenches", fetch_trenches),
        ("hot", fetch_hot),
        ("signals", fetch_signals),
        ("cooking", fetch_cooking),
        ("callouts", fetch_callouts),
        ("kol", lambda: fetch_trades("/v1/user/kol")),
        ("smart", lambda: fetch_trades("/v1/user/smartmoney")),
    ]
    for name, fn in steps:
        try:
            board[name] = fn()
            print(f"[gmgn-boards] {name} {len(board[name])}")
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{name}: {exc}")
            print(f"[gmgn-boards] {name} failed: {exc}")
        time.sleep(1.2)
    hot = board["hot"]
    if hot and hot[0].get("address"):
        try:
            board["focus"] = fetch_focus(hot[0]["address"], hot[0].get("symbol") or "")
            focus = board["focus"]
            print(
                f"[gmgn-boards] focus {focus.get('symbol')} "
                f"holders={len(focus.get('holders_top') or [])} "
                f"candles={len(focus.get('candles') or [])} "
                f"search={len(focus.get('search') or [])}"
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"focus: {exc}")
            print(f"[gmgn-boards] focus failed: {exc}")
    if not any(board[key] for key in ("trenches", "hot", "signals", "cooking", "callouts", "kol", "smart")):
        raise SystemExit("GMGN 公开榜全部失败")
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(board, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OUT_PATH)
    print(f"[gmgn-boards] wrote {OUT_PATH}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
