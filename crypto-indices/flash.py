#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BTC 市值占比穿越 50%、60% → Lark 阈值新闻。

读 crypto-indices 日序列里的 btc_dom（CoinMarketCap 全球市值占比）。
只看最新一日与上一日，双向都报。缓冲 0.3 个百分点，避免在关口附近来回抖动刷屏。
冷启动只记基线，不回补已经发生的穿越。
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
    HERE / "output" / "json" / "history.json",
    Path("/root/dashboard/public/json/crypto-indices/history.json"),
    ROOT.parent / "data-dashboard" / "public" / "json" / "crypto-indices" / "history.json",
]
STATE_PATH = HERE / "output" / "btc_dom_lark.json"
LOG_PATH = HERE / "btc_dom_flash.log"
PAGE = "https://data.wublock123.com/dashboard/crypto-indices"
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT.parent / "data-dashboard" / ".env.live",
    ROOT / ".env",
]
TZ_CN = timezone(timedelta(hours=8))
FRESH_DAYS = 5
LEVELS = (50.0, 60.0)
BUFFER_PP = 0.3
THRESHOLD_MARK = "【历史阈值警报】"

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


def normalize(doc: Any) -> list[dict[str, Any]]:
    market = doc.get("market") if isinstance(doc, dict) else None
    series = market.get("series") if isinstance(market, dict) else None
    if not isinstance(series, list):
        return []
    rows = [
        r
        for r in series
        if isinstance(r, dict)
        and isinstance(r.get("date"), str)
        and isinstance(r.get("btc_dom"), (int, float))
    ]
    rows.sort(key=lambda r: str(r["date"]))
    return rows


def fetch_remote() -> list[dict[str, Any]]:
    url = "https://data.wublock123.com/json/crypto-indices/history.json"
    req = urllib.request.Request(url, headers={"User-Agent": "btc-dom-flash/1.0"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        return normalize(json.loads(resp.read().decode("utf-8")))


def load_series() -> list[dict[str, Any]]:
    rows: list[dict[str, Any]] = []
    for path in JSON_CANDIDATES:
        if not path.is_file():
            continue
        rows = normalize(json.loads(path.read_text(encoding="utf-8")))
        print(f"[btc-dom] json={path} n={len(rows)}")
        break
    if rows and (datetime.now(timezone.utc).date() - datetime.strptime(str(rows[-1]["date"]), "%Y-%m-%d").date()).days <= 1:
        return rows
    try:
        remote = fetch_remote()
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        print(f"[WARN] 线上 crypto-indices 读取失败，改用本地: {exc}", file=sys.stderr)
        return rows
    if remote and (not rows or str(remote[-1]["date"]) >= str(rows[-1]["date"])):
        print(f"[btc-dom] 改用线上 n={len(remote)}")
        return remote
    return rows


def cn_day(day: str) -> str:
    y, m, d = day.split("-")
    return f"{int(y)} 年 {int(m)} 月 {int(d)} 日"


def fresh(day: str) -> bool:
    d = datetime.strptime(day, "%Y-%m-%d").date()
    return (datetime.now(timezone.utc).date() - d).days <= FRESH_DAYS


def detect(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(rows) < 2:
        return []
    cur, prev = rows[-1], rows[-2]
    now = float(cur["btc_dom"])
    before = float(prev["btc_dom"])
    out: list[dict[str, Any]] = []
    for level in LEVELS:
        if (before - level) * (now - level) >= 0:
            continue
        if abs(now - level) < BUFFER_PP:
            continue
        out.append(
            {
                "level": level,
                "dir": "up" if now > level else "down",
                "now": now,
                "before": before,
                "cur": cur,
                "prev": prev,
            }
        )
    return out


def build_text(event: dict[str, Any]) -> str:
    cur = event["cur"]
    level = event["level"]
    now = event["now"]
    before = event["before"]
    verb = "上穿" if event["dir"] == "up" else "跌破"
    return (
        f"{THRESHOLD_MARK}\n"
        f"据吴说数据中心统计，截至 {cn_day(str(cur['date']))}，"
        f"比特币市值占全市场约 {now:.2f}%，{verb} {level:.0f}% 关口。"
        f"上一数据日约 {before:.2f}%。"
        f"口径为 CoinMarketCap 全球市值占比，日频；全市场总市值已扣除稳定币流通市值。\n{PAGE}"
    )


def collect_events(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    for event in detect(rows):
        day = str(event["cur"]["date"])
        events.append(
            (
                f"btc-dom-{event['dir']}-{int(event['level'])}-{day}",
                build_text(event),
            )
        )
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        rows = load_series()
    except (OSError, json.JSONDecodeError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    if not rows:
        print("[btc-dom] 无数据")
        return 0
    latest = str(rows[-1]["date"])
    if not fresh(latest):
        print(f"[skip] 最新日 {latest} 超过 {FRESH_DAYS} 天")
        return 0
    state = load_state()
    cold = state.get("lastDay") is None
    events = [] if cold else collect_events(rows)
    print("---")
    print(f"latest={latest} btc_dom={rows[-1]['btc_dom']} cold={cold} events={len(events)}")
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
