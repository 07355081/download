# -*- coding: utf-8 -*-
"""Spark 储蓄与 SparkLend：官方数据站公开接口。

存款合计只用 /savings/history 里的 Spark 储蓄金库，和页面头条一致。
Sky 的 sUSDS、sDAI、stUSDS 单独列出，不计入 Spark 存款。
"""
from __future__ import annotations

import json
import sys
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
OUT = HERE / "output" / "json" / "spark_savings.json"
API = "https://data.spark.finance/api/v1"
PAGE = "https://data.spark.finance/savings"

COLLATERAL_ZH = {
    "aaa_corporate_debt": "AAA 公司债",
    "basis_trade": "基差交易",
    "onchain_crypto_lending": "链上加密借贷",
    "otc_crypto_lending": "场外加密借贷",
    "other": "其他",
    "private_credit": "私人信贷",
    "short_duration_treasury_bills": "短久期国债",
    "stablecoins": "稳定币",
}
PROTOCOL_ZH = {
    "psm": "PSM",
    "psm3": "PSM3",
    "sparklend": "SparkLend",
    "idle": "Idle",
    "morpho": "Morpho",
}


def get_data(path: str, timeout: int = 90):
    req = urllib.request.Request(
        API + path,
        headers={"User-Agent": "dashboard-data/spark-savings", "Accept": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read().decode("utf-8", "replace"))
    if not isinstance(payload, dict) or "data" not in payload:
        raise RuntimeError(f"{path} 返回异常")
    return payload["data"]


def optional(path: str, timeout: int = 60):
    try:
        return get_data(path, timeout)
    except Exception as exc:  # noqa: BLE001
        print(f"[WARN] {path} {exc}", file=sys.stderr)
        return None


def num(value: object) -> float:
    if isinstance(value, dict):
        return num(value.get("value"))
    if isinstance(value, (int, float)) and value == value:
        return float(value)
    if isinstance(value, str) and value:
        try:
            return float(value)
        except ValueError:
            return 0.0
    return 0.0


def pct(value: object) -> float | None:
    raw = num(value)
    if raw <= 0:
        return None
    if raw < 5:
        raw *= 100
    return round(raw, 4)


def usd_points(mapping: dict[str, float]) -> list[dict[str, float | str]]:
    return [
        {"month": day, "usd": round(amount, 2)}
        for day, amount in sorted(mapping.items())
        if amount > 0
    ]


def main() -> int:
    history = get_data("/savings/history")
    if not isinstance(history, list) or not history:
        raise RuntimeError("储蓄历史为空")
    by_symbol: dict[str, dict[str, float]] = {}
    by_date: dict[str, float] = {}
    for row in history:
        if not isinstance(row, dict) or not isinstance(row.get("date"), str):
            continue
        symbol = str(row.get("symbol") or "")
        if not symbol:
            continue
        amount = num(row.get("tvlUsd"))
        by_symbol.setdefault(symbol, {})[row["date"]] = amount
        by_date[row["date"]] = by_date.get(row["date"], 0.0) + amount
    if not by_date:
        raise RuntimeError("没有合计序列")
    latest_day = max(by_date)
    total = by_date[latest_day]
    high = max(by_date.values())
    susds = by_symbol.get("sUSDS", {}).get(latest_day, 0.0)

    snap = get_data("/savings")
    rates: dict[str, float] = {}
    projected = 0.0
    if isinstance(snap, dict):
        projected = num(snap.get("projectedNetReturnsUsd"))
        for row in snap.get("vaults") or []:
            if not isinstance(row, dict):
                continue
            rate = pct(row.get("rate"))
            symbol = str(row.get("symbol") or "")
            if symbol and rate is not None:
                rates[symbol] = rate

    latest_vaults = []
    for symbol, days in by_symbol.items():
        amount = days.get(latest_day, 0.0)
        if amount <= 0:
            continue
        item = {"symbol": symbol, "tvl_usd": round(amount, 2)}
        if symbol in rates:
            item["apy_pct"] = rates[symbol]
        latest_vaults.append(item)
    latest_vaults.sort(key=lambda item: -item["tvl_usd"])
    if total <= 0 or not latest_vaults:
        raise RuntimeError(f"{latest_day} 金库为空")

    series: list[dict] = [{"label": "合计", "labelEn": "Total", "months": usd_points(by_date)}]
    for item in latest_vaults:
        if item["symbol"] != "sUSDS" and item["tvl_usd"] < total * 0.01:
            continue
        points = usd_points(by_symbol.get(item["symbol"]) or {})
        if len(points) < 2:
            continue
        series.append({"label": item["symbol"], "labelEn": item["symbol"], "months": points})

    products = optional("/savings/products") or []
    spark_tvl = {item["symbol"]: item["tvl_usd"] for item in latest_vaults}
    apy_series: list[dict] = []
    sky_series: list[dict] = []
    if isinstance(products, list):
        for product in products:
            if not isinstance(product, dict):
                continue
            symbol = str(product.get("symbol") or "")
            slug = str(product.get("product") or "")
            if not symbol or not slug:
                continue
            vault_tvl = spark_tvl.get(symbol, 0.0)
            product_tvl = num(product.get("tvlUsd"))
            matched = vault_tvl > 0 and abs(product_tvl - vault_tvl) / vault_tvl <= 0.05
            hist = optional(f"/savings/products/{slug}/history")
            if not isinstance(hist, list):
                continue
            if matched:
                months = []
                for row in hist:
                    if not isinstance(row, dict) or not isinstance(row.get("date"), str):
                        continue
                    rate = pct(row.get("apy"))
                    if rate is None:
                        continue
                    months.append({"month": row["date"], "pct": rate})
                if len(months) >= 2:
                    apy_series.append({"label": symbol, "labelEn": symbol, "months": months})
                continue
            sky_days: dict[str, float] = {}
            for row in hist:
                if not isinstance(row, dict) or not isinstance(row.get("date"), str):
                    continue
                sky_days[row["date"]] = num(row.get("tvlUsd"))
            sky_points = usd_points(sky_days)
            if len(sky_points) < 2:
                continue
            label = f"Sky {symbol}" if symbol == "sUSDS" else symbol
            sky_series.append({"label": label, "labelEn": label, "months": sky_points})

    collateral = []
    raw_collateral = optional("/savings/collateral") or []
    if isinstance(raw_collateral, list):
        for row in raw_collateral:
            if not isinstance(row, dict):
                continue
            backed = num(row.get("backed"))
            if backed <= 0:
                continue
            code = str(row.get("category") or "")
            name_en = str(row.get("categoryName") or code)
            collateral.append(
                {
                    "name": COLLATERAL_ZH.get(code, name_en),
                    "nameEn": name_en,
                    "usd": round(backed, 2),
                }
            )
        collateral.sort(key=lambda item: -item["usd"])

    liquidity = []
    raw_liquidity = optional("/savings/products/liquidity") or []
    product_symbol = {}
    if isinstance(products, list):
        for product in products:
            if isinstance(product, dict) and product.get("product") and product.get("symbol"):
                product_symbol[str(product["product"])] = str(product["symbol"])
    if isinstance(raw_liquidity, list):
        for row in raw_liquidity:
            if not isinstance(row, dict):
                continue
            symbol = product_symbol.get(str(row.get("product") or ""), str(row.get("product") or ""))
            for source in row.get("sources") or []:
                if not isinstance(source, dict):
                    continue
                amount = num(source.get("liquidity"))
                if amount <= 0:
                    continue
                protocol = str(source.get("protocol") or "")
                network = str(source.get("network") or "")
                proto = PROTOCOL_ZH.get(protocol, protocol)
                name = " · ".join(part for part in (symbol, proto, network) if part)
                liquidity.append({"name": name, "usd": round(amount, 2)})
        liquidity.sort(key=lambda item: -item["usd"])

    sparklend = {"supply": [], "tvl": [], "borrow": [], "markets": []}
    lend_history = optional("/sparklend/history")
    if isinstance(lend_history, list):
        supply: dict[str, float] = {}
        tvl: dict[str, float] = {}
        borrow: dict[str, float] = {}
        for row in lend_history:
            if not isinstance(row, dict) or not isinstance(row.get("date"), str):
                continue
            supply[row["date"]] = num(row.get("supplyUsd"))
            tvl[row["date"]] = num(row.get("tvlUsd"))
            borrow[row["date"]] = num(row.get("borrowUsd"))
        sparklend["supply"] = usd_points(supply)
        sparklend["tvl"] = usd_points(tvl)
        sparklend["borrow"] = usd_points(borrow)
    markets = optional("/sparklend/networks/ethereum/markets")
    if isinstance(markets, list):
        ranked = []
        for row in markets:
            if not isinstance(row, dict):
                continue
            supply_usd = num(row.get("supplyUsd"))
            borrow_usd = num(row.get("borrowUsd"))
            if supply_usd < 1_000_000 and borrow_usd < 1_000_000:
                continue
            item = {
                "symbol": str(row.get("symbol") or ""),
                "supply_usd": round(supply_usd, 2),
                "borrow_usd": round(borrow_usd, 2),
            }
            borrow_apy = pct(row.get("borrowApy"))
            if borrow_apy is not None and borrow_usd >= 1_000_000:
                item["borrow_apy"] = borrow_apy
            ranked.append(item)
        ranked.sort(key=lambda item: -item["supply_usd"])
        sparklend["markets"] = ranked[:10]

    risk = []
    raw_risk = optional("/savings/products/stusds/collateral-at-risk")
    if isinstance(raw_risk, dict):
        for row in raw_risk.get("points") or []:
            if not isinstance(row, dict):
                continue
            drop = row.get("priceDropPct")
            if not isinstance(drop, (int, float)):
                continue
            risk.append({"drop_pct": int(drop), "usd": round(num(row.get("debtAtRiskUsds")), 2)})

    now = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    doc = {
        "name": "spark_savings",
        "source": API + "/savings",
        "source_page": PAGE,
        "generated_at": now,
        "updated_at": now,
        "latest": {
            "date": latest_day,
            "total_usd": round(total, 2),
            "susds_usd": round(susds, 2),
            "susds_share": round(susds / total, 4) if total else 0,
            "is_high": total >= high - 1,
            "projected_net_returns_usd": round(projected, 2),
            "vaults": latest_vaults,
        },
        "series": series,
        "rates": [{"symbol": symbol, "pct": rate} for symbol, rate in sorted(rates.items(), key=lambda item: -item[1])],
        "apy_series": apy_series,
        "collateral": collateral,
        "liquidity": liquidity,
        "sparklend": sparklend,
        "sky_series": sky_series,
        "stusds_risk": risk,
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OUT)
    print(
        f"wrote {OUT} day={latest_day} total={total / 1e8:.2f}亿 "
        f"sUSDS={susds / 1e8:.2f}亿 share={doc['latest']['susds_share']:.1%} "
        f"apy={len(apy_series)} sky={len(sky_series)} lend={len(sparklend['tvl'])}"
    )
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"[ERROR] {exc}", file=sys.stderr)
        raise SystemExit(1)
