#!/usr/bin/env python3
"""全标普 503 只的季度财务，来自 SEC XBRL frames 接口。

frames 一次返回一个季度里所有申报过该标签的公司，比逐家 companyfacts 省得多。
用 CIK 和 SPY 成分表对齐，只留标普成员，产出 sec_frames.json。
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import subprocess
import sys
import time
from datetime import datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

UA = "wublock123 data-dashboard admin@wublock123.com"
FRAMES = "https://data.sec.gov/api/xbrl/frames/{tax}/{tag}/{uom}/{period}.json"
TICKERS = "https://www.sec.gov/files/company_tickers.json"

# 每个指标取两组季度：当季和去年同季，用来算同比。
TAGS: list[tuple[str, str, str, str]] = [
    ("revenue", "us-gaap", "Revenues", "USD"),
    ("revenue", "us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax", "USD"),
    ("eps", "us-gaap", "EarningsPerShareDiluted", "USD-per-shares"),
    ("income", "us-gaap", "NetIncomeLoss", "USD"),
    ("shares", "dei", "EntityCommonStockSharesOutstanding", "shares"),
]


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def fetch(url: str, timeout: int = 60) -> bytes | None:
    req = Request(url, headers={"User-Agent": UA, "Accept": "application/json"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        curl = shutil.which("curl") or shutil.which("curl.exe")
        if curl:
            try:
                done = subprocess.run(
                    [curl, "-fsSL", "--max-time", str(timeout), "-A", UA, url],
                    capture_output=True,
                    timeout=timeout + 5,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                done = None
            if done and done.returncode == 0 and done.stdout:
                return done.stdout
        print(f"fetch fail {url[:100]} {exc}", flush=True)
        return None


def sec_json(url: str) -> dict | None:
    body = fetch(url)
    if not body:
        return None
    try:
        payload = json.loads(body)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def latest_quarter_offset(today: datetime | None = None) -> tuple[int, int]:
    """最近一个已完整申报的季度。申报有滞后，往前推一个季度。"""
    now = today or datetime.now(timezone.utc)
    year, month = now.year, now.month
    quarter = (month - 1) // 3 + 1
    quarter -= 1
    if quarter == 0:
        quarter = 4
        year -= 1
    return year, quarter


def period_code(year: int, quarter: int, instant: bool = False) -> str:
    suffix = "I" if instant else ""
    return f"CY{year}Q{quarter}{suffix}"


def prior_year(year: int, quarter: int) -> tuple[int, int]:
    return year - 1, quarter


def cik_to_ticker() -> dict[int, str]:
    payload = sec_json(TICKERS)
    if not payload:
        return {}
    out: dict[int, str] = {}
    rows = payload.values() if isinstance(payload, dict) else payload
    for row in rows:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("ticker") or "").upper()
        cik = row.get("cik_str")
        if ticker and cik is not None:
            out[int(cik)] = ticker
    return out


def frame_values(tag: str, tax: str, name: str, uom: str, period: str) -> dict[int, float]:
    payload = sec_json(FRAMES.format(tax=tax, tag=name, uom=uom, period=period))
    if not payload:
        return {}
    out: dict[int, float] = {}
    for row in payload.get("data") or []:
        if not isinstance(row, dict):
            continue
        cik = row.get("cik")
        val = row.get("val")
        if cik is None or not isinstance(val, (int, float)):
            continue
        # 同一 CIK 在 frames 里只出现一次，重复时保留后出现的。
        out[int(cik)] = float(val)
    return out


def merge_frames(tag: str, specs: list[tuple[str, str, str]], period: str) -> dict[int, float]:
    merged: dict[int, float] = {}
    for tax, name, uom in specs:
        values = frame_values(tag, tax, name, uom, period)
        if not values:
            continue
        for cik, val in values.items():
            merged.setdefault(cik, val)
        time.sleep(0.3)
    return merged


def build(out: Path) -> None:
    path = out / "sec_frames.json"
    previous = load_json(path)
    universe = load_json(out / "universe.json")
    members = {m.get("ticker") for m in (universe.get("members") or []) if m.get("ticker")}
    if not members:
        print("sec_frames skipped: universe missing", flush=True)
        return
    mapping = cik_to_ticker()
    if not mapping:
        print("sec_frames skipped: ticker map missing", flush=True)
        return
    year, quarter = latest_quarter_offset()
    py, pq = prior_year(year, quarter)
    cur = period_code(year, quarter)
    prev = period_code(py, pq)
    inst = period_code(year, quarter, instant=True)

    revenue_specs = [("us-gaap", "Revenues", "USD"), ("us-gaap", "RevenueFromContractWithCustomerExcludingAssessedTax", "USD")]
    eps_specs = [("us-gaap", "EarningsPerShareDiluted", "USD-per-shares")]
    income_specs = [("us-gaap", "NetIncomeLoss", "USD")]
    shares_specs = [("dei", "EntityCommonStockSharesOutstanding", "shares")]

    revenue_cur = merge_frames("revenue", revenue_specs, cur)
    revenue_prev = merge_frames("revenue", revenue_specs, prev)
    eps_cur = merge_frames("eps", eps_specs, cur)
    income_cur = merge_frames("income", income_specs, cur)
    shares_cur = merge_frames("shares", shares_specs, inst)

    rows = []
    for cik, ticker in mapping.items():
        if ticker not in members:
            continue
        revenue = revenue_cur.get(cik)
        if revenue is None and income_cur.get(cik) is None and eps_cur.get(cik) is None:
            continue
        revenue_last = revenue_prev.get(cik)
        growth = None
        if revenue and revenue_last and revenue_last > 0:
            growth = round((revenue - revenue_last) / revenue_last * 100, 2)
        income = income_cur.get(cik)
        margin = None
        if revenue and income is not None and revenue > 0:
            margin = round(income / revenue * 100, 2)
        rows.append(
            {
                "ticker": ticker,
                "cik": f"{cik:010d}",
                "revenue": revenue,
                "revenue_prev": revenue_last,
                "revenue_growth": growth,
                "eps": eps_cur.get(cik),
                "net_income": income,
                "net_margin": margin,
                "shares": shares_cur.get(cik),
                "period": cur,
            }
        )
    if len(rows) < 100:
        print(f"sec_frames too few rows {len(rows)}, keep previous", flush=True)
        if not previous:
            return
        rows = previous.get("rows") or rows
        cur = previous.get("period") or cur
    rows.sort(key=lambda item: item["revenue"] or 0, reverse=True)
    save_json(
        path,
        {
            "updated_at": now_iso(),
            "source": "sec-xbrl-frames",
            "period": cur,
            "prior_period": prev,
            "count": len(rows),
            "rows": rows,
        },
    )
    print(f"sec_frames {cur} rows={len(rows)}", flush=True)


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="json 目录")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    try:
        build(out)
    except Exception as exc:  # noqa: BLE001
        print(f"sec_frames error {exc}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
