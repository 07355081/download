#!/usr/bin/env python3
"""美股的利率曲线、波动率期限结构和信用代理。

Treasury 的两个 CSV 给名义与实际收益率全段；Cboe 的六个历史文件给波动率；
FRED 现在整体连不上，信用用 HYG/IEF 和 LQD/IEF 的比值代替，走东财批量报价。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

UA = "Mozilla/5.0 (compatible; wublock123; +https://data.wublock123.com)"
# 东财批量行情。新浪 hq.sinajs.cn 已对机房出口封禁，ut 令牌缺了只回 rc:102。
EM_ULIST = "https://push2.eastmoney.com/api/qt/ulist.np/get"
EM_UT = "fa5fd1943c7b386f172d6893dbfba10b"
EM_REFERER = "https://quote.eastmoney.com/"
SINA = "https://hq.sinajs.cn/list={list}"
SINA_REFERER = "https://finance.sina.com.cn/"
TREASURY = (
    "https://home.treasury.gov/resource-center/data-chart-center/interest-rates/"
    "daily-treasury-rates.csv/{year}/all?type={kind}&field_tdr_date_value={year}&page&_format=csv"
)
CBOE = "https://cdn.cboe.com/api/global/us_indices/daily_prices/{name}_History.csv"

# 名义曲线列名到期限（年）。
NOMINAL_TENORS: list[tuple[str, float]] = [
    ("1 Mo", 1 / 12),
    ("3 Mo", 0.25),
    ("6 Mo", 0.5),
    ("1 Yr", 1.0),
    ("2 Yr", 2.0),
    ("3 Yr", 3.0),
    ("5 Yr", 5.0),
    ("7 Yr", 7.0),
    ("10 Yr", 10.0),
    ("20 Yr", 20.0),
    ("30 Yr", 30.0),
]
REAL_TENORS: list[tuple[str, float]] = [("5 YR", 5.0), ("7 YR", 7.0), ("10 YR", 10.0), ("20 YR", 20.0), ("30 YR", 30.0)]
VOL_SERIES = ["VIX", "VIX9D", "VIX3M", "VIX6M", "VVIX", "SKEW"]
CREDIT_PROXIES = ["HYG", "LQD", "IEF", "TLT", "SPY"]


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


def fetch(url: str, timeout: int = 40, referer: str = "") -> bytes | None:
    headers = {"User-Agent": UA, "Accept": "*/*"}
    if referer:
        headers["Referer"] = referer
    try:
        with urlopen(Request(url, headers=headers), timeout=timeout) as resp:
            return resp.read()
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        curl = shutil.which("curl") or shutil.which("curl.exe")
        if curl:
            command = [curl, "-fsSL", "--max-time", str(timeout), "-A", UA]
            if referer:
                command += ["-H", f"Referer: {referer}"]
            command.append(url)
            try:
                done = subprocess.run(command, capture_output=True, timeout=timeout + 5, check=False)
            except (OSError, subprocess.TimeoutExpired):
                done = None
            if done and done.returncode == 0 and done.stdout:
                return done.stdout
        print(f"fetch fail {url[:90]} {exc}", flush=True)
        return None


def num(value: object) -> float | None:
    if value is None:
        return None
    text = str(value).strip()
    if text in {"", ".", "N/A"}:
        return None
    try:
        out = float(text)
    except ValueError:
        return None
    if out != out:
        return None
    return out


def iso_day(value: str) -> str:
    value = value.strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", value):
        return value[:10]
    slash = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", value)
    if slash:
        return f"{slash.group(3)}-{int(slash.group(1)):02d}-{int(slash.group(2)):02d}"
    named = re.match(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})", value)
    if named:
        months = {name: index for index, name in enumerate(
            ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1
        )}
        month = months.get(named.group(2).title())
        if month:
            return f"{named.group(3)}-{month:02d}-{int(named.group(1)):02d}"
    return ""


def treasury_rows(kind: str, tenors: list[tuple[str, float]]) -> list[dict]:
    year = date.today().year
    url = TREASURY.format(year=year, kind=kind)
    body = fetch(url, timeout=60)
    if not body:
        # 年初还没有当年文件时退到去年。
        url = TREASURY.format(year=year - 1, kind=kind)
        body = fetch(url, timeout=60)
    if not body:
        return []
    text = body.decode("utf-8", "replace")
    rows: list[dict] = []
    for record in csv.DictReader(io.StringIO(text)):
        day = iso_day(record.get("Date") or "")
        if not day:
            continue
        curve = []
        for label, tenor in tenors:
            value = num(record.get(label))
            if value is not None:
                curve.append({"tenor": tenor, "yield": value})
        if curve:
            rows.append({"date": day, "curve": curve})
    rows.sort(key=lambda item: item["date"])
    return rows[-500:]


def write_yields(out: Path) -> None:
    path = out / "yields.json"
    previous = load_json(path)
    nominal = treasury_rows("daily_treasury_yield_curve", NOMINAL_TENORS)
    real = treasury_rows("daily_treasury_real_yield_curve", REAL_TENORS)
    if not nominal and not real:
        print("keep yields: 上游没有新数", flush=True)
        return
    spreads = spread_series(nominal)
    save_json(
        path,
        {
            "updated_at": now_iso(),
            "source": "treasury-daily-rates",
            "nominal": nominal or previous.get("nominal") or [],
            "real": real or previous.get("real") or [],
            "spreads": spreads or previous.get("spreads") or {},
        },
    )
    last = nominal[-1] if nominal else {}
    print(f"yields nominal={len(nominal)} real={len(real)} last={last.get('date')}", flush=True)


def curve_value(row: dict, tenor: float) -> float | None:
    for point in row.get("curve") or []:
        if abs(float(point.get("tenor") or 0) - tenor) < 1e-6:
            return point.get("yield")
    return None


def spread_series(nominal: list[dict]) -> dict[str, list[dict]]:
    pairs = {"10y2y": (10.0, 2.0), "10y3m": (10.0, 0.25), "30y10y": (30.0, 10.0)}
    out: dict[str, list[dict]] = {}
    for name, (long_tenor, short_tenor) in pairs.items():
        series = []
        for row in nominal:
            long_value = curve_value(row, long_tenor)
            short_value = curve_value(row, short_tenor)
            if long_value is None or short_value is None:
                continue
            series.append({"date": row["date"], "value": round(long_value - short_value, 3)})
        out[name] = series[-500:]
    return out


def vix_history(name: str) -> list[dict]:
    body = fetch(CBOE.format(name=name), timeout=40)
    if not body:
        return []
    text = body.decode("utf-8", "replace")
    if "DATE" not in text[:60] and "Date" not in text[:60]:
        return []
    rows: list[dict] = []
    for record in csv.DictReader(io.StringIO(text)):
        day = iso_day(record.get("DATE") or record.get("Date") or "")
        close = num(record.get("CLOSE") or record.get("Close") or record.get(name))
        if day and close is not None:
            rows.append({"date": day, "value": close})
    return rows[-800:]


def write_vol(out: Path) -> None:
    path = out / "vol.json"
    previous = load_json(path)
    series: dict[str, list[dict]] = {}
    for name in VOL_SERIES:
        points = vix_history(name)
        if points:
            series[name] = points
        elif isinstance(previous.get(name), list):
            series[name] = previous[name]
        time.sleep(0.2)
    if not series.get("VIX"):
        print("keep vol: VIX 没取到", flush=True)
        return
    slope = term_slope(series.get("VIX") or [], series.get("VIX3M") or [])
    stats = {name: percentile(points) for name, points in series.items()}
    save_json(
        path,
        {
            "updated_at": now_iso(),
            "source": "cboe-indices",
            "series": series,
            "slope": slope,
            "percentile": stats,
        },
    )
    print(f"vol series={','.join(series)} slope={len(slope)}", flush=True)


def term_slope(vix: list[dict], vix3m: list[dict]) -> list[dict]:
    by_date = {point["date"]: point["value"] for point in vix3m}
    out = []
    for point in vix:
        other = by_date.get(point["date"])
        if not other or not point["value"]:
            continue
        out.append({"date": point["date"], "value": round(other / point["value"], 3)})
    return out[-400:]


def percentile(points: list[dict]) -> dict:
    values = [point["value"] for point in points if isinstance(point.get("value"), (int, float))]
    if not values:
        return {"last": None, "pct": None}
    last = values[-1]
    below = sum(1 for value in values if value <= last)
    return {"last": round(last, 2), "pct": round(below / len(values) * 100, 1)}


def sina_closes(tickers: list[str]) -> dict[str, float]:
    """ETF 现价。

    原名保留，但数据源已从新浪换成东财：新浪 hq.sinajs.cn 对机房出口整段封禁
    （任何 UA / Referer 都 403），信用比值序列因此从 2026-12-21 起取不到报价。
    东财批量接口必须带 ut 令牌，缺了只回 {"rc":102,"data":null}。
    """
    out: dict[str, float] = {}
    pending = list(tickers)
    for market in ("105", "106", "107"):
        if not pending:
            break
        secids = ",".join(f"{market}.{ticker}" for ticker in pending)
        query = urlencode(
            {"ut": EM_UT, "invt": "2", "fltt": "2", "secids": secids, "fields": "f12,f2"},
            safe=",",
        )
        body = fetch(f"{EM_ULIST}?{query}", timeout=30, referer=EM_REFERER)
        if not body:
            continue
        try:
            payload = json.loads(body.decode("utf-8", "replace"))
        except json.JSONDecodeError:
            continue
        for row in ((payload.get("data") or {}).get("diff")) or []:
            code = str(row.get("f12") or "").upper()
            price = num(row.get("f2"))
            if code and price:
                out[code] = price
                if code in pending:
                    pending.remove(code)
    return out


def write_credit(out: Path) -> None:
    path = out / "credit.json"
    previous = load_json(path)
    prices = sina_closes(CREDIT_PROXIES)
    if len(prices) < 3:
        print("keep credit: 报价没取到", flush=True)
        return
    # 每次只拿到当天快照，逐日累积成序列。
    today = date.today().isoformat()
    history = previous.get("history") if isinstance(previous.get("history"), list) else []
    history = [item for item in history if isinstance(item, dict) and item.get("date")]
    if today not in {item["date"] for item in history}:
        history.append({"date": today, "prices": {k: round(v, 4) for k, v in prices.items()}})
    history = sorted(history, key=lambda item: item["date"])[-400:]
    ratios = []
    for item in history:
        snapshot = item.get("prices") or {}
        hyg, lqd, ief = snapshot.get("HYG"), snapshot.get("LQD"), snapshot.get("IEF")
        if not (hyg and lqd and ief):
            continue
        ratios.append(
            {
                "date": item["date"],
                "hyg_ief": round(hyg / ief, 4),
                "lqd_ief": round(lqd / ief, 4),
            }
        )
    save_json(
        path,
        {
            "updated_at": now_iso(),
            "source": "sina-etf-proxy",
            "note": "FRED 连不上，高收益利差用 HYG/IEF 比值代替",
            "prices": {k: round(v, 4) for k, v in prices.items()},
            "history": history,
            "ratios": ratios,
        },
    )
    print(f"credit prices={len(prices)} history={len(history)}", flush=True)


def write_flows(out: Path) -> None:
    """SPY 与 11 只行业 ETF 的份额与净值。SSGA navhist 的 xlsx 带完整历史。"""
    path = out / "flows.json"
    previous = load_json(path)
    funds = ["spy", "xlk", "xlf", "xlv", "xly", "xlp", "xli", "xle", "xlu", "xlb", "xlre", "xlc"]
    snapshots: dict[str, list[dict]] = {}
    got = 0
    for code in funds:
        rows = ssga_nav_rows(code)
        if not rows:
            if isinstance(previous.get("snapshots", {}).get(code), list):
                snapshots[code] = previous["snapshots"][code]
            continue
        snapshots[code] = rows
        got += 1
        time.sleep(0.2)
    if got == 0:
        print("keep flows: 一个文件都没取到", flush=True)
        return
    flows = build_flows(snapshots)
    save_json(
        path,
        {
            "updated_at": now_iso(),
            "source": "ssga-navhist",
            "snapshots": snapshots,
            "flows": flows,
        },
    )
    print(f"flows funds={got} series={len(flows)}", flush=True)


def ssga_nav_rows(code: str) -> list[dict]:
    """navhist 里有完整历史，一次取最近约 400 个交易日。"""
    url = f"https://www.ssga.com/us/en/intermediary/etfs/library-content/products/fund-data/etfs/us/navhist-us-en-{code}.xlsx"
    body = fetch(url, timeout=60)
    if not body or body[:2] != b"PK":
        return []
    try:
        import openpyxl
    except ImportError:
        return []
    try:
        book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
        rows = list(book.active.iter_rows(values_only=True))
        book.close()
    except Exception:  # noqa: BLE001
        return []
    start = None
    for index, row in enumerate(rows):
        if row and str(row[0] or "").strip() == "Date":
            start = index + 1
            break
    if start is None:
        return []
    out: list[dict] = []
    for row in rows[start:]:
        if not row or row[0] is None:
            continue
        stamp = row[0].strftime("%Y-%m-%d") if hasattr(row[0], "strftime") else iso_day(str(row[0]))
        if not stamp:
            continue
        nav = num(row[1])
        shares = num(row[2])
        assets = num(row[3])
        if nav is None or shares is None:
            continue
        out.append({"date": stamp, "nav": round(nav, 4), "shares": round(shares, 0), "assets": round(assets, 0) if assets else None})
    out.sort(key=lambda item: item["date"])
    return out[-400:]


def dedup_by_date(points: list[dict]) -> list[dict]:
    seen: dict[str, dict] = {}
    for point in points:
        if isinstance(point, dict) and point.get("date"):
            seen[point["date"]] = point
    return [seen[key] for key in sorted(seen)]


def build_flows(snapshots: dict) -> dict:
    out: dict[str, list[dict]] = {}
    for code, points in snapshots.items():
        if not isinstance(points, list) or len(points) < 2:
            continue
        ordered = dedup_by_date(points)
        series = []
        for prev, cur in zip(ordered, ordered[1:]):
            shares_delta = (cur.get("shares") or 0) - (prev.get("shares") or 0)
            nav = cur.get("nav") or 0
            if not nav:
                continue
            series.append({"date": cur["date"], "flow": round(shares_delta * nav, 0)})
        if series:
            out[code.upper()] = series[-250:]
    return out


STEPS = {"yields": write_yields, "vol": write_vol, "credit": write_credit, "flows": write_flows}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="json 目录")
    parser.add_argument("--only", default="", help="逗号分隔：yields,vol,credit,flows")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    chosen = [item.strip() for item in args.only.split(",") if item.strip()] or list(STEPS)
    for name in chosen:
        step = STEPS.get(name)
        if not step:
            print(f"unknown {name}", flush=True)
            continue
        print(f"== {name}", flush=True)
        try:
            step(out)
        except Exception as exc:  # noqa: BLE001
            print(f"{name} error {exc}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
