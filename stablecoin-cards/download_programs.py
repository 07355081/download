#!/usr/bin/env python3
"""Paymentscan 首页加密卡 offchain 月成交，按卡商组。

页面把卡商收成一组（含 Other），不再使用旧的逐条项目名相加。
当月未结束的数据不写入。

输出：output/json/crypto_card_programs.json
"""
from __future__ import annotations

import json
import re
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OUT_PATH = HERE / "output" / "json" / "crypto_card_programs.json"
PAGE_URL = "https://paymentscan.xyz/"
UA = "Mozilla/5.0 dashboard-data/crypto-card-programs"
MIN_MONTHS = 12
TZ_CN = timezone(timedelta(hours=8))
# 2025-10 的 RedotPay 与榜单对齐过。偏离说明解析到了另一张表。
REDOT_2025_10_MIN = 250_000_000
REDOT_2025_10_MAX = 340_000_000
PROGRAM_ORDER = [
    "RedotPay",
    "EtherFi",
    "KAST",
    "Plasma One",
    "Wirex One",
    "Slash",
    "Karta",
    "Other",
]


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def current_month() -> str:
    now = datetime.now(TZ_CN)
    return f"{now.year:04d}-{now.month:02d}"


def fetch_page() -> str:
    req = urllib.request.Request(PAGE_URL, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        if resp.status != 200:
            raise RuntimeError(f"page status {resp.status}")
        return resp.read().decode("utf-8", "replace")


def parse_offchain(html: str) -> dict[str, dict[str, float]]:
    match = re.search(r"offchain:\$R\[\d+\]=\{months:\$R\[\d+\]=\[([^\]]+)\]", html)
    if not match:
        raise RuntimeError("页面没有 offchain 月表")
    months = re.findall(r'"(\d{4}-\d{2})"', match.group(1))
    if len(months) < MIN_MONTHS:
        raise RuntimeError(f"只有 {len(months)} 个月，拒绝写入")
    end = html.find("weeklyStack:", match.end())
    if end < 0:
        end = html.find("onchain:", match.end())
    if end < 0:
        raise RuntimeError("页面没有卡商序列的结束位置")
    block = html[match.end() : end]
    found = re.findall(r'\{name:"([^"]+)",data:\$R\[\d+\]=\[([0-9.,]+)\]', block)
    programs: dict[str, list[float]] = {}
    for name, nums in found:
        if name in programs:
            continue
        values = [float(item) for item in nums.split(",") if item]
        if len(values) != len(months):
            continue
        programs[name] = values
    if "RedotPay" not in programs or "Other" not in programs:
        raise RuntimeError(f"未解析到 RedotPay 与 Other，实际为 {sorted(programs)}")
    if not 6 <= len(programs) <= 12:
        raise RuntimeError(f"卡商组数量异常: {len(programs)}")
    ordered = [name for name in PROGRAM_ORDER if name in programs]
    ordered.extend(name for name in programs if name not in ordered)
    bucket = {month: {} for month in months}
    for name in ordered:
        for month, value in zip(months, programs[name]):
            bucket[month][name] = value
    october = bucket.get("2025-10", {}).get("RedotPay")
    if october is None or not (REDOT_2025_10_MIN <= october <= REDOT_2025_10_MAX):
        raise RuntimeError(f"RedotPay 2025-10={october} 与榜单不符，拒绝写入")
    open_month = current_month()
    return {month: programs_map for month, programs_map in bucket.items() if month < open_month}


def build(bucket: dict[str, dict[str, float]]) -> dict[str, Any]:
    months_out: list[dict[str, Any]] = []
    series_map: dict[str, list[dict[str, Any]]] = {"合计": []}
    cum_rp = 0.0
    cum_tot = 0.0
    for month in sorted(bucket):
        programs = bucket[month]
        total = sum(programs.values())
        rp = float(programs.get("RedotPay", 0.0))
        cum_rp += rp
        cum_tot += total
        ranked = sorted(programs.items(), key=lambda item: -item[1])
        months_out.append(
            {
                "month": month,
                "total_usd": round(total, 2),
                "redotpay_usd": round(rp, 2),
                "redotpay_share_pct": round(100.0 * rp / total, 2) if total > 0 else None,
                "redotpay_cum_usd": round(cum_rp, 2),
                "redotpay_cum_share_pct": round(100.0 * cum_rp / cum_tot, 2) if cum_tot > 0 else None,
                "program_count": len(programs),
                "top": [{"name": name, "volume_usd": round(vol, 2)} for name, vol in ranked],
            }
        )
        series_map["合计"].append({"month": month, "usd": round(total, 2)})
        for name, vol in ranked:
            series_map.setdefault(name, []).append({"month": month, "usd": round(vol, 2)})
    names = ["合计"] + [name for name in PROGRAM_ORDER if name in series_map]
    names.extend(name for name in series_map if name not in names)
    return {
        "code": "0",
        "msg": "success",
        "name": "crypto_card_programs",
        "description": "Paymentscan 首页加密卡 offchain 月成交，按卡商组（含 Other）。不含未结束的当月。",
        "source": "paymentscan-public-home",
        "source_url": PAGE_URL,
        "updated_at": now_iso(),
        "month_count": len(months_out),
        "months": months_out,
        "series": [
            {"label": name, "labelEn": "Total" if name == "合计" else name, "months": series_map[name]}
            for name in names
        ],
    }


def main() -> int:
    print("GET", PAGE_URL)
    html = fetch_page()
    payload = build(parse_offchain(html))
    if payload["month_count"] < MIN_MONTHS:
        raise RuntimeError(f"闭合月只有 {payload['month_count']} 个，拒绝写入")
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OUT_PATH)
    latest = payload["months"][-1]
    print(
        f"wrote {OUT_PATH} months={payload['month_count']} "
        f"latest={latest['month']} total={latest['total_usd']/1e8:.2f}亿 "
        f"redot={latest['redotpay_usd']/1e8:.2f}亿 groups={latest['program_count']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
