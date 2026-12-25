# -*- coding: utf-8 -*-
"""HYPE 估值模型（对标 BTC 关机价的思路：用现金流反推一个「值多少钱」的锚）。

与关机价的对应关系：
  BTC 关机价 = 每日电费 ÷ 每日挖出的 BTC → 矿工不亏本的币价下限
  HYPE 估值锚 = 回购年化盈利 ÷ 供应量 × 目标市盈率 → 协议持续回购下的价格区间

口径说明（都写进 JSON，页面照抄，不做二次解释）：
  盈利：近 90 天协议 revenue 年化（DefiLlama 实测，不是手续费推算）。
        灰度的口径是「回购金额年化」，两者在本协议几乎等价，因为收入基本全用于回购。
        回购序列本地只有 2026-10-04 起的 55 天，不足以算 90 天，所以主口径用 revenue，
        另附 Assistance Fund 实际回购年化做交叉核对。
  供应量：三档。流通（CoinGecko）、总供应（含未解锁）、最大供应 10 亿。
        灰度给 12–27 倍 PE 的区间，正是换了不同供应量口径。
  市盈率：10 / 15 / 26 / 40 倍。26 倍是灰度引用的上市交易所与数据公司均值。
  远期：把年化盈利乘以 2027 增速假设（0% / +20% / +45%），灰度的 15 亿美元对应约 +45%。

输出：
  output/json/hype_valuation.json
"""
from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ENV_FILES = [
    Path("/root/dashboard/.env.live"),
    HERE.parent.parent / "data-dashboard" / ".env.live",
    HERE.parent / ".env",
]
OUT_PATH = HERE / "output" / "json" / "hype_valuation.json"
UA = "dashboard-data/hype-valuation"
TIMEOUT = 60

HL_INFO_URL = "https://api.hyperliquid.xyz/info"
LLAMA_REVENUE = "https://api.llama.fi/summary/fees/hyperliquid?dataType=dailyRevenue"
GECKO_COIN = (
    "https://api.coingecko.com/api/v3/coins/hyperliquid"
    "?localization=false&tickers=false&market_data=true"
    "&community_data=false&developer_data=false&sparkline=false"
)
ASSISTANCE_FUND = "0xfefefefefefefefefefefefefefefefefefefefe"

WINDOW_DAYS = 90
# 市盈率档位。26 是灰度引用的上市交易所/数据公司均值。
PE_BANDS = (10.0, 15.0, 26.0, 40.0)
# 远期增速假设。+45% 对应灰度 2027 年约 15 亿美元盈利。
GROWTH_CASES = (0.0, 0.20, 0.45)
# 关机价类比：回购收益率跌到这个水平，说明回购已经托不住估值。
YIELD_FLOOR_PCT = 2.0
MAX_SUPPLY = 1_000_000_000.0


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def http_json(url: str, payload: dict[str, Any] | None = None, attempts: int = 3) -> Any:
    last: Exception | None = None
    data = None if payload is None else json.dumps(payload).encode("utf-8")
    headers = {"User-Agent": UA, "Accept": "application/json"}
    if data is not None:
        headers["Content-Type"] = "application/json"
    for attempt in range(1, attempts + 1):
        try:
            req = urllib.request.Request(
                url, data=data, headers=headers, method="POST" if data else "GET"
            )
            with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                return json.loads(resp.read().decode("utf-8"))
        except Exception as exc:  # noqa: BLE001
            last = exc
            if attempt < attempts:
                import time

                time.sleep(min(2**attempt, 10))
    raise RuntimeError(f"GET {url} failed: {last}")


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for path in ENV_FILES:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip().lstrip("\ufeff")
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("COINGECKO_KEY", "COINGECKO_DEMO_API_KEY", "COINGECKO_API_KEY"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def cg_key(env: dict[str, str]) -> str:
    return (
        env.get("COINGECKO_KEY")
        or env.get("COINGECKO_DEMO_API_KEY")
        or env.get("COINGECKO_API_KEY")
        or ""
    ).strip()


def cg_json(url: str) -> Any:
    """CoinGecko 带 demo key 重试；免密钥在机房出口很容易 429。"""
    key = cg_key(load_env())
    variants: list[dict[str, str]] = []
    if key:
        variants.append({"x-cg-demo-api-key": key})
    variants.append({})
    last: Exception | None = None
    for extra in variants:
        for attempt in range(4):
            headers = {"User-Agent": UA, "Accept": "application/json", **extra}
            try:
                req = urllib.request.Request(url, headers=headers)
                with urllib.request.urlopen(req, timeout=TIMEOUT) as resp:
                    return json.loads(resp.read().decode("utf-8"))
            except urllib.error.HTTPError as exc:
                last = exc
                if exc.code in (429, 503) and attempt < 3:
                    time.sleep(3.0 * (attempt + 1))
                    continue
                break
            except Exception as exc:  # noqa: BLE001
                last = exc
                break
    raise RuntimeError(f"CoinGecko 失败: {last}")


def revenue_by_day() -> dict[str, float]:
    """DefiLlama 实测日 revenue。"""
    doc = http_json(LLAMA_REVENUE)
    chart = doc.get("totalDataChart") if isinstance(doc, dict) else None
    out: dict[str, float] = {}
    for point in chart or []:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        ts, value = point[0], point[1]
        if not isinstance(ts, (int, float)) or not isinstance(value, (int, float)):
            continue
        day = datetime.fromtimestamp(int(ts), tz=timezone.utc).date().isoformat()
        out[day] = float(value)
    return out


def hype_closes(start: datetime) -> dict[str, float]:
    rows = http_json(
        HL_INFO_URL,
        {
            "type": "candleSnapshot",
            "req": {
                "coin": "HYPE",
                "interval": "1d",
                "startTime": int(start.timestamp() * 1000),
                "endTime": int(datetime.now(timezone.utc).timestamp() * 1000),
            },
        },
    )
    out: dict[str, float] = {}
    for row in rows if isinstance(rows, list) else []:
        if not isinstance(row, dict):
            continue
        ts = row.get("t")
        close = row.get("c")
        if not isinstance(ts, (int, float)):
            continue
        try:
            close_f = float(close)
        except (TypeError, ValueError):
            continue
        if close_f <= 0:
            continue
        day = datetime.fromtimestamp(int(ts) / 1000, tz=timezone.utc).date().isoformat()
        out[day] = close_f
    return out


def buyback_by_day() -> dict[str, float]:
    """Assistance Fund 余额增量折算成当日回购美元。序列只从本地快照开始。"""
    balance = http_json(HL_INFO_URL, {"type": "spotClearinghouseState", "user": ASSISTANCE_FUND})
    holdings = None
    if isinstance(balance, dict):
        for row in balance.get("balances") or []:
            if isinstance(row, dict) and str(row.get("coin") or "").upper() == "HYPE":
                try:
                    holdings = float(row.get("total"))
                except (TypeError, ValueError):
                    holdings = None
                break
    return {"holdings": holdings} if holdings is not None else {}


def supply_snapshot() -> dict[str, float | None]:
    doc = cg_json(GECKO_COIN)
    market = (doc.get("market_data") or {}) if isinstance(doc, dict) else {}
    price = (market.get("current_price") or {}).get("usd")

    def num(value: Any) -> float | None:
        return float(value) if isinstance(value, (int, float)) and value > 0 else None

    return {
        "price_usd": num(price),
        "circulating": num(market.get("circulating_supply")),
        "total": num(market.get("total_supply")),
        "max": num(market.get("max_supply")) or MAX_SUPPLY,
        "market_cap_usd": num((market.get("market_cap") or {}).get("usd")),
    }


def supply_from_prior() -> dict[str, float | None]:
    """CoinGecko 429 时的兜底：供应量一天几乎不动，沿用上一份 JSON。

    价格不从这里取，调用方会用 Hyperliquid 收盘价覆盖，避免用旧价算估值。
    """
    if not OUT_PATH.is_file():
        raise RuntimeError("CoinGecko 失败且没有上一份 JSON 可沿用")
    try:
        doc = json.loads(OUT_PATH.read_text(encoding="utf-8"))
    except (OSError, ValueError) as exc:
        raise RuntimeError(f"CoinGecko 失败且上一份 JSON 读不了: {exc}") from exc
    supply = doc.get("supply") or {}
    circ = supply.get("circulating")
    total = supply.get("total")
    max_supply = supply.get("max") or MAX_SUPPLY
    if not isinstance(circ, (int, float)) or float(circ) <= 0:
        raise RuntimeError("CoinGecko 失败且上一份 JSON 没有流通量")
    return {
        "price_usd": None,
        "circulating": float(circ),
        "total": float(total) if isinstance(total, (int, float)) and total > 0 else None,
        "max": float(max_supply),
        "market_cap_usd": None,
    }


def window_sum(series: dict[str, float], end_day: str, days: int) -> tuple[float, int]:
    end = datetime.strptime(end_day, "%Y-%m-%d").date()
    start = end - timedelta(days=days - 1)
    total = 0.0
    count = 0
    for day, value in series.items():
        if start.isoformat() <= day <= end_day:
            total += value
            count += 1
    return total, count


def build() -> dict[str, Any]:
    revenue = revenue_by_day()
    if not revenue:
        raise RuntimeError("DefiLlama revenue 为空")
    days = sorted(revenue)
    # 只算完整日：DefiLlama 最后一点可能是滚动 24h，和前一日的口径不同。
    latest = days[-1]
    today = datetime.now(timezone.utc).date().isoformat()
    if latest >= today:
        latest = days[-2] if len(days) > 1 else latest

    window_total, window_days = window_sum(revenue, latest, WINDOW_DAYS)
    if window_days < WINDOW_DAYS * 0.8:
        raise RuntimeError(f"revenue 窗口不足: {window_days}/{WINDOW_DAYS}")
    annual = window_total / window_days * 365.0

    start = datetime.now(timezone.utc) - timedelta(days=800)
    closes = hype_closes(start)
    supply_note = "CoinGecko 实时供应量"
    try:
        supply = supply_snapshot()
    except RuntimeError as exc:
        supply = supply_from_prior()
        supply_note = f"CoinGecko 取不到，沿用上一份供应量（{exc}）"
    price = supply.get("price_usd")
    if price is None and closes:
        price = closes[max(closes)]
    if supply.get("market_cap_usd") is None and price and supply.get("circulating"):
        supply["market_cap_usd"] = float(price) * float(supply["circulating"])

    circ = supply.get("circulating")
    total_supply = supply.get("total") or supply.get("max")
    max_supply = supply.get("max") or MAX_SUPPLY

    bands: list[dict[str, Any]] = []
    for label, supply_value in (
        ("circulating", circ),
        ("total", total_supply),
        ("max", max_supply),
    ):
        if not supply_value:
            continue
        for pe in PE_BANDS:
            fair = annual * pe / supply_value
            bands.append(
                {
                    "basis": label,
                    "supply": round(float(supply_value), 2),
                    "pe": pe,
                    "fair_price_usd": round(fair, 4),
                    "upside_pct": round((fair / price - 1) * 100, 2) if price else None,
                }
            )

    forward: list[dict[str, Any]] = []
    for growth in GROWTH_CASES:
        earnings = annual * (1 + growth)
        row: dict[str, Any] = {"growth": growth, "earnings_usd": round(earnings, 2)}
        for label, supply_value in (("circulating", circ), ("total", total_supply), ("max", max_supply)):
            if not supply_value:
                continue
            row[f"pe10_{label}"] = round(earnings * 10 / float(supply_value), 4)
            row[f"pe26_{label}"] = round(earnings * 26 / float(supply_value), 4)
        forward.append(row)

    # 回购收益率：用 90 天窗口内的实际回购美元（Assistance Fund 余额增量 × 当日价）。
    # 本地余额快照从 2026-10-04 才有，窗口不足 90 天时按实际天数年化并标注。
    burn_path = HERE.parent / "token-burns" / "output" / "json" / "hype.json"
    buyback_series: dict[str, float] = {}
    buyback_note = "本地没有回购美元序列"
    if burn_path.is_file():
        try:
            burn_doc = json.loads(burn_path.read_text(encoding="utf-8"))
            for row in burn_doc.get("data") or []:
                if not isinstance(row, dict):
                    continue
                day = str(row.get("day") or "")[:10]
                usd = row.get("burned_usd")
                if day and isinstance(usd, (int, float)) and usd > 0:
                    buyback_series[day] = float(usd)
            if buyback_series:
                buyback_note = (
                    f"Assistance Fund 余额增量 × 当日价，{min(buyback_series)} 起，"
                    f"共 {len(buyback_series)} 天，不足 {WINDOW_DAYS} 天时按实际天数年化"
                )
        except (OSError, ValueError):
            pass

    buyback_annual = None
    buyback_days = 0
    buyback_yield_pct = None
    if buyback_series:
        bdays = sorted(buyback_series)
        btotal, bcount = window_sum(buyback_series, bdays[-1], WINDOW_DAYS)
        if bcount:
            buyback_annual = btotal / bcount * 365.0
            buyback_days = bcount
            if supply.get("market_cap_usd"):
                buyback_yield_pct = buyback_annual / float(supply["market_cap_usd"]) * 100

    # 「关机价」类比：回购收益率跌到 2% 时的价格，即市场愿意接受的最低回购回报。
    yield_floor_price = None
    if buyback_annual and circ:
        yield_floor_price = buyback_annual / (YIELD_FLOOR_PCT / 100) / float(circ)

    # 历史估值通道：每天用「截至当天的 90 天 revenue 年化」算同一组 PE 线。
    # 供应量用当天的流通量不可得，统一用当前流通量，历史线只作趋势参考。
    rev_days = sorted(revenue)
    series: list[dict[str, Any]] = []
    for day in sorted(closes):
        row: dict[str, Any] = {
            "day": day,
            "price_usd": round(closes[day], 4),
            "revenue_usd": revenue.get(day),
        }
        # 只保留有足够窗口的日期，避免开头几天把年化算成噪声。
        past = [d for d in rev_days if d <= day]
        if len(past) >= WINDOW_DAYS:
            window = past[-WINDOW_DAYS:]
            total = sum(revenue[d] for d in window)
            ann = total / WINDOW_DAYS * 365.0
            row["revenue_annual_usd"] = round(ann, 2)
            if circ:
                row["pe_circulating"] = round(closes[day] * float(circ) / ann, 2) if ann > 0 else None
                row["fair_pe15_circulating"] = round(ann * 15 / float(circ), 4) if circ else None
                row["fair_pe26_circulating"] = round(ann * 26 / float(circ), 4) if circ else None
        series.append(row)

    return {
        "code": "0",
        "msg": "success",
        "name": "hype_valuation",
        "description": (
            "HYPE 估值模型：近 90 天 revenue 年化 × 目标市盈率 ÷ 供应量 = 合理价。"
            "三档供应量（流通/总供应/最大）对应灰度 12–27 倍 PE 的区间来源。"
            "回购收益率 = 回购年化 ÷ 流通市值；低于 2% 视为回购托不住估值。"
        ),
        "source": "DefiLlama dailyRevenue；Hyperliquid info API；CoinGecko",
        "source_url": "https://defillama.com/protocol/hyperliquid",
        "updated_at": now_iso(),
        "window_days": WINDOW_DAYS,
        "as_of": latest,
        "revenue_window_usd": round(window_total, 2),
        "revenue_window_days": window_days,
        "revenue_annual_usd": round(annual, 2),
        "price_usd": round(price, 4) if price else None,
        "supply": {
            "circulating": circ,
            "total": total_supply,
            "max": max_supply,
        },
        "market_cap_usd": supply.get("market_cap_usd"),
        "pe_current": {
            basis: round(float(supply["market_cap_usd"]) / annual, 2)
            if supply.get("market_cap_usd") and basis == "circulating"
            else (
                round(float(price) * float(value) / annual, 2)
                if price and value
                else None
            )
            for basis, value in (
                ("circulating", circ),
                ("total", total_supply),
                ("max", max_supply),
            )
        },
        "bands": bands,
        "forward": forward,
        "buyback": {
            "annual_usd": round(buyback_annual, 2) if buyback_annual else None,
            "window_days": buyback_days,
            "yield_pct": round(buyback_yield_pct, 2) if buyback_yield_pct else None,
            "yield_floor_pct": YIELD_FLOOR_PCT,
            "yield_floor_price_usd": round(yield_floor_price, 4) if yield_floor_price else None,
            "note": buyback_note,
        },
        "growth_cases": list(GROWTH_CASES),
        "supply_note": supply_note,
        "series": series,
    }


def main() -> int:
    payload = build()
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    tmp.replace(OUT_PATH)
    print(
        f"wrote {OUT_PATH} as_of={payload['as_of']} "
        f"annual={payload['revenue_annual_usd'] / 1e8:.2f}亿 "
        f"price={payload['price_usd']} "
        f"pe_circ={payload['pe_current']['circulating']} "
        f"yield={payload['buyback']['yield_pct']}% "
        f"series={len(payload['series'])}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
