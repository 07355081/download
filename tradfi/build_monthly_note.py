# -*- coding: utf-8 -*-
"""2026 年 11 月 TradFi 月报。

只读本机 parquet 湖，试一次公开行情，写出中文月报。
不改现货/流量月报脚本，不连接 VPS。

用法（在 WSL 里，本机 DuckDB 装在那边）:
  python3 tradfi/build_monthly_note.py
  python3 tradfi/build_monthly_note.py --from-json
  python3 tradfi/build_monthly_note.py --from-json --no-fetch
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import math
import platform
import subprocess
import sys
import time
import traceback
import urllib.error
import urllib.request
import zipfile
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import _common as C  # noqa: E402

EPOCH = date(1970, 1, 1)
PREV_MONTH = date(2026, 10, 1)
CURR_MONTH = date(2026, 11, 1)
NEXT_MONTH = date(2026, 12, 1)
JUN0 = (date(2026, 6, 1) - EPOCH).days
PREV0 = (PREV_MONTH - EPOCH).days
CURR0 = (CURR_MONTH - EPOCH).days
NEXT0 = (NEXT_MONTH - EPOCH).days
MONTH_END = {"2026-10": "2026-10-31", "2026-11": "2026-11-30"}
MONTH_DAYS = {"2026-10": CURR0 - PREV0, "2026-11": NEXT0 - CURR0}
NY = ZoneInfo("America/New_York")
UA = "Mozilla/5.0 (compatible; tradfi-monthly/1.0)"

LAKE = "/mnt/d/data-lake" if Path("/mnt/d/data-lake").exists() else "D:/data-lake"
OUT_DIR = HERE / "output"
JSON_PATH = OUT_DIR / "monthly_tradfi_2026-11.json"
TXT_PATH = OUT_DIR / "monthly_narrative_tradfi_2026-11_zh.txt"
EN_PATH = OUT_DIR / "monthly_narrative_tradfi_2026-11_en.txt"
SPLIT_CACHE = OUT_DIR / "listing_split_2026-11.json"

# 与看板 tradfi-stock-meta、stock_perp_flash 同一套名单。
ALIASES = {"SKHX": "SKHYNIX", "SMSN": "SAMSUNG"}
FUNDS = {
    "SOXL", "SOXS", "KORU", "EWY", "QQQX", "DRAM", "XYZ100",
    "SKHY", "SNXX", "MUU", "MVLL",
}
PRE_IPO = {
    "SPCX": "SpaceX",
    "ANTHROPIC": "Anthropic",
    "UNITREE": "宇树",
    "CXMT": "长鑫存储",
    "OPENAI": "OpenAI",
}
# 正股第一个交易日。None 表示这个月报覆盖的月份里还没有正股。
# 判断按稿子自己的月份，不按「永远未上市」。
LISTED_ON: dict[str, date | None] = {
    "SPCX": date(2026, 6, 12),
    "CXMT": date(2026, 7, 27),
    "UNITREE": date(2026, 8, 19),
    "ANTHROPIC": date(2026, 11, 19),
    "OPENAI": None,
}
# 同一公司的另一永续代码，只在个股/未上市成交里合并，不改资金费率的合约行。
VOLUME_FOLD = {"ANT": "ANTHROPIC"}
MONTH_SPAN = {
    "2026-10": (date(2026, 10, 1), date(2026, 10, 31)),
    "2026-11": (date(2026, 11, 1), date(2026, 11, 30)),
}
EN_NAMES = {
    "SNDK": "Sandisk", "SKHYNIX": "SK Hynix", "MU": "Micron", "NVDA": "Nvidia",
    "TSLA": "Tesla", "GOOGL": "Alphabet", "AAPL": "Apple", "MSFT": "Microsoft",
    "AMZN": "Amazon", "BABA": "Alibaba", "ORCL": "Oracle", "AVGO": "Broadcom",
    "AMD": "AMD", "WDC": "Western Digital", "DELL": "Dell", "CRCL": "Circle",
    "MSTR": "Strategy", "COIN": "Coinbase", "HOOD": "Robinhood", "INTC": "Intel",
    "TSM": "TSMC", "SPCX": "SpaceX", "UNITREE": "Unitree", "CXMT": "Changxin Memory",
    "OPENAI": "OpenAI", "ANTHROPIC": "Anthropic", "XAU": "gold", "XAG": "silver",
    "CL": "crude oil", "SOXL": "Direxion Daily Semiconductor Bull 3X",
    "SOXS": "Direxion Daily Semiconductor Bear 3X", "KORU": "KORU",
}
NAMES = {
    "SNDK": "闪迪", "SKHYNIX": "SK 海力士", "MU": "美光", "SAMSUNG": "三星电子",
    "MRVL": "迈威尔", "INTC": "英特尔", "NVDA": "英伟达", "TSLA": "特斯拉",
    "GOOGL": "谷歌", "AAPL": "苹果", "MSFT": "微软", "AMZN": "亚马逊",
    "BABA": "阿里巴巴", "ORCL": "甲骨文", "AVGO": "博通", "AMD": "AMD",
    "WDC": "西部数据", "DELL": "戴尔", "CRCL": "Circle", "MSTR": "Strategy",
    "COIN": "Coinbase", "HOOD": "Robinhood", "NBIS": "Nebius", "CRWV": "CoreWeave",
    "PLTR": "Palantir", "ARM": "ARM", "META": "Meta", "MRNA": "Moderna",
    "RKLB": "Rocket Lab", "LITE": "Lumentum", "COHR": "Coherent", "BE": "Bloom Energy",
    "BMNR": "BitMine", "XAU": "黄金", "XAG": "白银", "CL": "原油",
    "SOXL": "三倍做多半导体", "SOXS": "三倍做空半导体", "TSM": "台积电",
    **PRE_IPO,
}
METALS = {
    "XAU", "XAG", "XPT", "XPD", "XCU", "COPPER", "GOLD", "SILVER",
    "PLATINUM", "PALLADIUM",
}
ENERGY = {
    "CL", "BZ", "BRENT", "WTI", "NATGAS", "NG", "OIL", "USOIL",
    "UKOIL", "WTIOIL", "BRENTOIL",
}
HIST_OI = ("Binance", "Bybit", "Gate")
SECTOR_ZH = {"Stocks": "股票", "Commodities": "商品", "Indices": "指数"}
GOLD_BASES = {"XAU", "GOLD"}
SILVER_BASES = {"XAG", "SILVER"}
FUNDING_MAJORS = ("XAU", "NVDA", "SPCX", "SNDK", "MU", "SKHYNIX")
# 与看板套利同一条线：相对差超过 50% 视为报价尺度不同，不拿来比。
SPREAD_CAP = 0.50
SPREAD_CALLOUT = 0.01
HISTORY_MONTHS = (
    ("2026-06", date(2026, 6, 1), date(2026, 7, 1)),
    ("2026-07", date(2026, 7, 1), date(2026, 8, 1)),
    ("2026-08", date(2026, 8, 1), date(2026, 9, 1)),
    ("2026-09", date(2026, 9, 1), date(2026, 10, 1)),
    ("2026-10", date(2026, 10, 1), date(2026, 11, 1)),
    ("2026-11", date(2026, 11, 1), date(2026, 12, 1)),
)
PREMIUM_NAMES = {
    "TSLA": "TSLA",
    "NVDA": "NVDA",
    "AAPL": "AAPL",
    "XAU": "GC=F",
    "CL": "CL=F",
}
CRYPTO_BASES = set(C.CRYPTO_BASES) | set(C.CRYPTO_OVERRIDE) | {"BNB"}
# 11 月冬令时：美东 9:00–16:00 = 世界时 14:00–21:00。小时线含 9:00 那根，比 9:30 开盘多半小时。
SESSION_HOURS = set(range(14, 21))


def day_to_date(day_i: int) -> date:
    return EPOCH + timedelta(days=int(day_i))


def is_weekday(day_i: int) -> bool:
    return ((int(day_i) + 3) % 7) + 1 <= 5


def month_of(day_i: int) -> str | None:
    if PREV0 <= day_i < CURR0:
        return "2026-10"
    if CURR0 <= day_i < NEXT0:
        return "2026-11"
    return None


def clean_base(raw: str) -> str:
    b = (raw or "").upper().strip()
    for suf in ("-USDT-SWAP", "-USDT", "USDT", "-PERP", "_USDT", "USD"):
        if b.endswith(suf) and len(b) > len(suf) + 1:
            b = b[: -len(suf)]
            break
    return ALIASES.get(b, b)


def preipo_key(base: str) -> str | None:
    b = clean_base(base)
    if b in PRE_IPO:
        return b
    if b.endswith("X") and b[:-1] in PRE_IPO:
        return b[:-1]
    return None


def price_name(base: str) -> str | None:
    b = clean_base(base)
    if b in ("TSLA", "TSLAX"):
        return "TSLA"
    if b in ("NVDA", "NVDAX"):
        return "NVDA"
    if b in ("AAPL", "AAPLX"):
        return "AAPL"
    if b in ("XAU", "GOLD"):
        return "XAU"
    if b in ("CL", "WTI", "USOIL", "WTIOIL"):
        return "CL"
    mapped = C.SYMBOL_SYNONYMS.get(b, b)
    if mapped in ("XAU", "CL"):
        return mapped
    return None


def commodity_bucket(base: str) -> str | None:
    b = C.SYMBOL_SYNONYMS.get(clean_base(base), clean_base(base))
    if b in METALS or clean_base(base) in METALS:
        return "metals"
    if b in ENERGY or clean_base(base) in ENERGY:
        return "energy"
    return None


def label(base: str) -> str:
    key = preipo_key(base) or clean_base(base)
    zh = NAMES.get(key)
    if zh:
        return f"{zh}（{key}）"
    return key


def label_en(base: str) -> str:
    key = preipo_key(base) or clean_base(base)
    name = EN_NAMES.get(key)
    if name and name != key:
        return f"{name} ({key})"
    return key


def _company(base: str) -> str:
    b = clean_base(base)
    return VOLUME_FOLD.get(b, b)


def _partial_month(company: str, month: str) -> bool:
    listed = LISTED_ON.get(company, "ordinary")
    if listed == "ordinary" or listed is None or month not in MONTH_SPAN:
        return False
    start, end = MONTH_SPAN[month]
    return start < listed <= end


def usd_en(n: float | None) -> str:
    """Match the Chinese 亿 rounding, then express it in billions."""
    if n is None or n != n:
        return "—"
    sign = "-" if n < 0 else ""
    yi = abs(n) / 1e8
    if yi >= 100:
        billions = round(yi) / 10
        return f"{sign}${billions:,.1f} billion"
    if yi >= 10:
        billions = round(yi, 1) / 10
        return f"{sign}${billions:,.2f} billion"
    if yi >= 1:
        billions = round(yi, 2) / 10
        return f"{sign}${billions:,.3f} billion"
    millions = abs(n) / 1e6
    return f"{sign}${millions:,.0f} million"


def chg_phrase_en(new: float, old: float) -> str:
    if not old:
        return "with no October comparison"
    p = (new - old) / old * 100
    if abs(p) < 0.05:
        return "roughly flat versus October"
    word = "up" if p > 0 else "down"
    return f"{word} {abs(p):.1f}% MoM"


def usd_cn(n: float | None) -> str:
    if n is None or n != n:
        return "—"
    sign = "-" if n < 0 else ""
    n = abs(n)
    if n >= 1e8:
        v = n / 1e8
        if v >= 100:
            body = f"{v:,.0f}"
        elif v >= 10:
            body = f"{v:,.1f}"
        else:
            body = f"{v:,.2f}"
        return f"{sign}{body} 亿美元"
    if n >= 1e4:
        return f"{sign}{n / 1e4:,.0f} 万美元"
    return f"{sign}{n:,.0f} 美元"


def chg_phrase(new: float, old: float) -> str:
    if not old:
        return "没有 10 月对照"
    p = (new - old) / old * 100
    if abs(p) < 0.05:
        return "与 10 月基本持平"
    verb = "上升" if p > 0 else "下降"
    return f"相较 10 月{verb} {abs(p):.1f}%"


def share(part: float, whole: float) -> str:
    if not whole:
        return "—"
    return f"{part / whole * 100:.1f}%"


def tick(msg: str, t0: float) -> None:
    print(f"[{time.time() - t0:.0f}s] {msg}", flush=True)


def sql_str_list(paths: list[str]) -> str:
    return "[" + ",".join("'" + p.replace("'", "''") + "'" for p in paths) + "]"


def aggregate() -> dict:
    import duckdb

    t0 = time.time()
    con = duckdb.connect()
    con.execute("SET preserve_insertion_order=false")
    price_glob = f"{LAKE}/tradfi-price/**/*_1d.parquet"
    tick("扫描日线", t0)
    con.execute(f"""
        CREATE TABLE px AS
        SELECT exchange, symbol,
               any_value(base) AS base,
               any_value(sector) AS sector,
               any_value(form) AS form,
               day_i,
               max(vol) AS vol,
               arg_max(close, time) AS close
        FROM (
            SELECT exchange,
                   symbol,
                   upper(trim(coalesce(base_asset, ''))) AS base,
                   sector,
                   form,
                   CAST(time AS BIGINT) AS time,
                   CAST(time / 86400000 AS BIGINT) AS day_i,
                   try_cast(volume_usd AS DOUBLE) AS vol,
                   try_cast(close AS DOUBLE) AS close
            FROM read_parquet('{price_glob}', union_by_name=true)
        )
        WHERE sector IN ('Stocks', 'Commodities', 'Indices')
          AND day_i BETWEEN 19000 AND 26000
          AND vol IS NOT NULL
        GROUP BY exchange, symbol, day_i
    """)
    n_px = con.execute("SELECT count(*) FROM px").fetchone()[0]
    tick(f"日线行 {n_px}", t0)

    forms = [
        {"form": r[0] or "(空)", "volume": r[1] or 0}
        for r in con.execute("""
            SELECT coalesce(form, '(空)'), sum(vol)
            FROM px
            WHERE day_i >= ? AND day_i < ?
            GROUP BY 1 ORDER BY 2 DESC
        """, [PREV0, NEXT0]).fetchall()
    ]

    day_map: dict[str, set[int]] = defaultdict(set)
    for ex, day_i in con.execute("""
        SELECT exchange, day_i FROM px
        WHERE day_i >= ? AND day_i < ? AND vol > 0
        GROUP BY 1, 2
    """, [JUN0, NEXT0]).fetchall():
        day_map[ex].add(int(day_i))
    eligible, excluded = _split_complete(day_map, JUN0, NEXT0)
    con.execute("CREATE TABLE eligible(exchange VARCHAR)")
    if eligible:
        con.executemany("INSERT INTO eligible VALUES (?)", [(ex,) for ex in eligible])
    tick(f"纳入 {len(eligible)} 家，剔除 {len(excluded)} 家", t0)
    forms = [
        {"form": r[0] or "(空)", "volume": r[1] or 0}
        for r in con.execute("""
            SELECT coalesce(p.form, '(空)'), sum(p.vol)
            FROM px p
            JOIN eligible e ON p.exchange = e.exchange
            WHERE p.day_i >= ? AND p.day_i < ?
            GROUP BY 1 ORDER BY 2 DESC
        """, [PREV0, NEXT0]).fetchall()
    ]

    sectors = []
    exchanges = []
    weekend = []
    for sector, month, vol in con.execute("""
        SELECT p.sector,
               CASE WHEN p.day_i < ? THEN '2026-10' ELSE '2026-11' END,
               sum(p.vol)
        FROM px p
        JOIN eligible e ON p.exchange = e.exchange
        WHERE p.day_i >= ? AND p.day_i < ? AND p.vol > 0
        GROUP BY 1, 2
    """, [CURR0, PREV0, NEXT0]).fetchall():
        sectors.append({"sector": sector, "month": month, "volume": float(vol or 0)})

    for ex, month, vol in con.execute("""
        SELECT p.exchange,
               CASE WHEN p.day_i < ? THEN '2026-10' ELSE '2026-11' END,
               sum(p.vol)
        FROM px p
        JOIN eligible e ON p.exchange = e.exchange
        WHERE p.day_i >= ? AND p.day_i < ? AND p.vol > 0
        GROUP BY 1, 2
    """, [CURR0, PREV0, NEXT0]).fetchall():
        exchanges.append({"exchange": ex, "month": month, "volume": float(vol or 0)})

    for sector, month, vol in con.execute("""
        SELECT p.sector,
               CASE WHEN p.day_i < ? THEN '2026-10' ELSE '2026-11' END,
               sum(p.vol)
        FROM px p
        JOIN eligible e ON p.exchange = e.exchange
        WHERE p.day_i >= ? AND p.day_i < ?
          AND ((p.day_i + 3) % 7) + 1 >= 6
          AND p.vol > 0
        GROUP BY 1, 2
    """, [CURR0, PREV0, NEXT0]).fetchall():
        weekend.append({"sector": sector, "month": month, "volume": float(vol or 0)})

    bases = [
        {"base": b, "sector": s, "month": m, "volume": float(v or 0)}
        for b, s, m, v in con.execute("""
            SELECT p.base, p.sector,
                   CASE WHEN p.day_i < ? THEN '2026-10' ELSE '2026-11' END,
                   sum(p.vol)
            FROM px p
            JOIN eligible e ON p.exchange = e.exchange
            WHERE p.day_i >= ? AND p.day_i < ? AND p.base <> '' AND p.vol > 0
            GROUP BY 1, 2, 3
        """, [CURR0, PREV0, NEXT0]).fetchall()
    ]

    cb_last = con.execute("""
        SELECT max(day_i) FROM px
        WHERE exchange = 'Coinbase' AND vol > 0 AND day_i < ?
    """, [NEXT0]).fetchone()[0]
    coinbase = {
        "excluded": True,
        "last_day": day_to_date(cb_last).isoformat() if cb_last is not None else None,
    }

    prices = [
        {"base": b, "day": day_to_date(d).isoformat(), "close": float(px), "volume": float(vol)}
        for b, d, px, vol in con.execute("""
            SELECT p.base, p.day_i,
                   sum(p.close * p.vol) / nullif(sum(p.vol), 0),
                   sum(p.vol)
            FROM px p
            JOIN eligible e ON p.exchange = e.exchange
            WHERE p.day_i >= ? AND p.day_i < ?
              AND p.vol > 0 AND p.close IS NOT NULL AND p.base <> ''
            GROUP BY 1, 2
        """, [CURR0, NEXT0]).fetchall()
        if price_name(b)
    ]
    tick("板块与个股汇总完成", t0)

    session = session_split(con, t0, eligible)
    oi, oi_coverage = load_oi(con, t0)
    funding = load_funding(con, t0, eligible)
    con.close()
    return {
        "sectors": sectors,
        "weekend": weekend,
        "exchanges": exchanges,
        "bases": bases,
        "eligible": eligible,
        "excluded": excluded,
        "coinbase": coinbase,
        "prices": prices,
        "forms": forms,
        "session": session,
        "oi": oi,
        "oi_coverage": oi_coverage,
        "funding": funding,
        "errors": [],
    }


def _split_complete(day_map: dict[str, set[int]], lo: int, hi: int) -> tuple[list[str], list[dict]]:
    """每个自然日都有成交才纳入。缺日的所整段剔除，不把空日写成 0。"""
    need = set(range(lo, hi))
    ok: list[str] = []
    bad: list[dict] = []
    for ex, days in sorted(day_map.items()):
        missing = need - days
        if not missing:
            ok.append(ex)
            continue
        last = max(days) if days else None
        bad.append({
            "exchange": ex,
            "last_day": day_to_date(last).isoformat() if last is not None else None,
            "missing_days": len(missing),
        })
    return ok, bad


def session_split(con, t0: float, eligible: list[str]) -> list[dict]:
    """本月全部已纳入合约的小时线，按板块加总美股时段占比。"""
    if not eligible:
        return []
    glob = f"{LAKE}/tradfi-price/**/*_1h.parquet"
    hours = ",".join(str(h) for h in sorted(SESSION_HOURS))
    tick("扫描全部小时线", t0)
    rows = con.execute(f"""
        SELECT sector,
               sum(CASE WHEN hour_utc IN ({hours}) THEN vol ELSE 0 END),
               sum(CASE WHEN hour_utc IN ({hours}) THEN 0 ELSE vol END)
        FROM (
            SELECT sector,
                   CAST((CAST(time AS BIGINT) / 3600000) % 24 AS INTEGER) AS hour_utc,
                   try_cast(volume_usd AS DOUBLE) AS vol
            FROM read_parquet('{glob}', union_by_name=true)
            WHERE sector IN ('Stocks', 'Commodities', 'Indices')
              AND exchange IN (SELECT exchange FROM eligible)
              AND CAST(time / 86400000 AS BIGINT) >= {CURR0}
              AND CAST(time / 86400000 AS BIGINT) < {NEXT0}
              AND try_cast(volume_usd AS DOUBLE) > 0
        )
        GROUP BY sector
    """).fetchall()
    by = {sector: (float(session or 0), float(off or 0)) for sector, session, off in rows}
    out = []
    total_session = sum(v[0] for v in by.values())
    total_off = sum(v[1] for v in by.values())
    if total_session + total_off > 0:
        out.append({"name": "ALL", "session": total_session, "off": total_off})
    for key in SECTOR_ZH:
        session, off = by.get(key, (0.0, 0.0))
        if session + off > 0:
            out.append({"name": key, "session": session, "off": off})
    tick("小时线汇总完成", t0)
    return out


def load_oi(con, t0: float) -> tuple[list[dict], list[dict]]:
    glob = f"{LAKE}/tradfi-oi/**/*_1d.parquet"
    tick("扫描持仓", t0)
    rows = con.execute(f"""
        SELECT exchange, sector, day_i, sum(oi)
        FROM (
            SELECT exchange, sector, symbol,
                   CAST(time / 86400000 AS BIGINT) AS day_i,
                   max(try_cast(oi_usd AS DOUBLE)) AS oi
            FROM read_parquet('{glob}', union_by_name=true)
            WHERE sector IN ('Stocks', 'Commodities', 'Indices')
              AND CAST(time / 86400000 AS BIGINT) >= {PREV0}
              AND CAST(time / 86400000 AS BIGINT) < {NEXT0}
            GROUP BY 1, 2, 3, 4
        )
        WHERE oi > 0
        GROUP BY 1, 2, 3
    """).fetchall()
    tick(f"持仓日 {len(rows)}", t0)
    packed = defaultdict(list)
    covered: dict[tuple[str, str], set[int]] = defaultdict(set)
    for ex, sector, day_i, oi in rows:
        month = month_of(int(day_i))
        if not month:
            continue
        packed[(ex, sector, month)].append((int(day_i), float(oi)))
        covered[(ex, month)].add(int(day_i))
    out = []
    for (ex, sector, month), points in packed.items():
        day_i, oi = max(points, key=lambda x: x[0])
        out.append({
            "exchange": ex,
            "sector": sector,
            "month": month,
            "day": day_to_date(day_i).isoformat(),
            "oi": oi,
        })
    coverage = []
    for (ex, month), days in covered.items():
        last = max(days)
        coverage.append({
            "exchange": ex,
            "month": month,
            "days": len(days),
            "expected": MONTH_DAYS[month],
            "last": day_to_date(last).isoformat(),
        })
    return out, coverage


def load_funding(con, t0: float, eligible: list[str]) -> list[dict]:
    glob = f"{LAKE}/tradfi-funding/**/*.parquet"
    oct_ms = CURR0 * 86_400_000
    nov_ms = NEXT0 * 86_400_000
    tick("扫描资金费率", t0)
    rows = con.execute(f"""
        SELECT exchange,
               upper(trim(coalesce(base_asset, ''))),
               any_value(sector),
               sum(try_cast(rate AS DOUBLE)),
               count(*)
        FROM read_parquet('{glob}', union_by_name=true)
        WHERE time >= {oct_ms} AND time < {nov_ms}
        GROUP BY 1, 2
        HAVING count(*) >= 20
    """).fetchall()
    tick(f"费率序列 {len(rows)}", t0)
    allow = set(eligible)
    return [
        {"exchange": ex, "base": b, "sector": s, "cum": float(cum or 0), "n": int(n)}
        for ex, b, s, cum, n in rows
        if b and cum is not None and ex in allow
    ]


def curl_bytes(url: str, timeout: int = 12) -> bytes | None:
    """curl --max-time 是总时限。urllib 的 timeout 只管两次读之间的间隔，大响应会一直挂着。"""
    try:
        proc = subprocess.run(
            ["curl", "-fsS", "--max-time", str(timeout), "-A", UA, url],
            capture_output=True,
            timeout=timeout + 3,
        )
    except (subprocess.TimeoutExpired, OSError):
        return None
    if proc.returncode != 0 or not proc.stdout:
        return None
    return proc.stdout


def curl_json(url: str, timeout: int = 12):
    blob = curl_bytes(url, timeout)
    if not blob:
        return None
    try:
        return json.loads(blob.decode("utf-8", "replace"))
    except json.JSONDecodeError:
        return None


def fetch_yahoo() -> dict | None:
    out = {"quotes": {}, "error": None}
    start = int(datetime(2026, 9, 20, tzinfo=timezone.utc).timestamp())
    end = int(datetime(2026, 11, 5, tzinfo=timezone.utc).timestamp())
    first = True
    for yahoo in PREMIUM_NAMES.values():
        url = (
            "https://query1.finance.yahoo.com/v8/finance/chart/"
            f"{urllib.request.quote(yahoo)}?interval=1d&period1={start}&period2={end}"
        )
        payload = curl_json(url, 12)
        if not payload:
            if first:
                return {"quotes": {}, "error": "Yahoo 在这台电脑上没有返回日线"}
            continue
        first = False
        result = ((payload.get("chart") or {}).get("result") or [None])[0]
        if not result:
            continue
        stamps = result.get("timestamp") or []
        closes = ((result.get("indicators") or {}).get("quote") or [{}])[0].get("close") or []
        series = {}
        for ts, close in zip(stamps, closes):
            if close is None or ts is None:
                continue
            ny = datetime.fromtimestamp(int(ts), NY).date().isoformat()
            utc = datetime.fromtimestamp(int(ts), timezone.utc).date().isoformat()
            series[ny] = {"ny": ny, "utc": utc, "close": float(close)}
        if series:
            out["quotes"][yahoo] = series
    if not out["quotes"]:
        out["error"] = out["error"] or "Yahoo 日线为空"
        return out
    return out


def stock_tickers(stats: dict) -> list[str]:
    scores: dict[str, float] = defaultdict(float)
    for row in stats.get("bases") or []:
        if row.get("sector") != "Stocks" or row.get("month") != "2026-11":
            continue
        b = clean_base(row["base"])
        if b in FUNDS or preipo_key(b):
            continue
        if b.endswith("STOCK") and len(b) > 5:
            b = b[:-5]
        if (
            b.endswith("X")
            and b[:-1].isalpha()
            and len(b) > 2
            and b[:-1] not in CRYPTO_BASES
            and b not in FUNDS
        ):
            b = b[:-1]
        if b.isalpha() and 1 <= len(b) <= 8 and b not in CRYPTO_BASES and b not in FUNDS:
            scores[b] += float(row["volume"])
    return [b for b, _ in sorted(scores.items(), key=lambda kv: -kv[1])]


def fetch_bstocks(stats: dict) -> dict:
    """不拉 17MB 的 exchangeInfo。用永续里出现过的股票代码去对 {代码}BUSDT 的月度 K 线。"""
    tickers = stock_tickers(stats)
    if not tickers:
        return {"error": "没有可对照的股票代码", "discovered": 0, "with_klines": 0, "volume": 0}

    def one(ticker: str) -> tuple[str, float] | None:
        sym = f"{ticker}BUSDT"
        url = (
            "https://data.binance.vision/data/spot/monthly/klines/"
            f"{sym}/1d/{sym}-1d-2026-11.zip"
        )
        blob = curl_bytes(url, 8)
        if not blob:
            return None
        try:
            with zipfile.ZipFile(io.BytesIO(blob)) as zf:
                name = zf.namelist()[0]
                text = zf.read(name).decode("utf-8", "replace")
        except (zipfile.BadZipFile, IndexError, OSError):
            return None
        total = 0.0
        for row in csv.reader(io.StringIO(text)):
            if len(row) < 8:
                continue
            try:
                open_ms = int(float(row[0]))
                if open_ms > 10**15:
                    open_ms //= 1000
                elif open_ms < 10**12:
                    open_ms *= 1000
                if not (CURR0 * 86_400_000 <= open_ms < NEXT0 * 86_400_000):
                    continue
                total += float(row[7])
            except ValueError:
                continue
        if total <= 0:
            return None
        return sym, total

    volume = 0.0
    got: list[str] = []
    with ThreadPoolExecutor(max_workers=8) as pool:
        futs = {pool.submit(one, ticker): ticker for ticker in tickers}
        for fut in as_completed(futs):
            val = fut.result()
            if not val:
                continue
            got.append(val[0])
            volume += val[1]
    return {
        "discovered": len(tickers),
        "with_klines": len(got),
        "volume": volume,
        "sample": sorted(got)[:12],
        "partial": True,
        "error": None if got else "按永续合约股票代码去对 bStocks，没有本月 K 线",
    }


def fetch_gate_spot(stats: dict) -> dict:
    """全量币种表在这台电脑上很慢。只对永续成交靠前的代码试 {代码}_USDT 和 {代码}X_USDT。"""
    tickers = stock_tickers(stats)[:25]
    if not tickers:
        return {"error": "没有可对照的股票代码", "volume": 0, "pairs": 0, "discovered": 0}
    start = int(datetime(2026, 10, 1, tzinfo=timezone.utc).timestamp())
    end = int(datetime(2026, 11, 1, tzinfo=timezone.utc).timestamp())
    # Gate 代币化股票现货多用代码末尾的 X，避免 TSLA_USDT 这种名字撞上别的币。
    pairs = [f"{b}X_USDT" for b in tickers]

    def one(pair: str) -> tuple[str, float] | None:
        url = (
            "https://api.gateio.ws/api/v4/spot/candlesticks"
            f"?currency_pair={urllib.request.quote(pair)}&interval=1d&from={start}&to={end}"
        )
        data = curl_json(url, 12)
        if not isinstance(data, list):
            return None
        total = 0.0
        n = 0
        for row in data:
            if not isinstance(row, (list, tuple)) or len(row) < 2:
                continue
            try:
                ts = int(float(row[0]))
                if start <= ts < end:
                    total += float(row[1])
                    n += 1
            except (TypeError, ValueError):
                continue
        if n == 0 or total <= 0:
            return None
        return pair, total

    volume = 0.0
    got: list[str] = []
    with ThreadPoolExecutor(max_workers=6) as pool:
        futs = [pool.submit(one, pair) for pair in pairs]
        for fut in as_completed(futs):
            val = fut.result()
            if not val:
                continue
            got.append(val[0])
            volume += val[1]
    return {
        "error": None if got else "靠前的股票代码在 Gate 现货上没有本月日线",
        "volume": volume,
        "pairs": len(got),
        "discovered": len(pairs),
        "sample": sorted(got)[:12],
        "partial": True,
    }


def fetch_public(stats: dict) -> dict:
    print("试拉 Yahoo / 币安 bStocks / Gate 现货", flush=True)
    yahoo = fetch_yahoo()
    print("  yahoo", "ok" if yahoo and yahoo.get("quotes") else yahoo, flush=True)
    bstocks = fetch_bstocks(stats)
    print(
        "  bstocks",
        {k: bstocks.get(k) for k in ("discovered", "with_klines", "volume", "error", "sample")},
        flush=True,
    )
    gate = fetch_gate_spot(stats)
    print(
        "  gate",
        {k: gate.get(k) for k in ("discovered", "pairs", "volume", "error", "sample")},
        flush=True,
    )
    return {"yahoo": yahoo, "bstocks": bstocks, "gate": gate}


def vol_of(rows: list[dict], **want) -> float:
    total = 0.0
    for row in rows:
        if all(row.get(k) == v for k, v in want.items()):
            total += float(row["volume"])
    return total


def build_premiums(stats: dict, yahoo: dict | None) -> list[dict]:
    if not yahoo or not yahoo.get("quotes"):
        return []
    perp: dict[str, dict[str, list[tuple[float, float]]]] = defaultdict(lambda: defaultdict(list))
    for row in stats.get("prices") or []:
        name = price_name(row["base"])
        if not name or name not in PREMIUM_NAMES:
            continue
        perp[name][row["day"]].append((float(row["close"]), float(row["volume"])))
    perp_close: dict[str, dict[str, float]] = {}
    for name, days in perp.items():
        perp_close[name] = {}
        for day, parts in days.items():
            den = sum(v for _, v in parts)
            if den <= 0:
                continue
            perp_close[name][day] = sum(px * v for px, v in parts) / den

    results = []
    for name, yahoo_sym in PREMIUM_NAMES.items():
        series = (yahoo.get("quotes") or {}).get(yahoo_sym) or {}
        if not series or name not in perp_close:
            continue
        # 纽约日期与世界时日期，取重叠更多的一边。
        def premiums(field: str) -> list[tuple[str, float]]:
            got = []
            for day, px in perp_close[name].items():
                match = next((item for item in series.values() if item[field] == day), None)
                if not match or not match["close"]:
                    continue
                prem = (px - match["close"]) / match["close"]
                if abs(prem) > 0.5:
                    continue
                got.append((day, prem))
            return got

        ny = premiums("ny")
        utc = premiums("utc")
        chosen = ny if len(ny) >= len(utc) else utc
        if len(chosen) < 10:
            continue
        abs_sorted = sorted(abs(p) for _, p in chosen)
        median = abs_sorted[len(abs_sorted) // 2]
        if median > 0.15:
            continue
        avg = sum(p for _, p in chosen) / len(chosen)
        extreme_day, extreme = max(chosen, key=lambda item: abs(item[1]))
        results.append({
            "name": name,
            "yahoo": yahoo_sym,
            "days": len(chosen),
            "avg": avg,
            "extreme_day": extreme_day,
            "extreme": extreme,
            "future": yahoo_sym.endswith("=F"),
        })
    return results


def funding_highlights(stats: dict) -> tuple[list[dict], list[dict]]:
    vol: dict[str, float] = defaultdict(float)
    for row in stats["bases"]:
        if row["month"] != "2026-11":
            continue
        keys = {row["base"], clean_base(row["base"])}
        stripped = clean_base(row["base"])
        if stripped.endswith("STOCK") and len(stripped) > 5:
            keys.add(stripped[:-5])
        pre = preipo_key(row["base"])
        if pre:
            keys.add(pre)
        for key in keys:
            vol[key] += row["volume"]
    best: dict[str, dict] = {}
    worst: dict[str, dict] = {}
    for row in stats["funding"]:
        keys = {row["base"], clean_base(row["base"])}
        pre = preipo_key(row["base"])
        if pre:
            keys.add(pre)
        if max(vol.get(k, 0) for k in keys) < 5e7:
            continue
        base = pre or clean_base(row["base"])
        item = {**row, "base": base}
        if base not in best or item["cum"] > best[base]["cum"]:
            best[base] = item
        if base not in worst or item["cum"] < worst[base]["cum"]:
            worst[base] = item
    top = sorted(best.values(), key=lambda r: -r["cum"])[:3]
    top_bases = {r["base"] for r in top}
    bottom = [r for r in sorted(worst.values(), key=lambda r: r["cum"]) if r["base"] not in top_bases][:3]
    return top, bottom


def _month_bounds() -> list[tuple[str, int, int]]:
    return [(name, (lo - EPOCH).days, (hi - EPOCH).days) for name, lo, hi in HISTORY_MONTHS]


def _fold_base(raw: str) -> str:
    b = clean_base(raw)
    if b.endswith("STOCK") and len(b) > 5:
        b = b[:-5]
    mapped = C.SYMBOL_SYNONYMS.get(b, b)
    if mapped in GOLD_BASES:
        return "XAU"
    if mapped in SILVER_BASES:
        return "XAG"
    return b


def _keep_same_scale(legs: list[tuple[str, float, float]]) -> list[tuple[str, float, float]]:
    """丢掉和锚定价差超过 50% 的所。成交最大的所若是另一种尺度，改用其余所里成交最大的做锚。"""
    if len(legs) < 2:
        return []

    def cluster(anchor: float) -> list[tuple[str, float, float]]:
        if anchor <= 0:
            return []
        return [leg for leg in legs if abs(leg[1] / anchor - 1) <= SPREAD_CAP]

    ranked = sorted(legs, key=lambda leg: leg[2], reverse=True)
    kept = cluster(ranked[0][1])
    if len(kept) >= 2:
        return kept
    rest = [leg for leg in ranked if leg not in kept]
    if not rest:
        return []
    kept = cluster(rest[0][1])
    return kept if len(kept) >= 2 else []


def _eligible_sentence(stats: dict) -> str:
    excluded = stats.get("excluded") or []
    if not excluded:
        return "只计入 6 月至 11 月每个自然日都有成交的交易所。"
    bits = []
    for row in excluded:
        last = row.get("last_day") or "更早"
        bits.append(f"{row['exchange']}（价格日线停在 {last}）")
    return (
        "只计入 6 月至 11 月每个自然日都有成交的交易所。"
        "序列中断、未纳入的是 " + "、".join(bits) + "。"
        "空日不补 0，也不把缺数写成下降或拿来比谁更差。"
    )


def _oi_mom_names(stats: dict) -> list[str]:
    by: dict[str, dict[str, dict]] = defaultdict(dict)
    for row in stats.get("oi_coverage") or []:
        by[row["exchange"]][row["month"]] = row
    names = []
    for ex, months in by.items():
        if all(
            (row := months.get(month)) and row["days"] == row["expected"]
            for month in ("2026-10", "2026-11")
        ):
            names.append(ex)
    order = {name: i for i, name in enumerate(HIST_OI)}
    names.sort(key=lambda name: (order.get(name, 99), name))
    return names


def _oi_complete(con) -> list[str]:
    """上月和本月每个自然日都有正持仓，才进入环比和日均。"""
    root = Path(LAKE) / "tradfi-oi"
    if not root.exists():
        return []
    need = set(range(PREV0, NEXT0))
    found = []
    for ex_dir in sorted(p for p in root.iterdir() if p.is_dir()):
        try:
            rows = con.execute(f"""
                SELECT DISTINCT CAST(time / 86400000 AS BIGINT)
                FROM read_parquet('{ex_dir.as_posix()}/*_1d.parquet', union_by_name=true)
                WHERE CAST(time / 86400000 AS BIGINT) >= {PREV0}
                  AND CAST(time / 86400000 AS BIGINT) < {NEXT0}
                  AND try_cast(oi_usd AS DOUBLE) > 0
            """).fetchall()
        except Exception:
            continue
        days = {int(r[0]) for r in rows}
        if need <= days:
            found.append(ex_dir.name)
    order = {name: i for i, name in enumerate(HIST_OI)}
    found.sort(key=lambda name: (order.get(name, 99), name))
    return found


def extend_from_lake(stats: dict) -> None:
    """补 6–11 月对照、合约个数、持仓日均、跨所收盘差。失败则保留已有正文。"""
    import duckdb

    t0 = time.time()
    jun0 = (date(2026, 6, 1) - EPOCH).days
    con = duckdb.connect()
    con.execute("SET preserve_insertion_order=false")
    tick("补扫 6–11 月日线", t0)
    con.execute(f"""
        CREATE TABLE px AS
        SELECT exchange, symbol,
               any_value(base) AS base,
               any_value(sector) AS sector,
               day_i,
               max(vol) AS vol,
               arg_max(close, time) AS close
        FROM (
            SELECT exchange, symbol,
                   upper(trim(coalesce(base_asset, ''))) AS base,
                   sector,
                   CAST(time AS BIGINT) AS time,
                   CAST(time / 86400000 AS BIGINT) AS day_i,
                   try_cast(volume_usd AS DOUBLE) AS vol,
                   try_cast(close AS DOUBLE) AS close
            FROM read_parquet('{LAKE}/tradfi-price/**/*_1d.parquet', union_by_name=true)
        )
        WHERE sector IN ('Stocks', 'Commodities', 'Indices')
          AND day_i >= {jun0} AND day_i < {NEXT0}
          AND vol IS NOT NULL AND vol > 0
        GROUP BY exchange, symbol, day_i
    """)
    if stats.get("eligible"):
        eligible = list(stats["eligible"])
    else:
        day_map: dict[str, set[int]] = defaultdict(set)
        for ex, day_i in con.execute("""
            SELECT exchange, day_i FROM px WHERE vol > 0 GROUP BY 1, 2
        """).fetchall():
            day_map[ex].add(int(day_i))
        eligible, excluded = _split_complete(day_map, jun0, NEXT0)
        stats["eligible"] = eligible
        stats["excluded"] = excluded
    con.execute("CREATE TABLE eligible(exchange VARCHAR)")
    if eligible:
        con.executemany("INSERT INTO eligible VALUES (?)", [(ex,) for ex in eligible])
    history = []
    for month, lo, hi in _month_bounds():
        vol = con.execute("""
            SELECT coalesce(sum(p.vol), 0)
            FROM px p
            JOIN eligible e ON p.exchange = e.exchange
            WHERE p.day_i >= ? AND p.day_i < ?
        """, [lo, hi]).fetchone()[0]
        history.append({"month": month, "volume": float(vol or 0), "days": hi - lo})
    counts = []
    for month, lo, hi in _month_bounds():
        n = con.execute("""
            SELECT count(*) FROM (
                SELECT p.exchange, p.symbol
                FROM px p
                JOIN eligible e ON p.exchange = e.exchange
                WHERE p.day_i >= ? AND p.day_i < ?
                GROUP BY 1, 2
            )
        """, [lo, hi]).fetchone()[0]
        counts.append({"month": month, "symbols": int(n)})
    rows = con.execute("""
        SELECT p.exchange, p.base, p.day_i,
               sum(p.close * p.vol) / nullif(sum(p.vol), 0),
               sum(p.vol)
        FROM px p
        JOIN eligible e ON p.exchange = e.exchange
        WHERE p.day_i >= ? AND p.day_i < ?
          AND p.close IS NOT NULL AND p.close > 0
        GROUP BY 1, 2, 3
    """, [CURR0, NEXT0]).fetchall()
    # name -> day -> exchange -> [加权价格分子, 成交]
    book: dict[str, dict[int, dict[str, list[float]]]] = defaultdict(
        lambda: defaultdict(lambda: defaultdict(lambda: [0.0, 0.0]))
    )
    for ex, base, day_i, px, vol in rows:
        key = preipo_key(base) or _fold_base(base)
        if key not in FUNDING_MAJORS or not px or not vol:
            continue
        cell = book[key][int(day_i)][ex]
        cell[0] += float(px) * float(vol)
        cell[1] += float(vol)
    spreads = []
    for name in FUNDING_MAJORS:
        gaps = []
        high_n: dict[str, int] = defaultdict(int)
        low_n: dict[str, int] = defaultdict(int)
        for _day, by_ex in book.get(name, {}).items():
            legs = [
                (ex, weighted / den, den)
                for ex, (weighted, den) in by_ex.items()
                if den >= 1e6 and weighted > 0
            ]
            kept = _keep_same_scale(legs)
            if len(kept) < 2:
                continue
            hi = max(kept, key=lambda leg: leg[1])
            lo = min(kept, key=lambda leg: leg[1])
            if lo[1] <= 0:
                continue
            gaps.append((hi[1] - lo[1]) / lo[1])
            high_n[hi[0]] += 1
            low_n[lo[0]] += 1
        if len(gaps) < 10:
            continue
        gaps.sort()
        spreads.append({
            "name": name,
            "median": gaps[len(gaps) // 2],
            "days": len(gaps),
            "high": max(high_n, key=high_n.get),
            "low": max(low_n, key=low_n.get),
        })
    tick("补扫持仓日均", t0)
    complete = _oi_complete(con)
    oi_rows = []
    for ex in complete:
        safe = ex.replace("'", "''")
        oi_rows.extend(con.execute(f"""
            SELECT '{safe}', day_i, sum(oi) FROM (
                SELECT symbol, CAST(time / 86400000 AS BIGINT) AS day_i,
                       max(try_cast(oi_usd AS DOUBLE)) AS oi
                FROM read_parquet('{LAKE}/tradfi-oi/{safe}/*_1d.parquet', union_by_name=true)
                WHERE CAST(time / 86400000 AS BIGINT) >= {CURR0}
                  AND CAST(time / 86400000 AS BIGINT) < {NEXT0}
                GROUP BY 1, 2
            )
            WHERE oi > 0
            GROUP BY 1, 2
        """).fetchall())
    con.close()
    by_ex: dict[str, list[float]] = defaultdict(list)
    for _ex, _day, oi in oi_rows:
        by_ex[_ex].append(float(oi))
    oi_avg = {
        "exchanges": complete,
        "by_exchange": {ex: (sum(vals) / len(vals) if vals else 0) for ex, vals in by_ex.items()},
        "days": {ex: len(vals) for ex, vals in by_ex.items()},
    }
    oi_avg["total"] = sum(oi_avg["by_exchange"].values())
    stats["extend"] = {
        "history": history,
        "symbols": counts,
        "spreads": spreads,
        "oi_avg": oi_avg,
    }
    tick("月报补充扫完", t0)


def _split_bases() -> list[str]:
    found: list[str] = []
    for base, listed in LISTED_ON.items():
        if listed is None:
            continue
        if any(start < listed <= end for start, end in MONTH_SPAN.values()):
            found.append(base)
    for raw, company in VOLUME_FOLD.items():
        listed = LISTED_ON.get(company)
        if listed is None:
            continue
        if any(start < listed <= end for start, end in MONTH_SPAN.values()):
            found.append(raw)
    return sorted(set(found))


def ensure_listing_split(stats: dict) -> None:
    """Day-split volume for a name that lists inside October or November.

    A month entirely before the first cash session stays unlisted. A month that
    starts on or after that session is listed in full. Only the month that
    contains the session is split, and the split is read from the lake.
    """
    if stats.get("listing_split"):
        return
    if SPLIT_CACHE.exists():
        stats["listing_split"] = json.loads(SPLIT_CACHE.read_text(encoding="utf-8"))
        return
    bases = _split_bases()
    if not bases:
        stats["listing_split"] = {}
        return
    import duckdb

    listed_by_base = {base: LISTED_ON[_company(base)] for base in bases}
    con = duckdb.connect()
    con.execute("SET preserve_insertion_order=false")
    price_glob = f"{LAKE}/tradfi-price/**/*_1d.parquet"
    base_sql = ", ".join("'" + b.replace("'", "") + "'" for b in bases)
    ex_sql = ", ".join("'" + ex.replace("'", "") + "'" for ex in (stats.get("eligible") or []))
    rows = con.execute(
        f"""
        WITH px AS (
          SELECT exchange,
                 upper(trim(coalesce(base_asset, ''))) AS base,
                 CAST(time / 86400000 AS BIGINT) AS day_i,
                 max(try_cast(volume_usd AS DOUBLE)) AS vol
          FROM read_parquet('{price_glob}', union_by_name=true)
          WHERE sector = 'Stocks'
            AND upper(trim(coalesce(base_asset, ''))) IN ({base_sql})
            AND CAST(time / 86400000 AS BIGINT) BETWEEN {PREV0} AND {NEXT0 - 1}
          GROUP BY 1, 2, 3
        )
        SELECT base, day_i, sum(vol)
        FROM px
        WHERE exchange IN ({ex_sql}) AND vol > 0
        GROUP BY 1, 2
        """
    ).fetchall()
    con.close()
    split: dict[str, dict[str, dict[str, float]]] = {}
    for base, day_i, vol in rows:
        listed = listed_by_base.get(base)
        if listed is None:
            continue
        day = day_to_date(int(day_i))
        month = month_of(int(day_i))
        if month is None:
            continue
        slot = split.setdefault(base, {}).setdefault(month, {"before": 0.0, "after": 0.0})
        slot["before" if day < listed else "after"] += float(vol or 0)
    stats["listing_split"] = split
    SPLIT_CACHE.write_text(json.dumps(split), encoding="utf-8")


def _stock_buckets(stats: dict) -> tuple[dict, dict, dict]:
    """Listed means the share had listed by that month, not a permanent exclude list."""
    split = stats.get("listing_split") or {}
    stock_vol = defaultdict(lambda: {"2026-10": 0.0, "2026-11": 0.0})
    pre_vol = defaultdict(lambda: {"2026-10": 0.0, "2026-11": 0.0})
    etf_vol = defaultdict(lambda: {"2026-10": 0.0, "2026-11": 0.0})
    raw: dict[tuple[str, str], float] = defaultdict(float)
    for row in stats["bases"]:
        if row["sector"] != "Stocks":
            continue
        raw[(clean_base(row["base"]), row["month"])] += row["volume"]
    for (base, month), volume in raw.items():
        if base in FUNDS:
            etf_vol[base][month] += volume
            continue
        company = VOLUME_FOLD.get(base, base)
        if _partial_month(company, month):
            parts = (split.get(base) or {}).get(month)
            if not parts:
                raise SystemExit(f"缺少 {base} {month} 的上市日拆分")
            stock_vol[company][month] += float(parts["after"])
            pre_vol[company][month] += float(parts["before"])
            continue
        listed = LISTED_ON.get(company, "ordinary")
        start, end = MONTH_SPAN[month]
        if listed == "ordinary":
            stock_vol[company][month] += volume
        elif listed is None or listed > end:
            pre_vol[company][month] += volume
        elif listed <= start:
            stock_vol[company][month] += volume
        else:
            pre_vol[company][month] += volume
    return stock_vol, pre_vol, etf_vol


def _mom_pct(new: float, old: float) -> float | None:
    if not old:
        return None
    return (new - old) / old * 100


def _title_mom_cn(pct: float) -> str:
    """流量/衍生品月报同款：上升 21.9% / 下降 1.4%。"""
    if abs(pct) < 0.05:
        return "基本持平"
    return f"{'上升' if pct > 0 else '下降'} {abs(pct):.1f}%"


def _bomb_mom(name_zh: str, name_en: str, pct: float, *, volume_word: bool = True) -> tuple[str, str]:
    """爆炸点短句。volume_word=False 时用「杠杆 ETF 升近一倍」这种更短写法。"""
    vol = "成交" if volume_word else ""
    vol_en = " volume" if volume_word else ""
    if pct >= 100:
        times = pct / 100 + 1
        if abs(times - round(times)) < 0.08:
            n = int(round(times))
            zh = f"{name_zh}{vol}升至约 {n} 倍".replace("  ", " ")
            en = f"{name_en}{vol_en} rose to about {n}×"
            return zh, en.strip()
        glue = "" if name_zh.endswith(("板块", "）")) else " "
        zh = f"{name_zh}{glue}{vol}升 {pct:.0f}%".replace("  ", " ")
        en = f"{name_en}{vol_en} up {pct:.0f}%".strip()
        return zh, en
    if pct >= 80:
        zh = f"{name_zh}{(' ' + vol) if vol else ''} 升近一倍".replace("  ", " ")
        en = f"{name_en}{vol_en} nearly doubled".strip()
        return zh, en
    if pct <= -50:
        zh = f"{name_zh} {vol}近乎腰斩".replace("  ", " ")
        en = f"{name_en}{vol_en} nearly halved".strip()
        return zh, en
    verb = "升" if pct > 0 else "降"
    word = "up" if pct > 0 else "down"
    mid = f" {vol}" if vol else ""
    zh = f"{name_zh}{mid}{verb} {abs(pct):.1f}%".replace("  ", " ")
    en = f"{name_en}{vol_en} {word} {abs(pct):.1f}%".strip()
    return zh, en


def build_title(stats: dict, oct_total: float, sep_total: float) -> tuple[str, str]:
    """流量月报同款：品类报告：环比…，爆炸点…（标题不写合计金额）。"""
    sectors = stats["sectors"]
    stock_vol, pre_vol, etf_vol = _stock_buckets(stats)
    stocks_oct = vol_of(sectors, month="2026-11", sector="Stocks")
    bombs: list[tuple[float, str, str, str]] = []

    etf_oct = sum(v["2026-11"] for v in etf_vol.values())
    etf_sep = sum(v["2026-10"] for v in etf_vol.values())
    etf_pct = _mom_pct(etf_oct, etf_sep)
    top_etf = max(etf_vol.items(), key=lambda kv: kv[1]["2026-11"], default=(None, None))
    if etf_pct is not None and abs(etf_pct) >= 50 and etf_oct >= 1e9:
        text_zh, text_en = _bomb_mom("杠杆 ETF", "leveraged ETFs", etf_pct, volume_word=False)
        if top_etf[0] and top_etf[1]["2026-11"] >= 5e9:
            top_pct = _mom_pct(top_etf[1]["2026-11"], top_etf[1]["2026-10"])
            if top_pct is not None and abs(top_pct) >= 80 and top_etf[1]["2026-10"] >= 1e9:
                lead = top_etf[0]
                text_zh = f"{text_zh}，其中 {lead} 升 {top_pct:.0f}%"
                text_en = f"{text_en}, with {lead} up {top_pct:.0f}%"
        bombs.append((abs(etf_pct) + 25, "etf", text_zh, text_en))
    elif top_etf[0]:
        cur, prev = top_etf[1]["2026-11"], top_etf[1]["2026-10"]
        pct = _mom_pct(cur, prev)
        if pct is not None and abs(pct) >= 60 and cur >= 5e9 and prev >= 1e9:
            text_zh, text_en = _bomb_mom(top_etf[0], top_etf[0], pct, volume_word=False)
            bombs.append((abs(pct) + 15, "etf", text_zh, text_en))

    for bucket, min_share, topic, tag_zh, tag_en in (
        (stock_vol, 0.12, "stock", "", ""),
        (pre_vol, 0.08, "preipo", "未上市 ", "unlisted "),
    ):
        ranked = sorted(bucket.items(), key=lambda kv: kv[1]["2026-11"], reverse=True)
        for base, vols in ranked[:2]:
            # A name that lists during the month is not an "unlisted" headline.
            if topic == "preipo" and _partial_month(base, "2026-11"):
                continue
            cur, prev = vols["2026-11"], vols["2026-10"]
            if cur < 5e9 or stocks_oct <= 0:
                continue
            share_now = cur / stocks_oct
            pct = _mom_pct(cur, prev)
            if pct is not None and abs(pct) >= 60 and prev >= 1e9:
                text_zh, text_en = _bomb_mom(f"{tag_zh}{label(base)}", f"{tag_en}{label_en(base)}", pct)
                bombs.append((abs(pct) + share_now * 30, topic, text_zh, text_en))
            elif share_now >= min_share and cur >= 1e10:
                bombs.append(
                    (
                        share_now * 100,
                        topic,
                        f"{tag_zh}{label(base)} 成交 {usd_cn(cur)}，占股票板块 {share(cur, stocks_oct)}",
                        f"{tag_en}{label_en(base)} volume {usd_en(cur)}, {share(cur, stocks_oct)} of stocks",
                    )
                )

    ex_oct = sorted(
        (r for r in stats["exchanges"] if r["month"] == "2026-11"),
        key=lambda r: r["volume"],
        reverse=True,
    )
    ex_sep_map = {r["exchange"]: r["volume"] for r in stats["exchanges"] if r["month"] == "2026-10"}
    ex_sep_ranked = sorted(ex_sep_map.items(), key=lambda kv: kv[1], reverse=True)
    if ex_oct and ex_sep_ranked:
        now_top, prev_top = ex_oct[0]["exchange"], ex_sep_ranked[0][0]
        if now_top != prev_top and ex_oct[0]["volume"] >= 1e9:
            bombs.append((130.0, "exchange", f"{now_top} 超过 {prev_top} 升至第一", f"{now_top} overtook {prev_top} for first"))
        elif len(ex_oct) >= 2 and len(ex_sep_ranked) >= 2:
            now_2, prev_2 = ex_oct[1]["exchange"], ex_sep_ranked[1][0]
            if now_2 != prev_2 and ex_oct[1]["volume"] >= 1e9:
                bombs.append((100.0, "exchange", f"{now_2} 超过 {prev_2} 升至第二", f"{now_2} overtook {prev_2} for second"))
    for r in ex_oct:
        old = ex_sep_map.get(r["exchange"]) or 0
        if old < 1e9:
            continue
        pct = _mom_pct(r["volume"], old)
        if pct is None or abs(pct) < 50:
            continue
        text_zh, text_en = _bomb_mom(r["exchange"], r["exchange"], pct)
        bombs.append((abs(pct) + 12, "exchange", text_zh, text_en))

    sector_best: tuple[float, str, str] | None = None
    sector_en = {"Stocks": "stock sector", "Commodities": "commodity sector", "Indices": "index sector"}
    for key in SECTOR_ZH:
        cur = vol_of(sectors, month="2026-11", sector=key)
        prev = vol_of(sectors, month="2026-10", sector=key)
        pct = _mom_pct(cur, prev)
        if pct is None or cur < 1e9 or abs(pct) < 40:
            continue
        text_zh, text_en = _bomb_mom(SECTOR_ZH[key] + "板块", sector_en[key], pct)
        cand = (abs(pct), text_zh, text_en)
        if sector_best is None or cand[0] > sector_best[0]:
            sector_best = cand
    if sector_best:
        bombs.append((sector_best[0], "sector", sector_best[1], sector_best[2]))

    picked_zh: list[str] = []
    picked_en: list[str] = []
    used_topics: set[str] = set()
    for score, topic, text_zh, text_en in sorted(bombs, key=lambda x: x[0], reverse=True):
        if score < 50 or topic in used_topics:
            continue
        used_topics.add(topic)
        picked_zh.append(text_zh)
        picked_en.append(text_en)
        if len(picked_zh) >= 2:
            break

    mom = _mom_pct(oct_total, sep_total)
    bits_zh: list[str] = []
    bits_en: list[str] = []
    if mom is not None:
        bits_zh.append(f"环比{_title_mom_cn(mom)}")
        bits_en.append(f"MoM {_title_mom_cn(mom).replace('上升', 'up').replace('下降', 'down')}")
    bits_zh.extend(picked_zh)
    bits_en.extend(picked_en)
    head_zh = "2026 年 11 月 TradFi 永续合约成交报告"
    head_en = "November 2026 TradFi Perpetual Futures Volume Report"
    zh = head_zh + ("：" + "，".join(bits_zh) if bits_zh else "")
    en = head_en + (": " + ", ".join(bits_en) if bits_en else "")
    return zh, en


def render(stats: dict) -> str:
    """对外发布正文：紧凑段落 + 图片位，不含截图链与口径附注。"""
    sectors = stats["sectors"]
    oct_total = sum(vol_of(sectors, month="2026-11", sector=s) for s in SECTOR_ZH)
    sep_total = sum(vol_of(sectors, month="2026-10", sector=s) for s in SECTOR_ZH)
    oct_days = MONTH_DAYS["2026-11"]
    sep_days = MONTH_DAYS["2026-10"]
    lines: list[str] = []
    title_zh, _title_en = build_title(stats, oct_total, sep_total)
    lines.append(title_zh)
    lines.append("吴说数据中心统计显示：https://data.wublock123.com/dashboard/tradfi")
    lines.append("")

    bits = []
    for key in ("Stocks", "Commodities", "Indices"):
        cur = vol_of(sectors, month="2026-11", sector=key)
        prev = vol_of(sectors, month="2026-10", sector=key)
        bits.append(f"{SECTOR_ZH[key]} {usd_cn(cur)}（{chg_phrase(cur, prev)}）")
    lines.append(
        "2026 年 11 月，加密交易所股票、商品、指数永续合约按自然日、全天成交合计 "
        f"{usd_cn(oct_total)}（自然日日均 {usd_cn(oct_total / oct_days)}），"
        f"{chg_phrase(oct_total, sep_total)}，"
        f"10 月为 {usd_cn(sep_total)}（自然日日均 {usd_cn(sep_total / sep_days)}）。"
        + "其中" + "，".join(bits) + "。"
    )
    lines.append("")
    lines.append("[图片]")
    lines.append("")

    buckets = {m: {"metals": 0.0, "energy": 0.0, "other": 0.0} for m in ("2026-10", "2026-11")}
    for row in stats["bases"]:
        if row["sector"] != "Commodities" or row["month"] not in buckets:
            continue
        kind = commodity_bucket(row["base"]) or "other"
        buckets[row["month"]][kind] += row["volume"]
    cmd_oct = vol_of(sectors, month="2026-11", sector="Commodities")
    b10, b9 = buckets["2026-11"], buckets["2026-10"]
    metal_parts = {m: {"gold": 0.0, "silver": 0.0} for m in ("2026-10", "2026-11")}
    for row in stats["bases"]:
        if row["sector"] != "Commodities" or row["month"] not in metal_parts:
            continue
        name = _fold_base(row["base"])
        if name == "XAU":
            metal_parts[row["month"]]["gold"] += row["volume"]
        elif name == "XAG":
            metal_parts[row["month"]]["silver"] += row["volume"]
    g10, s10 = metal_parts["2026-11"]["gold"], metal_parts["2026-11"]["silver"]
    metal_line = (
        f"商品成交里，金属 {usd_cn(b10['metals'])}，占商品 {share(b10['metals'], cmd_oct)}，"
        f"{chg_phrase(b10['metals'], b9['metals'])}；"
        f"能源 {usd_cn(b10['energy'])}，占 {share(b10['energy'], cmd_oct)}，"
        f"{chg_phrase(b10['energy'], b9['energy'])}。"
    )
    if g10 or s10:
        metal_line += (
            f"金属里黄金 {usd_cn(g10)}，{chg_phrase(g10, metal_parts['2026-10']['gold'])}；"
            f"白银 {usd_cn(s10)}，{chg_phrase(s10, metal_parts['2026-10']['silver'])}。"
        )
    lines.append(metal_line)
    lines.append("")

    ex_oct = sorted(
        (r for r in stats["exchanges"] if r["month"] == "2026-11"),
        key=lambda r: r["volume"],
        reverse=True,
    )
    ex_sep = {r["exchange"]: r["volume"] for r in stats["exchanges"] if r["month"] == "2026-10"}
    top3 = ex_oct[:3]
    top3_vol = sum(r["volume"] for r in top3)
    top3_txt = "、".join(
        f"{r['exchange']} {usd_cn(r['volume'])}（占 {share(r['volume'], oct_total)}）"
        for r in top3
    )
    movers = []
    for r in ex_oct:
        old = ex_sep.get(r["exchange"]) or 0
        if old < 1e9:
            continue
        movers.append((r["exchange"], r["volume"], (r["volume"] - old) / old))
    movers.sort(key=lambda x: x[2])
    move_txt = ""
    if movers:
        worst, best = movers[0], movers[-1]
        share_pts = []
        for ex, vol, _pct in movers:
            old = ex_sep.get(ex) or 0
            if sep_total <= 0 or oct_total <= 0:
                continue
            share_pts.append((ex, vol / oct_total - old / sep_total))
        share_pts.sort(key=lambda item: item[1])
        share_txt = ""
        if share_pts:
            down, up = share_pts[0], share_pts[-1]
            share_txt = (
                f"份额上升最多的是 {up[0]}（{up[1] * 100:+.1f} 个百分点），"
                f"下降最多的是 {down[0]}（{down[1] * 100:+.1f} 个百分点）。"
            )
        move_txt = (
            f"成交环比升幅最大的是 {best[0]}（{best[2] * 100:+.1f}%），"
            f"降幅最大的是 {worst[0]}（{worst[2] * 100:+.1f}%）。"
            f"{share_txt}"
        )
    lines.append(
        f"按交易所分，前三为 {top3_txt}。前三合计占 {share(top3_vol, oct_total)}。"
        f"{move_txt}"
    )
    lines.append("[图片]")
    lines.append("")

    stock_vol, pre_vol, etf_vol = _stock_buckets(stats)
    ranked = sorted(stock_vol.items(), key=lambda kv: kv[1]["2026-11"], reverse=True)
    top5 = [(b, v) for b, v in ranked if v["2026-11"] > 0][:5]
    stocks_oct = vol_of(sectors, month="2026-11", sector="Stocks")
    top5_sum = sum(v["2026-11"] for _, v in top5)
    parts = [
        f"{label(base)} {usd_cn(v['2026-11'])}（占 {share(v['2026-11'], stocks_oct)}，"
        f"{chg_phrase(v['2026-11'], v['2026-10'])}）"
        for base, v in top5
    ]
    if parts:
        lines.append(
            "上市公司永续合约成交前五为 " + "、".join(parts) + "。"
            f"前五合计 {usd_cn(top5_sum)}，占股票板块 {share(top5_sum, stocks_oct)}。"
            "占比的分母是股票板块全月成交，含周末、ETF 和未上市名字。"
        )
        lines.append("")

    etf_oct = sum(v["2026-11"] for v in etf_vol.values())
    etf_sep = sum(v["2026-10"] for v in etf_vol.values())
    if etf_oct > 0:
        etf_top = sorted(etf_vol.items(), key=lambda kv: kv[1]["2026-11"], reverse=True)[:3]
        etf_bits = "、".join(f"{label(b)} {usd_cn(v['2026-11'])}" for b, v in etf_top if v["2026-11"] > 0)
        lines.append(
            f"ETF 和杠杆基金另计 {usd_cn(etf_oct)}，占股票板块 {share(etf_oct, stocks_oct)}，"
            f"{chg_phrase(etf_oct, etf_sep)}。成交靠前的是 {etf_bits}。"
        )
        lines.append("")

    pre_oct = sum(v["2026-11"] for v in pre_vol.values())
    pre_sep = sum(v["2026-10"] for v in pre_vol.values())
    pre_bits = [
        f"{label(key)} {usd_cn(v['2026-11'])}"
        for key, v in sorted(pre_vol.items(), key=lambda kv: kv[1]["2026-11"], reverse=True)
        if v["2026-11"] > 0
    ]
    if pre_oct > 0:
        lines.append(
            f"未上市名字 11 月合计 {usd_cn(pre_oct)}，占股票板块 {share(pre_oct, stocks_oct)}，"
            f"{chg_phrase(pre_oct, pre_sep)}。其中 " + "、".join(pre_bits) + "。"
        )
        lines.append("")

    session_bits = []
    session_rows = {row["name"]: row for row in stats.get("session") or []}
    all_session = session_rows.get("ALL")
    session_txt = ""
    if all_session and all_session["session"] + all_session["off"] > 0:
        for key in SECTOR_ZH:
            row = session_rows.get(key)
            if not row or row["session"] + row["off"] <= 0:
                continue
            session_bits.append(
                f"{SECTOR_ZH[key]} {share(row['session'], row['session'] + row['off'])}"
            )
        session_txt = (
            "美东 9:00–16:00 成交占 "
            f"{share(all_session['session'], all_session['session'] + all_session['off'])}。"
            + ("分板块：" + "、".join(session_bits) + "。" if session_bits else "")
        )

    we_oct = sum(r["volume"] for r in stats["weekend"] if r["month"] == "2026-11")
    we_sep = sum(r["volume"] for r in stats["weekend"] if r["month"] == "2026-10")
    we_sector = []
    for key in SECTOR_ZH:
        w = vol_of(stats["weekend"], month="2026-11", sector=key)
        d = vol_of(sectors, month="2026-11", sector=key)
        if d > 0:
            we_sector.append((key, w / d, w))
    we_sector.sort(key=lambda x: x[1], reverse=True)
    we_extra = ""
    if we_sector:
        key, ratio, w = we_sector[0]
        we_extra = (
            f"周末占比最高的是{SECTOR_ZH[key]}，该板块周末成交 {usd_cn(w)}，"
            f"占该板块全月的 {ratio * 100:.1f}%。"
        )
    weekend_txt = (
        f"周末成交 {usd_cn(we_oct)}，占全月 {share(we_oct, oct_total)}，"
        f"{chg_phrase(we_oct, we_sep)}。{we_extra}"
    )
    if session_txt:
        lines.append(session_txt + weekend_txt)
    else:
        lines.append(weekend_txt)
    lines.append("")

    top_f, bot_f = funding_highlights(stats)
    if top_f or bot_f:
        def fund_txt(rows: list[dict]) -> str:
            return "、".join(
                f"{label(r['base'])} 在 {r['exchange']} {r['cum'] * 100:.2f}%"
                for r in rows
            )

        lines.append(
            "11 月累计资金费率按各次结算相加，"
            + (f"较高的是 {fund_txt(top_f)}。" if top_f else "")
            + (f"较低的是 {fund_txt(bot_f)}。" if bot_f else "")
            + "只统计 11 月成交在 5000 万美元以上、且结算次数不少于 20 次的合约。"
        )
        fund_vol: dict[str, float] = defaultdict(float)
        for row in stats["bases"]:
            if row["month"] != "2026-11":
                continue
            keys = {_fold_base(row["base"])}
            pre = preipo_key(row["base"])
            if pre:
                keys.add(pre)
            for key in keys:
                fund_vol[key] += row["volume"]
        medians = []
        for name in FUNDING_MAJORS:
            rates = []
            for row in stats["funding"]:
                key = preipo_key(row["base"]) or _fold_base(row["base"])
                if key != name or row["n"] < 20 or fund_vol.get(name, 0) < 5e7:
                    continue
                rates.append(row["cum"])
            if rates:
                rates.sort()
                medians.append(f"{label(name)} {rates[len(rates) // 2] * 100:+.2f}%")
        if medians:
            lines.append("")
            lines.append("主流标的各合约累计费率的中位数：" + "、".join(medians) + "。")
            lines.append("")
        gap_bits = []
        for name in FUNDING_MAJORS:
            rows = []
            for row in stats["funding"]:
                key = preipo_key(row["base"]) or _fold_base(row["base"])
                if key != name or row["n"] < 20 or fund_vol.get(name, 0) < 5e7:
                    continue
                rows.append(row)
            if len(rows) < 2:
                continue
            hi = max(rows, key=lambda row: row["cum"])
            lo = min(rows, key=lambda row: row["cum"])
            if hi["exchange"] == lo["exchange"]:
                continue
            gap_bits.append(
                f"{label(name)}最高在 {hi['exchange']} {hi['cum'] * 100:+.2f}%，"
                f"最低在 {lo['exchange']} {lo['cum'] * 100:+.2f}%，"
                f"相差 {(hi['cum'] - lo['cum']) * 100:.2f} 个百分点"
            )
        if gap_bits:
            lines.append("其中，" + "；".join(gap_bits) + "。")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


def render_en(stats: dict) -> str:
    """English twin of `render`, same figures and the same listing cut."""
    sectors = stats["sectors"]
    sector_en = {"Stocks": "stocks", "Commodities": "commodities", "Indices": "indices"}
    oct_total = sum(vol_of(sectors, month="2026-11", sector=s) for s in SECTOR_ZH)
    sep_total = sum(vol_of(sectors, month="2026-10", sector=s) for s in SECTOR_ZH)
    oct_days = MONTH_DAYS["2026-11"]
    sep_days = MONTH_DAYS["2026-10"]
    lines: list[str] = []
    _title_zh, title_en = build_title(stats, oct_total, sep_total)
    lines.append(title_en)
    lines.append("Statistics compiled by the WuBlockchain Data Center: https://data.wublock123.com/dashboard/tradfi")
    lines.append("")

    bits = []
    for key in ("Stocks", "Commodities", "Indices"):
        cur = vol_of(sectors, month="2026-11", sector=key)
        prev = vol_of(sectors, month="2026-10", sector=key)
        bits.append(f"{sector_en[key]} {usd_en(cur)} ({chg_phrase_en(cur, prev)})")
    lines.append(
        "In November 2026, stock, commodity, and index perpetual futures on crypto exchanges totaled "
        f"{usd_en(oct_total)} in calendar-day, 24-hour volume "
        f"(calendar-day average {usd_en(oct_total / oct_days)}), "
        f"{chg_phrase_en(oct_total, sep_total).replace(' MoM', '')} from October's {usd_en(sep_total)} "
        f"(calendar-day average {usd_en(sep_total / sep_days)}). "
        "Of that, " + ", ".join(bits) + "."
    )
    lines.append("")
    lines.append("[Image]")
    lines.append("")

    buckets = {m: {"metals": 0.0, "energy": 0.0, "other": 0.0} for m in ("2026-10", "2026-11")}
    for row in stats["bases"]:
        if row["sector"] != "Commodities" or row["month"] not in buckets:
            continue
        kind = commodity_bucket(row["base"]) or "other"
        buckets[row["month"]][kind] += row["volume"]
    cmd_oct = vol_of(sectors, month="2026-11", sector="Commodities")
    b10, b9 = buckets["2026-11"], buckets["2026-10"]
    metal_parts = {m: {"gold": 0.0, "silver": 0.0} for m in ("2026-10", "2026-11")}
    for row in stats["bases"]:
        if row["sector"] != "Commodities" or row["month"] not in metal_parts:
            continue
        name = _fold_base(row["base"])
        if name == "XAU":
            metal_parts[row["month"]]["gold"] += row["volume"]
        elif name == "XAG":
            metal_parts[row["month"]]["silver"] += row["volume"]
    g10, s10 = metal_parts["2026-11"]["gold"], metal_parts["2026-11"]["silver"]
    metal_line = (
        f"Within commodities, metals were {usd_en(b10['metals'])}, or {share(b10['metals'], cmd_oct)} of commodities, "
        f"{chg_phrase_en(b10['metals'], b9['metals'])}; "
        f"energy was {usd_en(b10['energy'])}, or {share(b10['energy'], cmd_oct)}, "
        f"{chg_phrase_en(b10['energy'], b9['energy'])}."
    )
    if g10 or s10:
        metal_line += (
            f" Within metals, gold was {usd_en(g10)}, {chg_phrase_en(g10, metal_parts['2026-10']['gold'])}; "
            f"silver was {usd_en(s10)}, {chg_phrase_en(s10, metal_parts['2026-10']['silver'])}."
        )
    lines.append(metal_line)
    lines.append("")

    ex_oct = sorted(
        (r for r in stats["exchanges"] if r["month"] == "2026-11"),
        key=lambda r: r["volume"],
        reverse=True,
    )
    ex_sep = {r["exchange"]: r["volume"] for r in stats["exchanges"] if r["month"] == "2026-10"}
    top3 = ex_oct[:3]
    top3_vol = sum(r["volume"] for r in top3)
    top3_txt = ", ".join(
        f"{r['exchange']} at {usd_en(r['volume'])} ({share(r['volume'], oct_total)})"
        for r in top3
    )
    movers = []
    for r in ex_oct:
        old = ex_sep.get(r["exchange"]) or 0
        if old < 1e9:
            continue
        movers.append((r["exchange"], r["volume"], (r["volume"] - old) / old))
    movers.sort(key=lambda x: x[2])
    move_txt = ""
    if movers:
        worst, best = movers[0], movers[-1]
        share_pts = []
        for ex, vol, _pct in movers:
            old = ex_sep.get(ex) or 0
            if sep_total <= 0 or oct_total <= 0:
                continue
            share_pts.append((ex, vol / oct_total - old / sep_total))
        share_pts.sort(key=lambda item: item[1])
        share_txt = ""
        if share_pts:
            down, up = share_pts[0], share_pts[-1]
            share_txt = (
                f" The largest share gain was {up[0]} ({up[1] * 100:+.1f} percentage points); "
                f"the largest share loss was {down[0]} ({down[1] * 100:+.1f} percentage points)."
            )
        move_txt = (
            f" The largest MoM volume increase was {best[0]} ({best[2] * 100:+.1f}%); "
            f"the largest decline was {worst[0]} ({worst[2] * 100:+.1f}%)."
            f"{share_txt}"
        )
    lines.append(
        f"By exchange, the top three were {top3_txt}. "
        f"The top three together accounted for {share(top3_vol, oct_total)}.{move_txt}"
    )
    lines.append("[Image]")
    lines.append("")

    stock_vol, pre_vol, etf_vol = _stock_buckets(stats)
    ranked = sorted(stock_vol.items(), key=lambda kv: kv[1]["2026-11"], reverse=True)
    top5 = [(b, v) for b, v in ranked if v["2026-11"] > 0][:5]
    stocks_oct = vol_of(sectors, month="2026-11", sector="Stocks")
    top5_sum = sum(v["2026-11"] for _, v in top5)
    parts = [
        f"{label_en(base)} at {usd_en(v['2026-11'])} ({share(v['2026-11'], stocks_oct)} of the stocks sector, "
        f"{chg_phrase_en(v['2026-11'], v['2026-10'])})"
        for base, v in top5
    ]
    if parts:
        lines.append(
            "The top five listed-stock perpetuals were " + ", ".join(parts) + ". "
            f"The top five totaled {usd_en(top5_sum)}, or {share(top5_sum, stocks_oct)} of the stocks sector. "
            "The share denominator is full-month stocks-sector volume, including weekends, ETFs, and names not yet listed."
        )
        lines.append("")

    etf_nov = sum(v["2026-11"] for v in etf_vol.values())
    etf_sep = sum(v["2026-10"] for v in etf_vol.values())
    if etf_nov > 0:
        etf_top = sorted(etf_vol.items(), key=lambda kv: kv[1]["2026-11"], reverse=True)[:3]
        etf_bits = ", ".join(f"{label_en(b)} at {usd_en(v['2026-11'])}" for b, v in etf_top if v["2026-11"] > 0)
        lines.append(
            f"ETFs and leveraged funds separately totaled {usd_en(etf_nov)}, "
            f"or {share(etf_nov, stocks_oct)} of the stocks sector, {chg_phrase_en(etf_nov, etf_sep)}. "
            f"The largest by volume were {etf_bits}."
        )
        lines.append("")

    pre_nov = sum(v["2026-11"] for v in pre_vol.values())
    pre_sep = sum(v["2026-10"] for v in pre_vol.values())
    pre_bits = [
        f"{label_en(key)} {usd_en(v['2026-11'])}"
        for key, v in sorted(pre_vol.items(), key=lambda kv: kv[1]["2026-11"], reverse=True)
        if v["2026-11"] > 0
    ]
    if pre_nov > 0:
        lines.append(
            f"Names not yet listed in November totaled {usd_en(pre_nov)}, "
            f"or {share(pre_nov, stocks_oct)} of the stocks sector, {chg_phrase_en(pre_nov, pre_sep)}. "
            "Of that, " + ", ".join(pre_bits) + "."
        )
        lines.append("")

    session_bits = []
    session_rows = {row["name"]: row for row in stats.get("session") or []}
    all_session = session_rows.get("ALL")
    session_txt = ""
    if all_session and all_session["session"] + all_session["off"] > 0:
        for key in SECTOR_ZH:
            row = session_rows.get(key)
            if not row or row["session"] + row["off"] <= 0:
                continue
            session_bits.append(f"{sector_en[key]} {share(row['session'], row['session'] + row['off'])}")
        session_txt = (
            "Volume from 9:00–16:00 ET accounted for "
            f"{share(all_session['session'], all_session['session'] + all_session['off'])}. "
            + ("By sector: " + ", ".join(session_bits) + ". " if session_bits else "")
        )
    we_nov = sum(r["volume"] for r in stats["weekend"] if r["month"] == "2026-11")
    we_sep = sum(r["volume"] for r in stats["weekend"] if r["month"] == "2026-10")
    we_sector = []
    for key in SECTOR_ZH:
        w = vol_of(stats["weekend"], month="2026-11", sector=key)
        d = vol_of(sectors, month="2026-11", sector=key)
        if d > 0:
            we_sector.append((key, w / d, w))
    we_sector.sort(key=lambda x: x[1], reverse=True)
    we_extra = ""
    if we_sector:
        key, ratio, w = we_sector[0]
        we_extra = (
            f" The highest weekend share was in {sector_en[key]}, where weekend volume was {usd_en(w)}, "
            f"or {ratio * 100:.1f}% of that sector's monthly total."
        )
    weekend_txt = (
        f"Weekend volume was {usd_en(we_nov)}, or {share(we_nov, oct_total)} of the month, "
        f"{chg_phrase_en(we_nov, we_sep)}.{we_extra}"
    )
    lines.append((session_txt + weekend_txt).strip())
    lines.append("")

    top_f, bot_f = funding_highlights(stats)
    if top_f or bot_f:
        def fund_txt(rows: list[dict]) -> str:
            return ", ".join(
                f"{label_en(r['base'])} on {r['exchange']} at {r['cum'] * 100:.2f}%"
                for r in rows
            )

        lines.append(
            "November cumulative funding, summed across settlements, "
            + (f"was highest for {fund_txt(top_f)}. " if top_f else "")
            + (f"The lowest were {fund_txt(bot_f)}. " if bot_f else "")
            + "Contracts with November volume above $50 million and at least 20 settlements are included."
        )
        fund_vol: dict[str, float] = defaultdict(float)
        for row in stats["bases"]:
            if row["month"] != "2026-11":
                continue
            keys = {_fold_base(row["base"])}
            pre = preipo_key(row["base"])
            if pre:
                keys.add(pre)
            for key in keys:
                fund_vol[key] += row["volume"]
        medians = []
        for name in FUNDING_MAJORS:
            rates = []
            for row in stats["funding"]:
                key = preipo_key(row["base"]) or _fold_base(row["base"])
                if key != name or row["n"] < 20 or fund_vol.get(name, 0) < 5e7:
                    continue
                rates.append(row["cum"])
            if rates:
                rates.sort()
                medians.append(f"{label_en(name)} {rates[len(rates) // 2] * 100:+.2f}%")
        if medians:
            lines.append("")
            lines.append(
                "Median cumulative funding across contracts for major names: "
                + ", ".join(medians) + "."
            )
            lines.append("")
        gap_bits = []
        for name in FUNDING_MAJORS:
            rows = []
            for row in stats["funding"]:
                key = preipo_key(row["base"]) or _fold_base(row["base"])
                if key != name or row["n"] < 20 or fund_vol.get(name, 0) < 5e7:
                    continue
                rows.append(row)
            if len(rows) < 2:
                continue
            hi = max(rows, key=lambda row: row["cum"])
            lo = min(rows, key=lambda row: row["cum"])
            if hi["exchange"] == lo["exchange"]:
                continue
            gap_bits.append(
                f"{label_en(name)} was highest on {hi['exchange']} at {hi['cum'] * 100:+.2f}% "
                f"and lowest on {lo['exchange']} at {lo['cum'] * 100:+.2f}%, "
                f"a gap of {(hi['cum'] - lo['cum']) * 100:.2f} percentage points"
            )
        if gap_bits:
            lines.append("Of those, " + "; ".join(gap_bits) + ".")
            lines.append("")

    return "\n".join(lines).rstrip() + "\n"


DASH = "https://data.wublock123.com/dashboard/tradfi"
URL_STOCKS = f"{DASH}?label=Stocks"
URL_CMD = f"{DASH}?label=Commodities"
URL_IDX = f"{DASH}?label=Indices"
URL_BN = "https://www.binance.com/zh-CN/futures/{}"
URL_OKX = "https://www.okx.com/zh-hans/trade-swap/{}-usdt-swap"
URL_GATE_SPOT = "https://www.gate.com/zh/trade/{}"
URL_BSTOCK = "https://www.binance.com/zh-CN/trade/{}_USDT"
URL_VISION = "https://data.binance.vision/data/spot/monthly/klines/{}/1d/{}-1d-2026-11.zip"
URL_CRYPTO = "https://crypto.com/exchange/trade/perpetual/{}USD-PERP"
BN_TICKERS = {
    "SNDK": "SNDKUSDT", "SKHYNIX": "SKHYNIXUSDT", "MU": "MUUSDT", "MSTR": "MSTRUSDT",
    "INTC": "INTCUSDT", "SOXL": "SOXLUSDT", "KORU": "KORUUSDT", "SKHY": "SKHYUSDT",
    "SPCX": "SPCXUSDT", "UNITREE": "UNITREEUSDT", "CXMT": "CXMTUSDT", "OPENAI": "OPENAIUSDT",
    "ANTHROPIC": "ANTHROPICUSDT", "SAMSUNG": "SAMSUNGUSDT", "TSM": "TSMUSDT", "BABA": "BABAUSDT",
    "NVDA": "NVDAUSDT", "TSLA": "TSLAUSDT", "CL": "CLUSDT", "XAU": None, "XAG": None,
}
FUNDING_URLS = {
    "CSOPSKHYNIX2L": URL_CRYPTO.format("CSOPSKHYNIX2L"),
    "KIOXIA": URL_CRYPTO.format("KIOXIA"),
    "OKLO": URL_CRYPTO.format("OKLO"),
    "UNITREE": "https://www.htx.com/zh-cn/futures/linear_swap/exchange#contract_code=UNITREE-USDT&contract_type=swap&type=cross",
    "XCU": "https://pro.kraken.com/app/trade/pf_xcuusd",
    "UKOIL": "https://www.mexc.com/futures/UKOIL_USDT",
}


def _bn_url(name: str) -> str | None:
    ticker = BN_TICKERS.get(name)
    if ticker:
        return f"{label(name)} {URL_BN.format(ticker)}"
    if name == "XAU":
        return f"{label(name)} {URL_OKX.format('xau')}"
    if name == "XAG":
        return f"{label(name)} {URL_OKX.format('xag')}"
    return None


def _add_urls(lines: list[str], title: str, *urls: str) -> None:
    lines.append(f"截图：{title}")
    for url in urls:
        if url:
            lines.append(url)
    lines.append("")


def save_json(stats: dict) -> None:
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    JSON_PATH.write_text(json.dumps(stats, ensure_ascii=False, indent=2), encoding="utf-8")


def main() -> None:
    if platform.system() == "Windows":
        script = Path(__file__).resolve()
        drive = script.drive[0].lower()
        wsl_path = "/mnt/" + drive + str(script)[2:].replace("\\", "/")
        import subprocess
        raise SystemExit(subprocess.call(["wsl", "-e", "python3", wsl_path, *sys.argv[1:]]))

    parser = argparse.ArgumentParser()
    parser.add_argument("--from-json", action="store_true")
    parser.add_argument("--no-fetch", action="store_true")
    args = parser.parse_args()

    if args.from_json:
        stats = json.loads(JSON_PATH.read_text(encoding="utf-8"))
    else:
        old_public = None
        if args.no_fetch and JSON_PATH.exists():
            try:
                old_public = json.loads(JSON_PATH.read_text(encoding="utf-8")).get("public")
            except (OSError, json.JSONDecodeError):
                old_public = None
        try:
            stats = aggregate()
        except Exception:
            traceback.print_exc()
            raise
        if old_public:
            stats["public"] = old_public
        save_json(stats)
        print(f"已写入 {JSON_PATH}", flush=True)

    if not args.from_json:
        if not args.no_fetch:
            try:
                stats["public"] = fetch_public(stats)
            except Exception as exc:  # noqa: BLE001
                stats.setdefault("errors", []).append(f"公开数据: {exc}")
                traceback.print_exc()
            save_json(stats)

        try:
            extend_from_lake(stats)
            save_json(stats)
        except Exception as exc:  # noqa: BLE001
            stats.setdefault("errors", []).append(f"月报补充扫描: {exc}")
            traceback.print_exc()

    ensure_listing_split(stats)

    text = render(stats)
    english = render_en(stats)
    OUT_DIR.mkdir(parents=True, exist_ok=True)
    TXT_PATH.write_text(text, encoding="utf-8")
    EN_PATH.write_text(english, encoding="utf-8")
    print(text)
    print(english)
    print(f"已写入 {TXT_PATH}", flush=True)
    print(f"已写入 {EN_PATH}", flush=True)


if __name__ == "__main__":
    main()
