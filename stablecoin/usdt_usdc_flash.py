#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""稳定币总量与币种/分链交叉 → Lark 阈值新闻。

读 DefiLlama 分链市值日序列（与看板 stablecoin-marketcap 同源）：
- USDT 与 USDC 市值交叉，双向
- 全市场稳定币合计上穿或跌破 2500 亿、3000 亿美元
- Tron 与 Ethereum 分链稳定币市值交叉，双向

只看最新两个数据日。冷启动只记基线，不把已经发生的交叉写成当天新闻。
口径不含 RWA，与 Token Terminal 合并数不可直接对表。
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
    HERE / "output" / "json" / "stablecoins_marketcap.json",
    ROOT.parent / "data-dashboard" / "public" / "json" / "stablecoin" / "stablecoins_marketcap.json",
    Path("/root/dashboard/public/json/stablecoin/stablecoins_marketcap.json"),
]
STATE_PATH = HERE / "output" / "usdt_usdc_lark.json"
LOG_PATH = HERE / "usdt_usdc_flash.log"
PAGE = "https://data.wublock123.com/dashboard/stablecoin-marketcap"
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT.parent / "data-dashboard" / ".env.live",
    ROOT / ".env",
]
TZ_CN = timezone(timedelta(hours=8))
FRESH_DAYS = 3
MAX_GAP_DAYS = 4
THRESHOLD_MARK = "【历史阈值警报】"
TOTAL_LEVELS = (250_000_000_000.0, 300_000_000_000.0)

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


def fetch_remote() -> list[dict[str, Any]]:
    url = "https://data.wublock123.com/json/stablecoin/stablecoins_marketcap.json"
    req = urllib.request.Request(url, headers={"User-Agent": "usdt-usdc-flash/1.0"})
    with urllib.request.urlopen(req, timeout=90) as resp:
        return normalize(json.loads(resp.read().decode("utf-8")))


def normalize(doc: Any) -> list[dict[str, Any]]:
    data = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(data, list):
        return []
    rows: list[dict[str, Any]] = []
    for row in data:
        if not isinstance(row, dict):
            continue
        day = str(row.get("time") or "")[:10]
        if len(day) != 10:
            continue
        item: dict[str, Any] = {"time": day}
        for key, value in row.items():
            if key == "time":
                continue
            if isinstance(value, (int, float)):
                item[key] = float(value)
        rows.append(item)
    rows.sort(key=lambda r: str(r["time"]))
    return rows


def load_rows(explicit: str = "") -> list[dict[str, Any]]:
    paths = [Path(explicit)] if explicit else JSON_CANDIDATES
    rows: list[dict[str, Any]] = []
    for path in paths:
        if not path.is_file():
            continue
        rows = normalize(json.loads(path.read_text(encoding="utf-8")))
        print(f"[usdt-usdc] json={path} n={len(rows)}")
        break
    if rows and fresh(str(rows[-1]["time"])):
        return rows
    try:
        remote = fetch_remote()
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        print(f"[WARN] 线上稳定币 JSON 读取失败，改用本地: {exc}", file=sys.stderr)
        return rows
    if remote and (not rows or str(remote[-1]["time"]) >= str(rows[-1]["time"])):
        print(f"[usdt-usdc] 改用线上 n={len(remote)}")
        return remote
    return rows


def cn_day(day: str) -> str:
    y, m, d = day.split("-")
    return f"{int(y)} 年 {int(m)} 月 {int(d)} 日"


def yi(usd: float) -> str:
    value = usd / 1e8
    if abs(value) >= 100:
        return f"{value:,.0f} 亿美元"
    if abs(value) >= 10:
        return f"{value:.1f} 亿美元"
    return f"{value:.2f} 亿美元"


def fresh(day: str) -> bool:
    d = datetime.strptime(day, "%Y-%m-%d").date()
    return (datetime.now(timezone.utc).date() - d).days <= FRESH_DAYS


def last_pair(rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if len(rows) < 2:
        return None
    cur, prev = rows[-1], rows[-2]
    try:
        a = datetime.strptime(str(prev["time"]), "%Y-%m-%d").date()
        b = datetime.strptime(str(cur["time"]), "%Y-%m-%d").date()
    except ValueError:
        return None
    gap = (b - a).days
    if gap <= 0 or gap > MAX_GAP_DAYS:
        return None
    return cur, prev


def side(a: float, b: float) -> str | None:
    if a > b:
        return "a"
    if b > a:
        return "b"
    return None


def detect_cross(
    cur: dict[str, Any],
    prev: dict[str, Any],
    left: str,
    right: str,
) -> str | None:
    a_now, b_now = cur.get(left), cur.get(right)
    a_prev, b_prev = prev.get(left), prev.get(right)
    if not all(isinstance(x, (int, float)) for x in (a_now, b_now, a_prev, b_prev)):
        return None
    now = side(float(a_now), float(b_now))
    before = side(float(a_prev), float(b_prev))
    if now is None or before is None or now == before:
        return None
    return now


def detect_total_level(cur: dict[str, Any], prev: dict[str, Any]) -> list[dict[str, Any]]:
    now, before = cur.get("all_stablecoins"), prev.get("all_stablecoins")
    if not isinstance(now, (int, float)) or not isinstance(before, (int, float)):
        return []
    out: list[dict[str, Any]] = []
    for level in TOTAL_LEVELS:
        if float(before) < level <= float(now):
            out.append({"level": level, "dir": "up"})
        elif float(before) >= level > float(now):
            out.append({"level": level, "dir": "down"})
    return out


def usdt_usdc_text(cur: dict[str, Any], prev: dict[str, Any], who: str) -> str:
    usdt = float(cur["all_usdt"])
    usdc = float(cur["all_usdc"])
    usdt_prev = float(prev["all_usdt"])
    usdc_prev = float(prev["all_usdc"])
    if who == "a":
        body = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['time']))}，"
            f"Tether（USDT）流通市值约 {yi(usdt)}，重新超过 USDC 的约 {yi(usdc)}。"
        )
    else:
        body = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['time']))}，"
            f"USDC 流通市值约 {yi(usdc)}，超过 Tether（USDT）的约 {yi(usdt)}。"
        )
    body += (
        f"上一数据日 USDT 约 {yi(usdt_prev)}、USDC 约 {yi(usdc_prev)}，领先方向与最新一日相反。"
        f"口径为 DefiLlama 稳定币流通市值，不含 RWA。\n{PAGE}"
    )
    return f"{THRESHOLD_MARK}\n{body}"


def total_text(cur: dict[str, Any], item: dict[str, Any]) -> str:
    total = float(cur["all_stablecoins"])
    level = item["level"]
    if item["dir"] == "up":
        body = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['time']))}，"
            f"全市场稳定币流通市值约 {yi(total)}，上穿 {yi(level)} 关口。"
        )
    else:
        body = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['time']))}，"
            f"全市场稳定币流通市值约 {yi(total)}，跌破 {yi(level)} 关口。"
        )
    body += f"口径为 DefiLlama 稳定币流通市值，不含 RWA。\n{PAGE}"
    return f"{THRESHOLD_MARK}\n{body}"


def chain_text(cur: dict[str, Any], prev: dict[str, Any], who: str) -> str:
    tron = float(cur["tron_stablecoins"])
    eth = float(cur["ethereum_stablecoins"])
    tron_prev = float(prev["tron_stablecoins"])
    eth_prev = float(prev["ethereum_stablecoins"])
    if who == "a":
        body = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['time']))}，"
            f"Tron 链上稳定币流通市值约 {yi(tron)}，超过以太坊的约 {yi(eth)}。"
        )
    else:
        body = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['time']))}，"
            f"以太坊链上稳定币流通市值约 {yi(eth)}，重新超过 Tron 的约 {yi(tron)}。"
        )
    body += (
        f"上一数据日 Tron 约 {yi(tron_prev)}、以太坊约 {yi(eth_prev)}，领先方向与最新一日相反。"
        f"口径为 DefiLlama 分链稳定币流通市值，不含 RWA。\n{PAGE}"
    )
    return f"{THRESHOLD_MARK}\n{body}"


def collect_events(rows: list[dict[str, Any]]) -> list[tuple[str, str]]:
    found = last_pair(rows)
    if not found:
        return []
    cur, prev = found
    day = str(cur["time"])
    events: list[tuple[str, str]] = []
    who = detect_cross(cur, prev, "all_usdt", "all_usdc")
    if who:
        events.append((f"stablecoin-usdt-usdc-{who}-{day}", usdt_usdc_text(cur, prev, who)))
    for item in detect_total_level(cur, prev):
        events.append(
            (
                f"stablecoin-total-{item['dir']}-{int(item['level'] / 1e8)}yi-{day}",
                total_text(cur, item),
            )
        )
    who = detect_cross(cur, prev, "tron_stablecoins", "ethereum_stablecoins")
    if who:
        events.append((f"stablecoin-tron-eth-{who}-{day}", chain_text(cur, prev, who)))
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--json", default="", help="覆盖 JSON 路径")
    args = parser.parse_args()
    try:
        rows = load_rows(args.json)
    except (OSError, json.JSONDecodeError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    if not rows:
        print("[usdt-usdc] 无数据")
        return 0
    latest = str(rows[-1]["time"])
    if not fresh(latest):
        print(f"[skip] 最新日 {latest} 过旧")
        return 0
    state = load_state()
    cold = state.get("lastDay") is None
    events = [] if cold else collect_events(rows)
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
