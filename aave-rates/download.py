#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Aave v3 以太坊主池利率。

官方 GraphQL https://api.v3.aave.com/graphql
只取主池 AaveV3Ethereum 的 WETH、USDC、USDT、WBTC。
年化是近一年日均。可借流动性和利用率是当前快照，官方没有这两项的历史。

不改月末规模、V4 存款、池内 WETH，也不发 Lark。
"""
from __future__ import annotations

import json
import time
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OUT = HERE / "output" / "json" / "aave_rates.json"
GQL = "https://api.v3.aave.com/graphql"
MARKET = "0x87870Bca3F3fD6335C3F4ce8392D69350B4fA4E2"
SYMBOLS = ("WETH", "USDC", "USDT", "WBTC")
UA = {"User-Agent": "dashboard-data/aave-rates", "Content-Type": "application/json"}


def gql(query: str) -> dict[str, Any]:
    req = urllib.request.Request(GQL, data=json.dumps({"query": query}).encode(), headers=UA)
    with urllib.request.urlopen(req, timeout=60) as resp:
        doc = json.loads(resp.read().decode("utf-8"))
    if doc.get("errors"):
        message = doc["errors"][0].get("message") if isinstance(doc["errors"][0], dict) else doc["errors"]
        raise RuntimeError(message)
    data = doc.get("data")
    if not isinstance(data, dict):
        raise RuntimeError("GraphQL 无 data")
    return data


def num(raw: Any) -> float | None:
    if raw is None or raw == "":
        return None
    try:
        value = float(raw)
    except (TypeError, ValueError):
        return None
    if value != value:
        return None
    return value


def history(token: str, field: str) -> list[dict[str, Any]]:
    data = gql(
        f"""
        query {{
          history: {field}(request: {{
            chainId: 1
            underlyingToken: "{token}"
            market: "{MARKET}"
            window: LAST_YEAR
          }}) {{
            date
            avgRate {{ formatted }}
          }}
        }}
        """
    )
    rows: list[dict[str, Any]] = []
    for item in data.get("history") or []:
        if not isinstance(item, dict):
            continue
        day = str(item.get("date") or "")[:10]
        apy = num((item.get("avgRate") or {}).get("formatted"))
        if not day or apy is None:
            continue
        rows.append({"day": day, "apy": round(apy, 4)})
    rows.sort(key=lambda row: row["day"])
    return rows


def core_reserves() -> list[dict[str, Any]]:
    data = gql(
        """
        {
          markets(request: { chainIds: [1] }) {
            name
            address
            reserves {
              underlyingToken { symbol address }
              isFrozen
              isPaused
              supplyInfo { apy { formatted } }
              borrowInfo {
                apy { formatted }
                utilizationRate { formatted }
                availableLiquidity { usd }
              }
            }
          }
        }
        """
    )
    picked: list[dict[str, Any]] = []
    for market in data.get("markets") or []:
        if not isinstance(market, dict):
            continue
        if str(market.get("address") or "").lower() != MARKET.lower():
            continue
        for reserve in market.get("reserves") or []:
            if not isinstance(reserve, dict):
                continue
            token = reserve.get("underlyingToken") or {}
            symbol = str(token.get("symbol") or "")
            if symbol not in SYMBOLS:
                continue
            borrow = reserve.get("borrowInfo") or {}
            supply = reserve.get("supplyInfo") or {}
            picked.append(
                {
                    "symbol": symbol,
                    "address": str(token.get("address") or ""),
                    "supply_apy": num((supply.get("apy") or {}).get("formatted")),
                    "borrow_apy": num((borrow.get("apy") or {}).get("formatted")),
                    "utilization": num((borrow.get("utilizationRate") or {}).get("formatted")),
                    "available_usd": num((borrow.get("availableLiquidity") or {}).get("usd")),
                    "frozen": bool(reserve.get("isFrozen") or reserve.get("isPaused")),
                }
            )
    order = {symbol: index for index, symbol in enumerate(SYMBOLS)}
    picked.sort(key=lambda row: order.get(row["symbol"], 99))
    return picked


def main() -> int:
    spot = core_reserves()
    if len(spot) != len(SYMBOLS):
        found = [row["symbol"] for row in spot]
        raise SystemExit(f"主池币种不齐: {found}")
    reserves: list[dict[str, Any]] = []
    for row in spot:
        supply = history(row["address"], "supplyAPYHistory")
        time.sleep(0.4)
        borrow = history(row["address"], "borrowAPYHistory")
        time.sleep(0.4)
        if len(supply) < 30 or len(borrow) < 30:
            raise SystemExit(f"{row['symbol']} 年化历史过短 supply={len(supply)} borrow={len(borrow)}")
        reserves.append({**row, "supply": supply, "borrow": borrow})
        print(f"  {row['symbol']} supply={len(supply)} borrow={len(borrow)} liq={row['available_usd']}")
    payload = {
        "code": "0",
        "msg": "success",
        "name": "aave_rates",
        "description": "Aave v3 以太坊主池近一年存款/借款年化，以及当前可借流动性。",
        "source": "api.v3.aave.com/graphql",
        "source_url": "https://aave.com/",
        "market": "AaveV3Ethereum",
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "reserves": reserves,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False) + "\n", encoding="utf-8")
    tmp.replace(OUT)
    print(f"wrote {OUT}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
