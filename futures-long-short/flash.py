#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BTC、ETH 全网账户多空比穿越 50% → Lark 阈值新闻。

只看最新完整 UTC 日与上一日。双向：多头由下向上穿、由上向下穿都报。
噪声过滤：交叉后领先一侧至少 1 个百分点，且此前 10 日都在另一侧，
避免 50% 附近来回抖动刷屏。冷启动只记基线。
口径 CoinGlass Binance 全网账户，日频。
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
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
JSON_CANDIDATES = [
    HERE / "output" / "json" / "futures_long_short.json",
    Path("/root/dashboard/public/json/futures-long-short/futures_long_short.json"),
    ROOT.parent / "data-dashboard" / "public" / "json" / "futures-long-short" / "futures_long_short.json",
]
STATE_PATH = HERE / "output" / "futures_long_short_lark.json"
LOG_PATH = HERE / "flash.log"
PAGE = "https://data.wublock123.com/dashboard/futures"
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT.parent / "data-dashboard" / ".env.live",
    ROOT / ".env",
]
TZ_CN = timezone(timedelta(hours=8))
FRESH_DAYS = 3
LEVEL = 50.0
MIN_LEAD_PP = 1.0
CONFIRM_DAYS = 10
THRESHOLD_MARK = "【历史阈值警报】"
ASSET_NAMES = {"BTC": "比特币", "ETH": "以太坊"}

sys.path.insert(0, str(ROOT))
from lark_copy import as_news  # noqa: E402


def load_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for path in ENV_CANDIDATES:
        if not path.is_file():
            continue
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            line = line.strip().lstrip("\ufeff")
            if not line or line.startswith("#") or "=" not in line:
                continue
            key, value = line.split("=", 1)
            env[key.strip()] = value.strip().strip('"').strip("'")
    for key in ("LARK_ALERT_WEBHOOK", "LARK_ALERT_SECRET"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def gen_sign(secret: str, timestamp: str) -> str:
    digest = hmac.new(f"{timestamp}\n{secret}".encode(), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def send_lark(webhook: str, secret: str | None, text: str) -> None:
    payload: dict[str, Any] = {"msg_type": "text", "content": {"text": as_news(text)}}
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = gen_sign(secret, ts)
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        body = resp.read().decode("utf-8", errors="replace")
    if body:
        result = json.loads(body)
        if str(result.get("code", "0")) != "0":
            raise RuntimeError(f"Lark 返回异常: {result}")


def load_state() -> dict[str, Any]:
    empty = {"sentIds": [], "lastDay": None}
    if not STATE_PATH.is_file():
        return empty
    try:
        doc = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    if not isinstance(doc, dict):
        return empty
    ids = doc.get("sentIds")
    return {
        "sentIds": [x for x in ids if isinstance(x, str)] if isinstance(ids, list) else [],
        "lastDay": doc.get("lastDay") if isinstance(doc.get("lastDay"), str) else None,
    }


def save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(STATE_PATH)


def append_log(stamp: str, msg_id: str, ok: bool, text: str) -> None:
    line = json.dumps({"ts": stamp, "id": msg_id, "ok": ok, "text": text}, ensure_ascii=False)
    with LOG_PATH.open("a", encoding="utf-8") as handle:
        handle.write(line + "\n")


def load_series() -> dict[str, list[dict[str, Any]]]:
    today = datetime.now(timezone.utc).date().isoformat()
    for path in JSON_CANDIDATES:
        if not path.is_file():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        series = doc.get("series") if isinstance(doc, dict) else None
        if not isinstance(series, dict):
            continue
        out: dict[str, list[dict[str, Any]]] = {}
        for asset, rows in series.items():
            if not isinstance(rows, list):
                continue
            # 当日 UTC 日线还没走完，只用完整日。
            clean = [
                r
                for r in rows
                if isinstance(r, dict)
                and isinstance(r.get("day"), str)
                and str(r["day"]) < today
                and isinstance(r.get("long_pct"), (int, float))
            ]
            clean.sort(key=lambda r: str(r["day"]))
            out[str(asset)] = clean
        print(f"[futures-long-short] json={path} assets={sorted(out)} today={today}")
        return out
    raise FileNotFoundError("找不到 futures_long_short.json")


def cn_day(day: str) -> str:
    y, m, d = day.split("-")
    return f"{int(y)} 年 {int(m)} 月 {int(d)} 日"


def fresh(day: str) -> bool:
    d = datetime.strptime(day, "%Y-%m-%d").date()
    return (datetime.now(timezone.utc).date() - d).days <= FRESH_DAYS


def detect(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if len(rows) < CONFIRM_DAYS + 2:
        return None
    cur, prev = rows[-1], rows[-2]
    now = float(cur["long_pct"])
    before = float(prev["long_pct"])
    if (before - LEVEL) * (now - LEVEL) >= 0:
        return None
    if abs(now - LEVEL) < MIN_LEAD_PP:
        return None
    side = 1 if now > LEVEL else -1
    window = [float(r["long_pct"]) for r in rows[-(CONFIRM_DAYS + 1) : -1]]
    if any((value - LEVEL) * side >= 0 for value in window):
        return None
    return {"cur": cur, "prev": prev, "side": side, "now": now, "before": before}


def build_text(asset: str, event: dict[str, Any]) -> str:
    cur = event["cur"]
    name = ASSET_NAMES.get(asset, asset)
    now = event["now"]
    before = event["before"]
    if event["side"] > 0:
        head = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['day']))}，"
            f"{name}全网账户多头占比约 {now:.2f}%，上穿 50%，由空头占多数转为多头占多数。"
        )
    else:
        head = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['day']))}，"
            f"{name}全网账户多头占比约 {now:.2f}%，跌破 50%，由多头占多数转为空头占多数。"
        )
    return (
        f"{THRESHOLD_MARK}\n{head}"
        f"上一数据日多头占比约 {before:.2f}%，此前 {CONFIRM_DAYS} 日均在另一侧。"
        f"口径为 CoinGlass Binance 全网账户多空比，日频；不是持仓量加权，也不是大户账户。\n{PAGE}"
    )


def collect_events(series: dict[str, list[dict[str, Any]]]) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    for asset in sorted(series):
        rows = series[asset]
        if not rows:
            continue
        event = detect(rows)
        if not event:
            continue
        day = str(event["cur"]["day"])
        direction = "up" if event["side"] > 0 else "down"
        events.append(
            (f"futures-ls-{asset.lower()}-{direction}-{day}", build_text(asset, event))
        )
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        series = load_series()
    except (OSError, json.JSONDecodeError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    if not series:
        print("[futures-long-short] 无数据")
        return 0
    latest = max(str(rows[-1]["day"]) for rows in series.values() if rows)
    if not fresh(latest):
        print(f"[skip] 最新日 {latest} 过旧")
        return 0
    state = load_state()
    cold = state.get("lastDay") is None
    events = [] if cold else collect_events(series)
    print("---")
    print(f"latest={latest} cold={cold} events={len(events)}")
    for event_id, event_text in events:
        print("---")
        print(f"id={event_id} already={event_id in state['sentIds']}")
        print(as_news(event_text))
    if not args.push:
        print("\n[dry-run] 未推送")
        return 0
    env = load_env()
    webhook = (env.get("LARK_ALERT_WEBHOOK") or "").strip()
    secret = (env.get("LARK_ALERT_SECRET") or "").strip() or None
    if not webhook:
        print("[ERROR] 未配置 LARK_ALERT_WEBHOOK", file=sys.stderr)
        return 2
    stamp = datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S")
    failures = 0
    for event_id, event_text in events:
        if event_id in state["sentIds"] and not args.force:
            print(f"[skip] already {event_id}")
            continue
        try:
            send_lark(webhook, secret, event_text)
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"[ERROR] Lark 失败 {event_id}: {exc}", file=sys.stderr)
            append_log(stamp, event_id, False, event_text)
            failures += 1
            continue
        print(f"[pushed] {event_id}")
        state["sentIds"].append(event_id)
        append_log(stamp, event_id, True, event_text)
    state["sentIds"] = state["sentIds"][-200:]
    state["lastDay"] = latest
    save_state(state)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
