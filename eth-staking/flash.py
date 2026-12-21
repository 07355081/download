#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""ETH 质押总量 / 占供应 / 进出队列 → Lark 新闻体。

只发最新完整日（距今 ≤2 天）。不回扫历史日。
正文可直接发稿；若质押量相对此前全日创高，句中写「创历史新高」。

阈值条（【历史阈值警报】）只看最新一日与上一数据日：
- 入口与出口队列交叉，双向，较大一侧不少于 5 万枚
- 入口或出口队列创序列新高
- 入口或出口队列降至零，或从零重新出现排队
- 质押占供应上穿或跌破整数关
冷启动只记基线，不把已经发生的交叉当成当天新闻。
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
    HERE / "output" / "json" / "eth_staking.json",
    Path("/root/dashboard/public/json/eth-staking/eth_staking.json"),
    ROOT.parent / "data-dashboard" / "public" / "json" / "eth-staking" / "eth_staking.json",
]
STATE_PATH = HERE / "output" / "eth_staking_lark.json"
LOG_PATH = HERE / "flash.log"
PAGE = "https://data.wublock123.com/dashboard/eth-indicators"
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT.parent / "data-dashboard" / ".env.live",
    ROOT / ".env",
]
TZ_CN = timezone(timedelta(hours=8))
FRESH_DAYS = 2
QUEUE_MIN_ETH = 50_000
MAX_GAP_DAYS = 4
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
    body = as_news(text)
    payload: dict[str, Any] = {"msg_type": "text", "content": {"text": body}}
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = gen_sign(secret, ts)
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
        method="POST",
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        raw = resp.read().decode("utf-8", errors="replace")
    if raw:
        result = json.loads(raw)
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


def load_rows(explicit: str = "") -> list[dict[str, Any]]:
    paths = [Path(explicit)] if explicit else JSON_CANDIDATES
    rows: list[dict[str, Any]] = []
    for path in paths:
        if not path.is_file():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        data = doc.get("data") if isinstance(doc, dict) else None
        if isinstance(data, list):
            rows = [r for r in data if isinstance(r, dict) and r.get("day")]
            rows.sort(key=lambda r: str(r["day"]))
            print(f"[eth-staking] json={path} n={len(rows)}")
            break
    if rows and fresh(str(rows[-1]["day"])):
        return rows
    try:
        req = urllib.request.Request(
            "https://data.wublock123.com/json/eth-staking/eth_staking.json",
            headers={"User-Agent": "eth-staking-flash/1.0"},
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        data = doc.get("data") if isinstance(doc, dict) else None
        remote = [r for r in data if isinstance(r, dict) and r.get("day")] if isinstance(data, list) else []
        remote.sort(key=lambda r: str(r["day"]))
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        print(f"[WARN] 线上质押 JSON 读取失败，改用本地: {exc}", file=sys.stderr)
        remote = []
    if remote and (not rows or str(remote[-1]["day"]) >= str(rows[-1]["day"])):
        print(f"[eth-staking] 改用线上 n={len(remote)}")
        return remote
    if not rows:
        raise FileNotFoundError("找不到 eth_staking.json，请先跑 download.py")
    return rows


def cn_day(day: str) -> str:
    y, m, d = day.split("-")
    return f"{int(y)} 年 {int(m)} 月 {int(d)} 日"


def eth_text(n: float) -> str:
    if n >= 100_000:
        return f"{n / 10_000:.0f} 万枚"
    return f"{n:,.0f} 枚"


def fresh(day: str) -> bool:
    d = datetime.strptime(day, "%Y-%m-%d").date()
    return (datetime.now(timezone.utc).date() - d).days <= FRESH_DAYS


def is_ath(rows: list[dict[str, Any]], day: str) -> bool:
    cur = next((r for r in rows if str(r["day"]) == day), None)
    if not cur or not isinstance(cur.get("staked_eth"), (int, float)):
        return False
    prior = [
        float(r["staked_eth"])
        for r in rows
        if str(r["day"]) < day and isinstance(r.get("staked_eth"), (int, float))
    ]
    if len(prior) < 30:
        return False
    return float(cur["staked_eth"]) > max(prior)


def news_text(row: dict[str, Any], ath: bool) -> str:
    staked = float(row["staked_eth"])
    pct = row.get("staked_pct")
    entry = row.get("entry_queue_eth")
    bits = [
        f"据吴说数据中心统计，截至 {cn_day(str(row['day']))}，",
        f"以太坊质押总量约 {eth_text(staked)}",
    ]
    if ath:
        bits.append("，创历史新高")
    if isinstance(pct, (int, float)):
        bits.append(f"，约占供应 {float(pct):.2f}%")
    bits.append("。")
    if isinstance(entry, (int, float)):
        bits.append(f"质押入口队列仍约有 {eth_text(float(entry))}等待进入。")
    bits.append("口径为 validatorqueue.com 公开日序列。")
    bits.append(f"\n{PAGE}")
    return "".join(bits)


def queue_side(entry: Any, exit_: Any) -> str | None:
    if not isinstance(entry, (int, float)) or not isinstance(exit_, (int, float)):
        return None
    if float(entry) > float(exit_):
        return "entry"
    if float(exit_) > float(entry):
        return "exit"
    return None


def last_pair(rows: list[dict[str, Any]]) -> tuple[dict[str, Any], dict[str, Any]] | None:
    if len(rows) < 2:
        return None
    cur, prev = rows[-1], rows[-2]
    try:
        a = datetime.strptime(str(prev["day"]), "%Y-%m-%d").date()
        b = datetime.strptime(str(cur["day"]), "%Y-%m-%d").date()
    except ValueError:
        return None
    gap = (b - a).days
    if gap <= 0 or gap > MAX_GAP_DAYS:
        return None
    return cur, prev


def detect_queue_cross(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    found = last_pair(rows)
    if not found:
        return None
    cur, prev = found
    side_cur = queue_side(cur.get("entry_queue_eth"), cur.get("exit_queue_eth"))
    side_prev = queue_side(prev.get("entry_queue_eth"), prev.get("exit_queue_eth"))
    if side_cur is None or side_prev is None or side_cur == side_prev:
        return None
    entry = float(cur["entry_queue_eth"])
    exit_ = float(cur["exit_queue_eth"])
    if max(entry, exit_) < QUEUE_MIN_ETH:
        return None
    return {"side": side_cur, "cur": cur, "prev": prev}


def detect_queue_high(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    cur = rows[-1]
    for key, label in (("entry_queue_eth", "entry"), ("exit_queue_eth", "exit")):
        value = cur.get(key)
        if not isinstance(value, (int, float)) or float(value) <= 0:
            continue
        prior = [
            float(r[key]) for r in rows[:-1] if isinstance(r.get(key), (int, float))
        ]
        if len(prior) < 30:
            continue
        if float(value) > max(prior):
            out.append({"key": label, "value": float(value)})
    return out


def detect_queue_zero(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    found = last_pair(rows)
    if not found:
        return []
    cur, prev = found
    out: list[dict[str, Any]] = []
    for key, label in (("entry_queue_eth", "entry"), ("exit_queue_eth", "exit")):
        before, now = prev.get(key), cur.get(key)
        if not isinstance(before, (int, float)) or not isinstance(now, (int, float)):
            continue
        if float(before) > 0 and float(now) <= 0:
            out.append({"key": label, "dir": "to-zero", "value": 0.0})
        elif float(before) <= 0 and float(now) > 0:
            out.append({"key": label, "dir": "from-zero", "value": float(now)})
    return out


def detect_pct_cross(rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    found = last_pair(rows)
    if not found:
        return None
    cur, prev = found
    before, now = prev.get("staked_pct"), cur.get("staked_pct")
    if not isinstance(before, (int, float)) or not isinstance(now, (int, float)):
        return None
    low, high = int(float(before)), int(float(now))
    if low == high:
        return None
    return {
        "level": high,
        "dir": "up" if high > low else "down",
        "cur": cur,
        "prev": prev,
    }


def queue_name(label: str) -> str:
    return "入口" if label == "entry" else "出口"


def cross_text(event: dict[str, Any]) -> str:
    cur, prev = event["cur"], event["prev"]
    entry = float(cur["entry_queue_eth"])
    exit_ = float(cur["exit_queue_eth"])
    prev_entry = float(prev["entry_queue_eth"])
    prev_exit = float(prev["exit_queue_eth"])
    if event["side"] == "exit":
        head = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['day']))}，"
            f"以太坊质押出口队列约 {eth_text(exit_)}，已超过入口队列的约 {eth_text(entry)}。"
        )
    else:
        head = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['day']))}，"
            f"以太坊质押入口队列约 {eth_text(entry)}，已超过出口队列的约 {eth_text(exit_)}。"
        )
    before = (
        f"上一数据日出口约 {eth_text(prev_exit)}，入口约 {eth_text(prev_entry)}，"
        f"领先方向与最新一日相反。"
    )
    return (
        f"{THRESHOLD_MARK}\n{head}{before}"
        f"口径为 validatorqueue.com 公开日序列。\n{PAGE}"
    )


def high_text(item: dict[str, Any], cur: dict[str, Any]) -> str:
    label = queue_name(item["key"])
    return (
        f"{THRESHOLD_MARK}\n"
        f"据吴说数据中心统计，截至 {cn_day(str(cur['day']))}，"
        f"以太坊质押{label}队列约 {eth_text(item['value'])}，"
        f"创 validatorqueue.com 日序列以来新高。"
        f"口径为 validatorqueue.com 公开日序列。\n{PAGE}"
    )


def zero_text(item: dict[str, Any], cur: dict[str, Any]) -> str:
    label = queue_name(item["key"])
    if item["dir"] == "to-zero":
        body = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['day']))}，"
            f"以太坊质押{label}队列已降至零，暂无排队等待。"
        )
    else:
        body = (
            f"据吴说数据中心统计，截至 {cn_day(str(cur['day']))}，"
            f"以太坊质押{label}队列在归零后重新出现排队，当前约 {eth_text(item['value'])}。"
        )
    return f"{THRESHOLD_MARK}\n{body}口径为 validatorqueue.com 公开日序列。\n{PAGE}"


def pct_text(event: dict[str, Any]) -> str:
    cur = event["cur"]
    pct = float(cur["staked_pct"])
    level = event["level"]
    verb = "上穿" if event["dir"] == "up" else "跌破"
    return (
        f"{THRESHOLD_MARK}\n"
        f"据吴说数据中心统计，截至 {cn_day(str(cur['day']))}，"
        f"以太坊质押量约占供应 {pct:.2f}%，{verb} {level}% 整数关。"
        f"口径为 validatorqueue.com 公开日序列。\n{PAGE}"
    )


def collect_events(rows: list[dict[str, Any]], day: str) -> list[tuple[str, str]]:
    events: list[tuple[str, str]] = []
    cross = detect_queue_cross(rows)
    if cross:
        events.append((f"eth-queue-cross-{cross['side']}-{day}", cross_text(cross)))
    for item in detect_queue_high(rows):
        events.append((f"eth-queue-high-{item['key']}-{day}", high_text(item, rows[-1])))
    for item in detect_queue_zero(rows):
        events.append(
            (f"eth-queue-zero-{item['key']}-{item['dir']}-{day}", zero_text(item, rows[-1]))
        )
    pct = detect_pct_cross(rows)
    if pct:
        events.append((f"eth-staked-pct-{pct['dir']}-{pct['level']}-{day}", pct_text(pct)))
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
        print("[eth-staking] 无数据")
        return 0
    latest = rows[-1]
    day = str(latest["day"])
    if not fresh(day):
        print(f"[skip] 最新日 {day} 超过 {FRESH_DAYS} 天，不发")
        return 0
    ath = is_ath(rows, day)
    msg_id = f"eth-staking-daily-{day}"
    text = news_text(latest, ath)
    state = load_state()
    cold = state.get("lastDay") is None
    events = [] if cold else collect_events(rows, day)
    print("---")
    print(f"id={msg_id} ath={ath} already={msg_id in state['sentIds']} cold={cold}")
    print(as_news(text))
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
    for item_id, item_text in [(msg_id, text), *events]:
        if item_id in state["sentIds"] and not args.force:
            print(f"[skip] already {item_id}")
            continue
        try:
            send_lark(webhook, secret, item_text)
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"[ERROR] Lark 失败 {item_id}: {exc}", file=sys.stderr)
            append_log(stamp, item_id, False, item_text)
            failures += 1
            continue
        print(f"[pushed] {item_id}")
        if item_id not in state["sentIds"]:
            state["sentIds"].append(item_id)
        append_log(stamp, item_id, True, item_text)
    state["sentIds"] = state["sentIds"][-300:]
    state["lastDay"] = day
    save_state(state)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
