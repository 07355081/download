#!/usr/bin/env python3
"""全标普 503 只的广度、板块和权重贡献。

成分与权重来自 SPY 持仓文件，板块归属来自 11 只 SPDR 行业 ETF 的持仓。
报价走新浪批量接口，一次 60 个代码，带涨跌幅、52 周高低、成交量、市值和市盈率。
任何一步失败都留上一份，不写半截文件。
"""
from __future__ import annotations

import argparse
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
from datetime import date, datetime, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

UA = "Mozilla/5.0 (compatible; wublock123; +https://data.wublock123.com)"
SSGA = "https://www.ssga.com/us/en/intermediary/library-content/products/fund-data/etfs/us"
SINA_BATCH = "https://hq.sinajs.cn/list={list}"
SINA_REFERER = "https://finance.sina.com.cn/"
BATCH = 60
KEEP_AD_DAYS = 400

# 11 只 SPDR 行业 ETF。拼起来正好覆盖标普 503 只成分。
SECTOR_ETFS: list[tuple[str, str, str]] = [
    ("XLK", "信息科技", "Info tech"),
    ("XLF", "金融", "Financials"),
    ("XLV", "医疗保健", "Health care"),
    ("XLY", "可选消费", "Cons disc"),
    ("XLP", "主要消费", "Cons staples"),
    ("XLI", "工业", "Industrials"),
    ("XLE", "能源", "Energy"),
    ("XLU", "公用事业", "Utilities"),
    ("XLB", "材料", "Materials"),
    ("XLRE", "房地产", "Real estate"),
    ("XLC", "通信服务", "Comm services"),
]
SECTOR_NAME = {code: (zh, en) for code, zh, en in SECTOR_ETFS}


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
    req = Request(url, headers=headers)
    try:
        with urlopen(req, timeout=timeout) as resp:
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
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out:
        return None
    return out


def holdings_rows(body: bytes) -> list[tuple[str, float]]:
    """从 SSGA 持仓 xlsx 取 (代码, 权重)。"""
    try:
        import openpyxl
    except ImportError:
        print("openpyxl missing", flush=True)
        return []
    try:
        book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    except Exception as exc:  # noqa: BLE001
        print(f"xlsx unreadable {exc}", flush=True)
        return []
    try:
        sheet = book.active
        rows = list(sheet.iter_rows(values_only=True))
    finally:
        book.close()
    start = None
    for index, row in enumerate(rows):
        if row and str(row[0] or "").strip() == "Name":
            start = index + 1
            break
    if start is None:
        return []
    out: list[tuple[str, float]] = []
    for row in rows[start:]:
        if not row or len(row) < 5:
            continue
        ticker = str(row[1] or "").strip()
        if not re.fullmatch(r"[A-Z.]{1,6}", ticker):
            continue
        weight = num(row[4]) or 0.0
        out.append((ticker, weight))
    return out


def build_universe() -> dict | None:
    body = fetch(f"{SSGA}/holdings-daily-us-en-spy.xlsx", timeout=60)
    if not body or body[:2] != b"PK":
        return None
    members = holdings_rows(body)
    if len(members) < 400:
        print(f"spy holdings too few: {len(members)}", flush=True)
        return None
    weights = {ticker: weight for ticker, weight in members}
    sector_of: dict[str, str] = {}
    for code, _, _ in SECTOR_ETFS:
        sector_body = fetch(f"{SSGA}/holdings-daily-us-en-{code.lower()}.xlsx", timeout=60)
        if not sector_body or sector_body[:2] != b"PK":
            print(f"sector holdings missing {code}", flush=True)
            continue
        for ticker, _weight in holdings_rows(sector_body):
            if ticker in weights and ticker not in sector_of:
                sector_of[ticker] = code
        time.sleep(0.3)
    rows = []
    unmapped = []
    for ticker, weight in members:
        sector = sector_of.get(ticker)
        if not sector:
            unmapped.append(ticker)
        rows.append({"ticker": ticker, "weight": round(weight, 4), "sector": sector})
    rows.sort(key=lambda item: item["weight"], reverse=True)
    return {
        "updated_at": now_iso(),
        "source": "ssga-spy-holdings+spdr-sector-holdings",
        "as_of": as_of_from_spy(),
        "count": len(rows),
        "weight_sum": round(sum(item["weight"] for item in rows), 2),
        "unmapped": unmapped,
        "members": rows,
    }


def as_of_from_spy() -> str:
    body = fetch(f"{SSGA}/holdings-daily-us-en-spy.xlsx", timeout=60)
    if not body:
        return ""
    try:
        import openpyxl

        book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
        rows = list(book.active.iter_rows(values_only=True))
        book.close()
    except Exception:  # noqa: BLE001
        return ""
    for row in rows[:8]:
        text = " ".join(str(cell) for cell in row if cell)
        match = re.search(r"As of (\d{1,2}-[A-Za-z]{3}-\d{4})", text)
        if match:
            try:
                return datetime.strptime(match.group(1), "%d-%b-%Y").strftime("%Y-%m-%d")
            except ValueError:
                return match.group(1)
    return ""


def sina_quotes(tickers: list[str]) -> dict[str, dict]:
    """新浪批量报价。一次 60 个，字段见 parse_sina_line。"""
    out: dict[str, dict] = {}
    for start in range(0, len(tickers), BATCH):
        chunk = tickers[start : start + BATCH]
        symbols = ",".join(f"gb_{ticker.lower().replace('.', '$')}" for ticker in chunk)
        url = SINA_BATCH.format(list=symbols)
        body = fetch(url, timeout=40, referer=SINA_REFERER)
        if not body:
            print(f"batch {start} failed", flush=True)
            time.sleep(1.0)
            continue
        text = body.decode("gbk", "replace")
        for line in text.splitlines():
            parsed = parse_sina_line(line)
            if parsed:
                out[parsed["ticker"]] = parsed
        time.sleep(0.6)
    return out


def parse_sina_line(line: str) -> dict | None:
    if "hq_str_gb_" not in line or '"' not in line:
        return None
    key = line.split("=")[0].strip()
    ticker = key.rsplit("_", 1)[-1].upper().replace("$", ".")
    value = line.split('"')[1] if line.count('"') >= 2 else ""
    parts = value.split(",")
    if len(parts) < 15:
        return None
    price = num(parts[1])
    if price is None or price <= 0:
        return None
    return {
        "ticker": ticker,
        "name_zh": parts[0].strip(),
        "price": price,
        "day_pct": num(parts[2]),
        "change": num(parts[4]),
        "open": num(parts[5]),
        "high": num(parts[6]),
        "low": num(parts[7]),
        "high_52w": num(parts[8]),
        "low_52w": num(parts[9]),
        "volume": num(parts[10]),
        "avg_volume": num(parts[11]),
        "mcap": num(parts[12]),
        "eps": num(parts[13]),
        "pe": num(parts[14]),
        "stamp": parts[3].strip(),
    }


def clean_quote(row: dict) -> dict:
    out: dict = {"ticker": row["ticker"], "name_zh": row["name_zh"], "price": row["price"]}
    for key in ("day_pct", "high_52w", "low_52w", "volume", "avg_volume", "mcap", "pe", "eps"):
        value = row.get(key)
        if isinstance(value, (int, float)) and value != 0:
            out[key] = value
    return out


def build_breadth(universe: dict, quotes: dict, previous: dict) -> dict | None:
    members = universe.get("members") or []
    rows = []
    for member in members:
        ticker = member.get("ticker")
        quote = quotes.get(ticker)
        if not quote:
            continue
        day_pct = quote.get("day_pct")
        rows.append(
            {
                "ticker": ticker,
                "name_zh": quote.get("name_zh") or ticker,
                "sector": member.get("sector"),
                "weight": member.get("weight") or 0.0,
                "price": quote.get("price"),
                "day_pct": day_pct,
                "high_52w": quote.get("high_52w"),
                "low_52w": quote.get("low_52w"),
                "volume": quote.get("volume"),
                "avg_volume": quote.get("avg_volume"),
                "mcap": quote.get("mcap"),
                "pe": quote.get("pe"),
            }
        )
    if len(rows) < 300:
        print(f"too few quotes matched: {len(rows)}", flush=True)
        return None
    advancers = sum(1 for row in rows if (row["day_pct"] or 0) > 0)
    decliners = sum(1 for row in rows if (row["day_pct"] or 0) < 0)
    unchanged = len(rows) - advancers - decliners
    near_high = sum(
        1
        for row in rows
        if row["high_52w"] and row["price"] and row["high_52w"] > 0 and row["price"] >= row["high_52w"] * 0.99
    )
    near_low = sum(
        1
        for row in rows
        if row["low_52w"] and row["price"] and row["low_52w"] > 0 and row["price"] <= row["low_52w"] * 1.01
    )
    weighted = 0.0
    for row in rows:
        if row["day_pct"] is None:
            continue
        weighted += (row["weight"] or 0.0) * row["day_pct"]
    # weight 是百分数（7.71 表示 7.71%），乘涨跌幅后要再除 100 才是百分点贡献。
    weighted = weighted / 100.0
    # 板块
    sector_rows = []
    for code, name_zh, name_en in SECTOR_ETFS:
        group = [row for row in rows if row["sector"] == code and row["day_pct"] is not None]
        if not group:
            continue
        ups = sum(1 for row in group if (row["day_pct"] or 0) > 0)
        avg = sum(row["day_pct"] for row in group) / len(group)
        contribution = sum((row["weight"] or 0.0) * row["day_pct"] for row in group) / 100.0
        sector_rows.append(
            {
                "code": code,
                "name_zh": name_zh,
                "name_en": name_en,
                "avg_pct": round(avg, 3),
                "up": ups,
                "down": len(group) - ups,
                "count": len(group),
                "weight": round(sum(row["weight"] or 0.0 for row in group), 2),
                "contribution": round(contribution, 3),
            }
        )
    sector_rows.sort(key=lambda item: item["avg_pct"], reverse=True)
    # 权重贡献
    contributors = [row for row in rows if row["day_pct"] is not None]
    for row in contributors:
        row["contribution"] = round((row["weight"] or 0.0) * row["day_pct"] / 100.0, 4)
    top = sorted(contributors, key=lambda row: row["contribution"], reverse=True)[:10]
    bottom = sorted(contributors, key=lambda row: row["contribution"])[:10]
    session = latest_session(rows, quotes)
    # 腾落线：每天一个净值，从今天开始累积。
    history = previous.get("ad_line") if isinstance(previous.get("ad_line"), list) else []
    history = [item for item in history if isinstance(item, dict) and item.get("date")]
    if session and not any(item.get("date") == session for item in history):
        history.append({"date": session, "advancers": advancers, "decliners": decliners, "net": advancers - decliners})
    history = sorted(history, key=lambda item: item["date"])[-KEEP_AD_DAYS:]
    cumulative = 0
    ad_line = []
    for item in history:
        cumulative += int(item.get("net") or 0)
        ad_line.append({"date": item["date"], "value": cumulative, "net": int(item.get("net") or 0)})
    return {
        "updated_at": now_iso(),
        "source": "sina-batch+ssga-weights",
        "session_date": session,
        "total": len(rows),
        "advancers": advancers,
        "decliners": decliners,
        "unchanged": unchanged,
        "near_high": near_high,
        "near_low": near_low,
        "weighted_pct": round(weighted, 3),
        "median_pct": round(median([row["day_pct"] for row in rows if row["day_pct"] is not None]), 3),
        "sectors": sector_rows,
        "top_contributors": [pick(row) for row in top],
        "bottom_contributors": [pick(row) for row in bottom],
        "ad_line": ad_line,
        "rows": [pick(row, keep_sector=True) for row in rows],
    }


def pick(row: dict, keep_sector: bool = False) -> dict:
    out = {
        "ticker": row["ticker"],
        "name_zh": row["name_zh"],
        "price": row["price"],
        "day_pct": row["day_pct"],
        "weight": row["weight"],
        "contribution": row.get("contribution"),
        "mcap": row.get("mcap"),
        "pe": row.get("pe"),
    }
    if keep_sector:
        out["sector"] = row.get("sector")
    return out


def median(values: list[float]) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    mid = len(ordered) // 2
    if len(ordered) % 2 == 1:
        return ordered[mid]
    return (ordered[mid - 1] + ordered[mid]) / 2


def latest_session(rows: list[dict], quotes: dict) -> str:
    for row in quotes.values():
        stamp = str(row.get("stamp") or "")
        if len(stamp) >= 10:
            return stamp[:10]
    return date.today().isoformat()


def write_universe(out: Path) -> None:
    path = out / "universe.json"
    previous = load_json(path)
    fresh = build_universe()
    if not fresh:
        if previous:
            print("keep universe: 上游没有新数", flush=True)
        else:
            print("universe failed and nothing to keep", flush=True)
        return
    if not fresh.get("as_of") and previous.get("as_of"):
        fresh["as_of"] = previous["as_of"]
    save_json(path, fresh)
    print(f"universe n={fresh['count']} unmapped={len(fresh['unmapped'])} as_of={fresh.get('as_of')}", flush=True)


def write_breadth(out: Path) -> None:
    universe = load_json(out / "universe.json")
    if not universe.get("members"):
        print("breadth skipped: universe missing", flush=True)
        return
    tickers = [member["ticker"] for member in universe["members"] if member.get("ticker")]
    quotes = sina_quotes(tickers)
    if len(quotes) < 300:
        print(f"breadth skipped: quotes only {len(quotes)}", flush=True)
        return
    path = out / "breadth.json"
    previous = load_json(path)
    payload = build_breadth(universe, quotes, previous)
    if not payload:
        print("keep breadth: 这一轮不完整", flush=True)
        return
    save_json(path, payload)
    print(
        f"breadth {payload['session_date']} up={payload['advancers']} down={payload['decliners']} "
        f"total={payload['total']} sectors={len(payload['sectors'])}",
        flush=True,
    )


STEPS = {"universe": write_universe, "breadth": write_breadth}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="json 目录")
    parser.add_argument("--only", default="", help="逗号分隔：universe,breadth")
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
