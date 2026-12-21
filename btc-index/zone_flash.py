#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""估值区间新闻：指标进入低估/抄底或高估/泡沫时各发一则。

区间与看板一致（btc-indicators 色带、估值总览分档、周期图图例）。
同一轮（同一侧、同一档、同一进入日）只发一次；离开后再进入会再发。
超过新鲜度的序列不发，避免把旧读数写成当天新闻。

用法：
  python btc-index/zone_flash.py
  python btc-index/zone_flash.py --push
  python btc-index/zone_flash.py --seen ahr999,fear-greed
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import sys
import time
import urllib.request
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Callable

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
PUBLIC = Path("/root/dashboard/public/json")
STATE_PATH = HERE / "output" / "zone_flash_lark.json"
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT.parent / "data-dashboard" / ".env.live",
    ROOT / ".env",
]
BASE = "https://data.wublock123.com"
BTC = f"{BASE}/dashboard/btc-indicators"
FRESH_DAYS = 4
MVRV_FRESH_DAYS = 14
RAINBOW_NAMES = ["下沿", "抄底", "积累", "仍然便宜", "持有", "是否泡沫", "FOMO", "卖出", "极度泡沫", "最高泡沫"]


def _ensure_lark_copy() -> None:
    folder = Path(__file__).resolve().parent
    while folder != folder.parent and not (folder / "lark_copy.py").is_file():
        folder = folder.parent
    if str(folder) not in sys.path:
        sys.path.insert(0, str(folder))


_ensure_lark_copy()
from lark_copy import as_news  # noqa: E402


def env() -> dict[str, str]:
    out: dict[str, str] = {}
    for path in ENV_CANDIDATES:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip().lstrip("\ufeff")
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            out[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("LARK_ALERT_WEBHOOK", "LARK_ALERT_SECRET", "COINGLASS_API_KEY"):
        if os.environ.get(key):
            out[key] = os.environ[key]
    return out


def send(webhook: str, secret: str | None, text: str) -> None:
    payload: dict[str, Any] = {"msg_type": "text", "content": {"text": as_news(text)}}
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = base64.b64encode(
            hmac.new(f"{ts}\n{secret}".encode(), b"", hashlib.sha256).digest()
        ).decode()
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = json.loads(resp.read().decode() or "{}")
    if str(body.get("code", "0")) != "0":
        raise RuntimeError(body)


def zh_day(day: date) -> str:
    return f"{day.year} 年 {day.month} 月 {day.day} 日"


def usd(value: float) -> str:
    if abs(value) >= 10000:
        return f"{value / 10000:.2f} 万美元"
    return f"{value:.2f} 美元"


def num(value: float, digits: int = 4) -> str:
    return f"{value:.{digits}f}"


def age_of(day: date) -> int:
    return (datetime.now(timezone.utc).date() - day).days


def to_day(raw: Any) -> date | None:
    if isinstance(raw, (int, float)):
        n = float(raw)
        if n < 1e11:
            n *= 1000
        return datetime.fromtimestamp(n / 1000, timezone.utc).date()
    if isinstance(raw, str) and len(raw) >= 10 and raw[4] == "-":
        try:
            return date.fromisoformat(raw[:10])
        except ValueError:
            return None
    return None


def as_float(raw: Any) -> float | None:
    if isinstance(raw, (int, float)) and not isinstance(raw, bool):
        return float(raw)
    if isinstance(raw, dict):
        for key in ("value", "ahr999_value", "puell_multiple", "score", "v", "price"):
            found = as_float(raw.get(key))
            if found is not None:
                return found
        for value in raw.values():
            found = as_float(value)
            if found is not None:
                return found
    return None


def load_json(path: Path) -> Any | None:
    if not path.is_file():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None


def series_from_doc(doc: Any) -> list[tuple[date, float]]:
    data = doc.get("data") if isinstance(doc, dict) else None
    out: list[tuple[date, float]] = []
    if isinstance(data, dict) and isinstance(data.get("time_list"), list):
        values = data.get("data_list") or []
        for index, stamp in enumerate(data["time_list"]):
            day = to_day(stamp)
            raw = values[index] if index < len(values) else None
            value = as_float(raw)
            if day is not None and value is not None:
                out.append((day, value))
    elif isinstance(data, list):
        for row in data:
            if not isinstance(row, dict):
                continue
            day = to_day(row.get("date") or row.get("time") or row.get("t") or row.get("timestamp"))
            value = None
            for key in ("value", "v", "btc", "close", "price", "feeInRewardPct"):
                if key in row:
                    value = as_float(row.get(key))
                    if value is not None:
                        break
            if day is not None and value is not None:
                out.append((day, value))
    out.sort(key=lambda item: item[0])
    return out


def load_fee_share() -> list[tuple[date, float]]:
    candidates = [
        PUBLIC / "mining-shutdown-price" / "mining_shutdown_price.json",
        HERE.parent / "mining-shutdown-price" / "output" / "json" / "mining_shutdown_price.json",
        ROOT.parent / "data-dashboard" / "public" / "json" / "mining-shutdown-price" / "mining_shutdown_price.json",
    ]
    for path in candidates:
        doc = load_json(path)
        if not isinstance(doc, dict) or not isinstance(doc.get("data"), list):
            continue
        out: list[tuple[date, float]] = []
        for row in doc["data"]:
            if not isinstance(row, dict):
                continue
            day = to_day(row.get("date"))
            fee = row.get("feeInRewardPct")
            if day is not None and isinstance(fee, (int, float)):
                out.append((day, float(fee)))
        if out:
            return out
    return []


def load_series(*relative: str) -> list[tuple[date, float]]:
    for rel in relative:
        for root in (PUBLIC, HERE / "output" / "json", ROOT.parent / "data-dashboard" / "public" / "json"):
            doc = load_json(root / rel)
            if doc is None:
                continue
            series = series_from_doc(doc)
            if series:
                return series
    return []


def cg_get(path: str, api_key: str) -> Any:
    req = urllib.request.Request(
        "https://open-api-v4.coinglass.com" + path,
        headers={"CG-API-KEY": api_key, "accept": "application/json", "User-Agent": "dashboard-zone-flash"},
    )
    with urllib.request.urlopen(req, timeout=40) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    if str(payload.get("code", "0")) not in ("0", "None"):
        raise RuntimeError(payload.get("msg") or payload.get("code"))
    return payload.get("data")


@dataclass
class Episode:
    id: str
    name: str
    side: str | None
    label: str | None
    since: str | None
    day: str | None
    fresh: bool
    text: str
    stale_note: str = ""


def episode_from_labels(
    id_: str,
    name: str,
    points: list[tuple[date, str | None, str | None, str]],
    *,
    max_age: int,
    url: str,
) -> Episode | None:
    """points: day, side, label, sentence. Last point is the latest."""
    if not points:
        return None
    day, side, label, sentence = points[-1]
    fresh = age_of(day) <= max_age
    since = day
    if side is not None:
        for prev_day, prev_side, prev_label, _prev_sentence in reversed(points):
            if prev_side != side or prev_label != label:
                break
            since = prev_day
    since_bit = ""
    if side is not None and since != day:
        since_bit = f"自 {zh_day(since)} 进入该区间。"
    text = f"据吴说数据中心统计，{sentence}{since_bit}\n{url}" if sentence else ""
    note = "" if fresh else f"停在 {day.isoformat()}，超过 {max_age} 天"
    return Episode(id_, name, side, label, since.isoformat(), day.isoformat(), fresh and side is not None, text, note)


def level_sentence(name: str, day: date, reading: str, label: str) -> str:
    zone = label if label.endswith("恐惧") or label.endswith("贪婪") else f"{label}区"
    return f"{zh_day(day)}比特币 {name} 报 {reading}，处于{zone}。"


def build_local(api_key: str) -> list[Episode]:
    out: list[Episode] = []

    def add(item: Episode | None) -> None:
        if item is not None:
            out.append(item)

    ahr = load_series("btc-index/coinglass/ahr999.json")

    def ahr_label(value: float) -> tuple[str | None, str | None]:
        if value < 0.3:
            return "low", "抄底"
        if value < 0.45:
            return "low", "低估"
        if value > 1.2:
            return "high", "高估"
        return None, None

    add(episode_from_labels(
        "ahr999",
        "AHR999",
        [(day, *ahr_label(value), level_sentence("AHR999", day, num(value), ahr_label(value)[1] or "")) for day, value in ahr],
        max_age=FRESH_DAYS,
        url=f"{BTC}/ahr999",
    ))

    fg = load_series("btc-index/coinglass/fear-greed-history.json")

    def fg_label(value: float) -> tuple[str | None, str | None]:
        if value <= 24:
            return "low", "极度恐惧"
        if value <= 35:
            return "low", "低估"
        if value >= 75:
            return "high", "极度贪婪"
        if value >= 65:
            return "high", "高估"
        return None, None

    add(episode_from_labels(
        "fear-greed",
        "恐惧与贪婪指数",
        [(day, *fg_label(value), level_sentence("恐惧与贪婪指数", day, str(int(round(value))), fg_label(value)[1] or "")) for day, value in fg],
        max_age=FRESH_DAYS,
        url=f"{BTC}/fear-greed-history",
    ))

    def sopr_points(series: list[tuple[date, float]], name: str, low_line: float, bottom: float) -> list[tuple[date, str | None, str | None, str]]:
        rows = []
        for day, value in series:
            if value < bottom:
                side, label = "low", "抄底"
            elif value < low_line:
                side, label = "low", "低估"
            elif value >= 1.05:
                side, label = "high", "高估"
            else:
                side, label = None, None
            rows.append((day, side, label, level_sentence(name, day, num(value), label or "")))
        return rows

    add(episode_from_labels(
        "sth-sopr",
        "短期持有者 SOPR",
        sopr_points(load_series("btc-index/coinglass/bitcoin-sth-sopr.json"), "短期持有者 SOPR", 0.98, 0.95),
        max_age=FRESH_DAYS,
        url=f"{BTC}/bitcoin-sth-sopr",
    ))
    add(episode_from_labels(
        "lth-sopr",
        "长期持有者 SOPR",
        sopr_points(load_series("btc-index/coinglass/bitcoin-lth-sopr.json"), "长期持有者 SOPR", 1.0, 1.0),
        max_age=FRESH_DAYS,
        url=f"{BTC}/bitcoin-lth-sopr",
    ))

    nupl = load_series("btc-index/coinglass/bitcoin-net-unrealized-profit-loss.json")

    def nupl_label(value: float) -> tuple[str | None, str | None]:
        if value < -0.25:
            return "low", "抄底"
        if value < 0.25:
            return "low", "低估"
        if value >= 0.75:
            return "high", "泡沫"
        if value >= 0.5:
            return "high", "高估"
        return None, None

    add(episode_from_labels(
        "nupl",
        "NUPL",
        [(day, *nupl_label(value), level_sentence("NUPL", day, num(value), nupl_label(value)[1] or "")) for day, value in nupl],
        max_age=FRESH_DAYS,
        url=f"{BTC}/bitcoin-net-unrealized-profit-loss",
    ))

    puell = load_series("btc-index/coinglass/puell-multiple.json")

    def puell_label(value: float) -> tuple[str | None, str | None]:
        if value < 0.5:
            return "low", "抄底"
        if value < 0.8:
            return "low", "低估"
        if value >= 4:
            return "high", "泡沫"
        if value >= 2:
            return "high", "高估"
        return None, None

    add(episode_from_labels(
        "puell",
        "普尔倍数",
        [(day, *puell_label(value), level_sentence("普尔倍数", day, num(value, 2), puell_label(value)[1] or "")) for day, value in puell],
        max_age=FRESH_DAYS,
        url=f"{BTC}/puell-multiple",
    ))

    mvrv = load_series("btc-index/coinglass/mvrv-z-score.json")

    def mvrv_label(value: float) -> tuple[str | None, str | None]:
        if value < 0:
            return "low", "抄底"
        if value < 0.5:
            return "low", "低估"
        if value >= 7:
            return "high", "泡沫"
        if value >= 2:
            return "high", "高估"
        return None, None

    add(episode_from_labels(
        "mvrv-z",
        "MVRV Z",
        [(day, *mvrv_label(value), level_sentence("MVRV Z", day, num(value), mvrv_label(value)[1] or "")) for day, value in mvrv],
        max_age=MVRV_FRESH_DAYS,
        url=f"{BTC}/mvrv-z-score",
    ))

    rhodl = load_series("btc-index/coinglass/bitcoin-rhodl-ratio.json")

    def rhodl_label(value: float) -> tuple[str | None, str | None]:
        if value <= 300:
            return "low", "抄底"
        if value >= 10000:
            return "high", "高估"
        return None, None

    add(episode_from_labels(
        "rhodl",
        "RHODL",
        [(day, *rhodl_label(value), level_sentence("RHODL", day, num(value, 1), rhodl_label(value)[1] or "")) for day, value in rhodl],
        max_age=FRESH_DAYS,
        url=f"{BTC}/bitcoin-rhodl-ratio",
    ))

    fees = load_fee_share()
    if fees:
        values = [value for _day, value in fees]
        fee_points = []
        for day, value in fees:
            pctl = 100.0 * sum(1 for item in values if item <= value) / len(values)
            if pctl <= 20:
                side, label = "low", "低估"
            elif pctl >= 80:
                side, label = "high", "高估"
            else:
                side, label = None, None
            sentence = (
                f"{zh_day(day)}比特币手续费占区块奖励 {value:.2f}%，"
                f"位于 2016 年 7 月以来的 {pctl:.1f}% 分位，处于{label}区。"
            )
            fee_points.append((day, side, label, sentence))
        add(episode_from_labels("fee-share", "手续费占区块奖励", fee_points, max_age=FRESH_DAYS, url=f"{BASE}/dashboard/mining_shutdown"))

    spot = load_series("btc-index/coinglass/btc_spot_daily.json")
    spot_by = {day: value for day, value in spot}
    ma200 = load_series("btc-index/coinglass/200-week-moving-average-heatmap.json")
    sth = load_series("btc-index/coinglass/bitcoin-sth-realized-price.json")
    add(price_vs_line("ma200", "200 周均线", spot_by, ma200, f"{BTC}/200-week-moving-average-heatmap", high_multiple=None))
    add(price_vs_line("sth-cost", "短期持有者成本", spot_by, sth, f"{BTC}/bitcoin-sth-realized-price", high_multiple=None))

    # 实现价格三条：现价跌破、重新站上都要报，同一条线只记一次进出。
    # 首跑只建基线，不把已经发生的跌破补成当天新闻。
    realized = load_series("btc-index/coinglass/realized-price.json")
    add(price_vs_line("realized-price", "实现价格", spot_by, realized, f"{BTC}/realized-price", high_multiple=None))
    median_realized = load_series("btc-index/coinglass/median-realized-price.json")
    add(price_vs_line("median-realized-price", "中位实现价格", spot_by, median_realized, f"{BTC}/median-realized-price", high_multiple=None))
    lth_realized = load_series("btc-index/coinglass/bitcoin-lth-realized-price.json")
    add(price_vs_line("lth-realized-price", "长期持有者实现价格", spot_by, lth_realized, f"{BTC}/bitcoin-lth-realized-price", high_multiple=None))

    if api_key:
        try:
            out.extend(build_cycle(api_key))
        except Exception as exc:  # noqa: BLE001
            print(f"[zone] cycle skip {exc}")
    return out


def nearest_spot(spot_by: dict[date, float], day: date) -> tuple[date, float] | None:
    for delta in range(0, 4):
        for sign in (0, -1, 1) if delta == 0 else (-delta, delta):
            key = day + timedelta(days=sign)
            if key in spot_by:
                return key, spot_by[key]
    return None


def price_vs_line(
    id_: str,
    name: str,
    spot_by: dict[date, float],
    line: list[tuple[date, float]],
    url: str,
    high_multiple: float | None,
) -> Episode | None:
    points: list[tuple[date, str | None, str | None, str]] = []
    for day, level in line:
        found = nearest_spot(spot_by, day)
        if found is None or level <= 0:
            continue
        _spot_day, price = found
        if price < level:
            side, label = "low", "低估"
        elif high_multiple is not None and price >= level * high_multiple:
            side, label = "high", "高估"
        else:
            side, label = None, None
        sentence = f"{zh_day(found[0])}比特币现价 {usd(price)}，{zh_day(day)}的 {name} {usd(level)}，现价处于{label}区。"
        points.append((day, side, label, sentence))
    return episode_from_labels(id_, name, points, max_age=FRESH_DAYS, url=url)


def build_cycle(api_key: str) -> list[Episode]:
    out: list[Episode] = []
    two_year = cg_get("/api/index/2-year-ma-multiplier", api_key)
    points = []
    if isinstance(two_year, list):
        for row in two_year:
            if not isinstance(row, dict):
                continue
            day = to_day(row.get("timestamp") or row.get("time"))
            price = as_float(row.get("price"))
            ma = as_float(row.get("moving_average_730"))
            if day is None or price is None or ma is None or ma <= 0:
                continue
            if price < ma:
                side, label = "low", "低估"
            elif price >= ma * 5:
                side, label = "high", "高估"
            else:
                side, label = None, None
            sentence = (
                f"{zh_day(day)}比特币现价 {usd(price)}，730 日均线 {usd(ma)}，"
                f"5 倍线 {usd(ma * 5)}，现价处于{label}区。"
            )
            points.append((day, side, label, sentence))
    item = episode_from_labels("ma730", "2 年均线", points, max_age=FRESH_DAYS, url=BTC)
    if item:
        out.append(item)

    golden = cg_get("/api/index/golden-ratio-multiplier", api_key)
    points = []
    if isinstance(golden, list):
        for row in golden:
            if not isinstance(row, dict):
                continue
            day = to_day(row.get("timestamp") or row.get("time"))
            price = as_float(row.get("price"))
            ma = as_float(row.get("ma_350"))
            high = as_float(row.get("low_bull_high_2"))
            if day is None or price is None or ma is None:
                continue
            if price < ma:
                side, label = "low", "低估"
            elif high is not None and price >= high:
                side, label = "high", "高估"
            else:
                side, label = None, None
            sentence = f"{zh_day(day)}比特币现价 {usd(price)}，黄金比例 350 日均线 {usd(ma)}，现价处于{label}区。"
            points.append((day, side, label, sentence))
    item = episode_from_labels("golden", "黄金比例", points, max_age=FRESH_DAYS, url=BTC)
    if item:
        out.append(item)

    rainbow = cg_get("/api/index/bitcoin/rainbow-chart", api_key)
    points = []
    if isinstance(rainbow, list):
        for row in rainbow:
            if not isinstance(row, list) or len(row) < 4:
                continue
            price = as_float(row[0])
            day = to_day(row[-1])
            bands = [as_float(value) for value in row[1:-1]]
            if day is None or price is None or len(bands) < 8:
                continue
            floor, buy, fomo, sell = bands[0], bands[1], bands[6], bands[7]
            if floor is not None and price < floor:
                side, label = "low", "抄底"
                where = f"低于彩虹图下沿 {usd(floor)}"
            elif buy is not None and price < buy:
                side, label = "low", "低估"
                where = f"低于彩虹图抄底线 {usd(buy)}"
            elif sell is not None and price >= sell:
                side, label = "high", "高估"
                where = f"高于彩虹图卖出线 {usd(sell)}"
            elif fomo is not None and price >= fomo:
                side, label = "high", "高估"
                where = f"高于彩虹图 FOMO 线 {usd(fomo)}"
            else:
                side, label, where = None, None, ""
            sentence = f"{zh_day(day)}比特币现价 {usd(price)}，{where}，处于{label}区。"
            points.append((day, side, label, sentence))
    item = episode_from_labels("rainbow", "彩虹图", points, max_age=FRESH_DAYS, url=BTC)
    if item:
        out.append(item)

    pi = cg_get("/api/index/pi-cycle-indicator", api_key)
    points = []
    if isinstance(pi, list):
        for row in pi:
            if not isinstance(row, dict):
                continue
            day = to_day(row.get("timestamp") or row.get("time"))
            short = as_float(row.get("ma_110"))
            long = as_float(row.get("ma_350_mu_2"))
            if day is None or short is None or long is None:
                continue
            if short >= long:
                side, label = "high", "高估"
            else:
                side, label = None, None
            sentence = (
                f"{zh_day(day)}比特币 Pi Cycle 的 110 日线 {usd(short)}，"
                f"350 日线 2 倍 {usd(long)}，短均线已升破长线，处于{label}区。"
            )
            points.append((day, side, label, sentence))
    item = episode_from_labels("pi-cycle", "Pi Cycle", points, max_age=FRESH_DAYS, url=BTC)
    if item:
        out.append(item)
    return out


def load_state() -> dict[str, Any]:
    if not STATE_PATH.is_file():
        return {"episodes": {}}
    try:
        doc = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"episodes": {}}
    episodes = doc.get("episodes") if isinstance(doc, dict) else None
    return {"episodes": episodes if isinstance(episodes, dict) else {}}


def save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(STATE_PATH)


def same_episode(prev: Any, item: Episode) -> bool:
    if not isinstance(prev, dict) or not prev.get("sent"):
        return False
    return prev.get("side") == item.side and prev.get("label") == item.label and prev.get("since") == item.since


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--seen", default="", help="这些 id 只记入已发，不再推一条")
    args = parser.parse_args()
    seen = {part.strip() for part in args.seen.split(",") if part.strip()}
    settings = env()
    items = build_local(settings.get("COINGLASS_API_KEY") or "")
    state = load_state()
    episodes: dict[str, Any] = dict(state.get("episodes") or {})
    webhook = settings.get("LARK_ALERT_WEBHOOK") or ""
    pending = 0
    for item in items:
        if item.side is None:
            episodes[item.id] = {"side": None, "label": None, "since": None, "day": item.day, "sent": False}
            print(f"[zone] {item.id} 中性 {item.day}")
            continue
        if not item.fresh:
            print(f"[zone] {item.id} 跳过 {item.stale_note}")
            continue
        prev = episodes.get(item.id)
        if prev is None:
            # 冷启动：只建基线，不把已经发生的跌破/站上补成当天新闻。
            episodes[item.id] = {"side": item.side, "label": item.label, "since": item.since, "day": item.day, "sent": True}
            print(f"[zone] {item.id} 冷启动建基线 {item.label} since {item.since}")
            continue
        if item.id in seen or same_episode(prev, item):
            episodes[item.id] = {"side": item.side, "label": item.label, "since": item.since, "day": item.day, "sent": True}
            print(f"[zone] {item.id} 已发 {item.label} since {item.since}")
            continue
        print(f"---- {item.id} {item.label} since {item.since}")
        print(item.text)
        pending += 1
        if not args.push:
            continue
        if not webhook:
            raise RuntimeError("缺少 LARK_ALERT_WEBHOOK")
        send(webhook, settings.get("LARK_ALERT_SECRET"), item.text)
        episodes[item.id] = {"side": item.side, "label": item.label, "since": item.since, "day": item.day, "sent": True}
        print(f"[zone] pushed {item.id}")
    if args.push or seen:
        state["episodes"] = episodes
        save_state(state)
    print(f"[zone] pending {pending}")
    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except Exception as exc:  # noqa: BLE001
        print(f"[zone] ERROR {exc}", file=sys.stderr)
        raise SystemExit(1)
