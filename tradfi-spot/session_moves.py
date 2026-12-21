"""美股盘中观察池：正股涨跌写入 tradfi-session-moves.json。

涨跌只认 Yahoo 常规交易时段。合约成交只用于每周热度池和上市前合约提示，不代替股价。
日常稿从观察池里挑 6 到 10 只，不覆盖全部名单。
"""
from __future__ import annotations

import json
import time
from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import _paths as P
from yahoo import fetch_session_quotes

# 常驻观察。group 仍用 ai / crypto，正文里 ai 写成科技股。
CORE_BASKET: list[dict[str, str]] = [
    {"ticker": "NVDA", "name_zh": "英伟达", "group": "ai"},
    {"ticker": "TSM", "name_zh": "台积电", "group": "ai"},
    {"ticker": "AVGO", "name_zh": "博通", "group": "ai"},
    {"ticker": "MU", "name_zh": "美光科技", "group": "ai"},
    {"ticker": "AMD", "name_zh": "AMD", "group": "ai"},
    {"ticker": "AMSC", "name_zh": "美国超导", "group": "ai"},
    {"ticker": "AAOI", "name_zh": "应用光电", "group": "ai"},
    {"ticker": "SNDK", "name_zh": "闪迪", "group": "ai"},
    {"ticker": "SKHY", "name_zh": "SK 海力士", "group": "ai"},
    {"ticker": "INTC", "name_zh": "英特尔", "group": "ai"},
    {"ticker": "MRVL", "name_zh": "迈威尔科技", "group": "ai"},
    {"ticker": "GOOGL", "name_zh": "谷歌", "group": "ai"},
    {"ticker": "MSFT", "name_zh": "微软", "group": "ai"},
    {"ticker": "META", "name_zh": "Meta", "group": "ai"},
    {"ticker": "AMZN", "name_zh": "亚马逊", "group": "ai"},
    {"ticker": "TSLA", "name_zh": "特斯拉", "group": "ai"},
    {"ticker": "ORCL", "name_zh": "甲骨文", "group": "ai"},
    {"ticker": "PLTR", "name_zh": "Palantir", "group": "ai"},
    {"ticker": "CRWV", "name_zh": "CoreWeave", "group": "ai"},
    {"ticker": "NBIS", "name_zh": "Nebius", "group": "ai"},
    {"ticker": "SPCX", "name_zh": "SpaceX", "group": "ai"},
    {"ticker": "MSTR", "name_zh": "Strategy", "group": "crypto"},
    {"ticker": "COIN", "name_zh": "Coinbase", "group": "crypto"},
    {"ticker": "CRCL", "name_zh": "Circle", "group": "crypto"},
    {"ticker": "HOOD", "name_zh": "Robinhood", "group": "crypto"},
    {"ticker": "BMNR", "name_zh": "BitMine", "group": "crypto"},
    {"ticker": "IREN", "name_zh": "IREN", "group": "crypto"},
    {"ticker": "BTDR", "name_zh": "Bitdeer", "group": "crypto"},
]

# 兼容旧引用。
SESSION_BASKET = CORE_BASKET

DEPRIORITIZED = {"MRVL", "BTDR"}
PREIPO = {"ANTHROPIC", "OPENAI", "UNITREE", "CXMT"}
BASE_ALIASES = {"ANT": "ANTHROPIC", "SKHX": "SKHYNIX", "SMSN": "SAMSUNG"}
FUND_BASES = {"SOXL", "SOXS", "QQQ", "SPY", "IWM", "TQQQ", "SQQQ", "KORU", "EWY", "QQQX", "DRAM"}
HOT_EXCHANGES = ("Binance", "Hyperliquid", "OKX")
INDEX_SPECS = (
    {"yahoo": "^NDX", "ticker": "NDX", "name_zh": "纳斯达克100"},
    {"yahoo": "^GSPC", "ticker": "GSPC", "name_zh": "标普500"},
)

MIN_PICKS = 6
MAX_PICKS = 10
CRYPTO_CAP = 3
HOT_EXTRA = 12
HOT_DAYS = 7
DAY_MS = 86_400_000

MOVES_PATH = P.OUTPUT / "tradfi-session-moves.json"
HISTORY_DIR = P.OUTPUT / "tradfi-session-moves-history"
HOT_PATH = P.OUTPUT / "tradfi-session-hot.json"
_NY = ZoneInfo("America/New_York")
_SH = ZoneInfo("Asia/Shanghai")


def session_date(asof_ms: int) -> str:
    return datetime.fromtimestamp(asof_ms / 1000, tz=_NY).date().isoformat()


def _names() -> dict[str, dict[str, str]]:
    return {spec["ticker"]: spec for spec in CORE_BASKET}


def canonical_base(raw: str) -> str:
    base = (raw or "").strip().upper()
    for suffix in ("STOCK", "RWA"):
        if base.endswith(suffix) and len(base) > len(suffix):
            base = base[: -len(suffix)]
    return BASE_ALIASES.get(base, base)


def _week_id(now_ms: int) -> str:
    local = datetime.fromtimestamp(now_ms / 1000, tz=_SH)
    iso = local.isocalendar()
    return f"{iso.year}-W{iso.week:02d}"


def _avg_volume(rows: list[dict], now_ms: int) -> tuple[float, int] | None:
    closed: list[tuple[int, float]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        ts = row.get("time")
        vol = row.get("volume_usd")
        if not isinstance(ts, (int, float)) or not isinstance(vol, (int, float)):
            continue
        if int(ts) + DAY_MS > now_ms:
            continue
        closed.append((int(ts), float(vol)))
    if not closed:
        return None
    closed.sort()
    tail = closed[-HOT_DAYS:]
    return sum(vol for _, vol in tail) / len(tail), len(tail)


def load_hot_pool(now_ms: int | None = None) -> list[dict[str, Any]]:
    """近 7 日 Binance、Hyperliquid、OKX 股票合约成交均值。同一上海周复用缓存。"""
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    week = _week_id(now_ms)
    if HOT_PATH.is_file():
        try:
            cached = json.loads(HOT_PATH.read_text(encoding="utf-8"))
            ranked = cached.get("ranked") if isinstance(cached, dict) else None
            if cached.get("week_id") == week and isinstance(ranked, list):
                return [row for row in ranked if isinstance(row, dict)]
        except (OSError, json.JSONDecodeError):
            pass

    totals: dict[str, float] = {}
    days: dict[str, int] = {}
    venues: dict[str, set[str]] = {}
    price_dir = P.TRADFI_PRICE_DIR
    deadline = time.time() + 20
    finished = True
    if price_dir.is_dir():
        for exchange in HOT_EXCHANGES:
            if time.time() > deadline:
                finished = False
                break
            for path in price_dir.glob(f"{exchange}_*_1d.json"):
                if time.time() > deadline:
                    finished = False
                    break
                try:
                    doc = json.loads(path.read_text(encoding="utf-8"))
                except (OSError, json.JSONDecodeError):
                    continue
                if not isinstance(doc, dict):
                    continue
                sector = str(doc.get("sector") or "")
                if sector in ("Commodities", "Indices", "Forex"):
                    continue
                base = canonical_base(str(doc.get("base_asset") or ""))
                if not base or base in FUND_BASES or len(base) > 12:
                    continue
                parsed = _avg_volume(doc.get("data") or [], now_ms)
                if not parsed:
                    continue
                avg, n = parsed
                if avg <= 0:
                    continue
                totals[base] = totals.get(base, 0.0) + avg
                days[base] = max(days.get(base, 0), n)
                venues.setdefault(base, set()).add(exchange)
            if not finished:
                break

    ranked_rows = sorted(totals.items(), key=lambda item: item[1], reverse=True)
    ranked: list[dict[str, Any]] = []
    for index, (base, avg) in enumerate(ranked_rows, start=1):
        ranked.append({
            "ticker": base,
            "rank": index,
            "avg_volume_usd_7d": round(avg, 2),
            "days": days.get(base, 0),
            "venues": [name for name in HOT_EXCHANGES if name in venues.get(base, set())],
            "pre_ipo": base in PREIPO,
        })
    if finished:
        P.atomic_write_json(HOT_PATH, {"week_id": week, "generated_at_ms": now_ms, "ranked": ranked})
    return ranked


def hot_rank_map(ranked: list[dict[str, Any]]) -> dict[str, int]:
    out: dict[str, int] = {}
    for row in ranked:
        ticker = str(row.get("ticker") or "")
        rank = row.get("rank")
        if ticker and isinstance(rank, int):
            out[ticker] = rank
    return out


def observation_basket(ranked: list[dict[str, Any]]) -> list[dict[str, str]]:
    known = _names()
    basket = [dict(spec) for spec in CORE_BASKET]
    seen = {spec["ticker"] for spec in basket}
    added = 0
    for row in ranked:
        if added >= HOT_EXTRA:
            break
        ticker = str(row.get("ticker") or "")
        if not ticker or ticker in seen or ticker in PREIPO or row.get("pre_ipo"):
            continue
        if not ticker.isalpha() or not (1 <= len(ticker) <= 5):
            continue
        spec = known.get(ticker) or {"ticker": ticker, "name_zh": ticker, "group": "ai"}
        basket.append(dict(spec))
        seen.add(ticker)
        added += 1
    return basket


def _score(change_pct: float, ticker: str, rank: int | None) -> float:
    weight = 0.45 if ticker in DEPRIORITIZED else 1.0
    heat = 0.0
    if rank == 1:
        heat = 5.0
    elif rank is not None and rank <= 3:
        heat = 3.5
    elif rank is not None and rank <= 8:
        heat = 2.0
    elif rank is not None and rank <= 15:
        heat = 1.0
    return abs(change_pct) * weight + heat


def _deprioritized_ok(change_pct: float, rank: int | None) -> bool:
    if abs(change_pct) >= 4:
        return True
    return rank is not None and rank <= 5 and abs(change_pct) >= 2


def select_picks(rows: list[dict[str, Any]], ranks: dict[str, int]) -> list[dict[str, Any]]:
    """按涨跌和合约热度取 6 到 10 只。涨跌达到 4% 的先入选，不够 6 只再补。"""
    picked: list[dict[str, Any]] = []
    seen: set[str] = set()

    def take(row: dict[str, Any]) -> None:
        ticker = str(row["ticker"])
        if ticker in seen or len(picked) >= MAX_PICKS:
            return
        picked.append(row)
        seen.add(ticker)

    big = sorted(rows, key=lambda row: abs(float(row["change_pct"])), reverse=True)
    for row in big:
        if abs(float(row["change_pct"])) < 4:
            break
        take(row)

    ordered = sorted(
        rows,
        key=lambda row: _score(float(row["change_pct"]), str(row["ticker"]), ranks.get(str(row["ticker"]))),
        reverse=True,
    )
    for row in ordered:
        if len(picked) >= MAX_PICKS:
            break
        ticker = str(row["ticker"])
        rank = ranks.get(ticker)
        score = _score(float(row["change_pct"]), ticker, rank)
        if len(picked) >= MIN_PICKS and score < 3:
            continue
        if ticker in seen:
            continue
        if ticker in DEPRIORITIZED and not _deprioritized_ok(float(row["change_pct"]), rank):
            continue
        crypto_n = sum(1 for item in picked if item.get("group") == "crypto")
        if row.get("group") == "crypto" and crypto_n >= CRYPTO_CAP and abs(float(row["change_pct"])) < 4:
            continue
        take(row)
    if len(picked) < MIN_PICKS:
        rest = sorted(rows, key=lambda row: abs(float(row["change_pct"])), reverse=True)
        for row in rest:
            if len(picked) >= MIN_PICKS:
                break
            ticker = str(row["ticker"])
            if ticker in seen:
                continue
            picked.append(row)
            seen.add(ticker)
    tech = [row for row in picked if row.get("group") != "crypto"]
    crypto = [row for row in picked if row.get("group") == "crypto"]
    tech.sort(key=lambda row: abs(float(row["change_pct"])), reverse=True)
    crypto.sort(key=lambda row: abs(float(row["change_pct"])), reverse=True)
    return tech + crypto


def anthropic_heat(ranked: list[dict[str, Any]]) -> dict[str, Any] | None:
    for row in ranked:
        if row.get("ticker") != "ANTHROPIC":
            continue
        rank = row.get("rank")
        if not isinstance(rank, int) or rank > 10:
            return None
        venues = [name for name in row.get("venues") or [] if isinstance(name, str)]
        return {"ticker": "ANTHROPIC", "name_zh": "Anthropic", "rank": rank, "venues": venues}
    return None


def _quote_row(spec: dict[str, str], quote: dict, *, group: str) -> dict[str, Any] | None:
    change = quote.get("change_pct")
    asof = quote.get("asof_ms")
    last = quote.get("last")
    if not isinstance(change, (int, float)) or not isinstance(asof, int) or not isinstance(last, (int, float)):
        return None
    if change != change:
        return None
    return {
        "ticker": spec["ticker"],
        "name_zh": spec["name_zh"],
        "group": group,
        "change_pct": change,
        "last": last,
        "asof_ms": asof,
    }


def build_session_moves(
    quotes: dict[str, dict],
    *,
    basket: list[dict[str, str]] | None = None,
    ranked: list[dict[str, Any]] | None = None,
    now_ms: int | None = None,
) -> dict[str, Any]:
    now_ms = int(time.time() * 1000) if now_ms is None else now_ms
    basket = basket if basket is not None else CORE_BASKET
    ranked = ranked if ranked is not None else []
    ranks = hot_rank_map(ranked)

    watch: list[dict[str, Any]] = []
    for spec in basket:
        quote = quotes.get(spec["ticker"])
        if not quote or not quote.get("regular"):
            continue
        row = _quote_row(spec, quote, group=spec["group"])
        if row:
            watch.append(row)

    indices: list[dict[str, Any]] = []
    for spec in INDEX_SPECS:
        quote = quotes.get(spec["yahoo"])
        if not quote or not quote.get("regular"):
            continue
        row = _quote_row(spec, quote, group="index")
        if row:
            indices.append(row)

    dates = [session_date(int(row["asof_ms"])) for row in watch + indices]
    same_day = bool(dates) and len(set(dates)) == 1
    session = dates[0] if same_day else None
    if session:
        watch = [row for row in watch if session_date(int(row["asof_ms"])) == session]
        indices = [row for row in indices if session_date(int(row["asof_ms"])) == session]
    else:
        watch = []
        indices = []

    picks = select_picks(watch, ranks) if watch else []
    heat = anthropic_heat(ranked)
    complete = bool(session) and len(indices) >= 1 and len(picks) >= 1
    return {
        "asof_ms": now_ms,
        "session_date": session if complete else None,
        "complete": complete,
        "indices": indices if complete else [],
        "rows": picks if complete else [],
        "watch": watch if complete else [],
        "contract_heat": heat if complete else None,
    }


def write_session_moves(http) -> bool:
    ranked: list[dict[str, Any]] = []
    try:
        ranked = load_hot_pool()
    except Exception as exc:
        print(f"hot-pool failed: {exc}", flush=True)
    basket = observation_basket(ranked)
    symbols = [spec["ticker"] for spec in basket] + [spec["yahoo"] for spec in INDEX_SPECS]
    quotes = fetch_session_quotes(http, symbols)
    payload = build_session_moves(quotes, basket=basket, ranked=ranked)
    P.atomic_write_json(MOVES_PATH, payload)
    session = payload.get("session_date")
    if payload.get("complete") and isinstance(session, str) and len(session) == 10:
        HISTORY_DIR.mkdir(parents=True, exist_ok=True)
        hist_path = HISTORY_DIR / f"{session}.json"
        P.atomic_write_json(hist_path, payload)
        print(f"archived {hist_path}", flush=True)
    print(
        f"wrote {MOVES_PATH} complete={payload['complete']} session={payload['session_date']} "
        f"picks={len(payload['rows'])} watch={len(payload['watch'])} quotes={len(quotes)}/{len(symbols)}",
        flush=True,
    )
    return bool(payload["complete"])
