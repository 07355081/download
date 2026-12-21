#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""DEX 与发射台月手续费第一名易主 → Lark 阈值新闻。

读 dex-fees/download.py 产出的 dex_fees_monthly.json。
只看最近一个完整月与上一月：手续费第一名换人就报，与合计是否创 12 个月新高、
是否环比 50% 无关。冷启动只记基线，不回补已经发生的易主。
口径与看板 dex-fees 页一致：DefiLlama Dexs + Launchpad，同名版本已合并。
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
    HERE / "output" / "json" / "dex_fees_monthly.json",
    Path("/root/dashboard/public/json/dex_fees_monthly.json"),
    ROOT.parent / "data-dashboard" / "public" / "json" / "dex_fees_monthly.json",
]
STATE_PATH = HERE / "output" / "dex_fees_leader_lark.json"
LOG_PATH = HERE / "dex_fees_leader_flash.log"
PAGE = "https://data.wublock123.com/dashboard/dex-fees"
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT.parent / "data-dashboard" / ".env.live",
    ROOT / ".env",
]
TZ_CN = timezone(timedelta(hours=8))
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
    empty = {"sentIds": [], "lastMonth": None, "leader": None}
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
        "lastMonth": doc.get("lastMonth") if isinstance(doc.get("lastMonth"), str) else None,
        "leader": doc.get("leader") if isinstance(doc.get("leader"), str) else None,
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


def load_months() -> dict[str, dict[str, Any]]:
    for path in JSON_CANDIDATES:
        if not path.is_file():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        rows = doc.get("months") if isinstance(doc, dict) else None
        if not isinstance(rows, list):
            continue
        index: dict[str, dict[str, Any]] = {}
        for row in rows:
            if not isinstance(row, dict):
                continue
            month = str(row.get("month") or "")
            fees = row.get("fees_usd")
            protocols = row.get("protocols")
            if len(month) != 7 or not isinstance(fees, (int, float)) or not isinstance(protocols, list):
                continue
            index[month] = row
        print(f"[dex-fees-leader] json={path} months={len(index)}")
        return index
    raise FileNotFoundError("找不到 dex_fees_monthly.json")


def shift_month(month: str, delta: int) -> str:
    year, mon = int(month[:4]), int(month[5:7])
    total = year * 12 + (mon - 1) + delta
    return f"{total // 12}-{total % 12 + 1:02d}"


def top_protocol(row: dict[str, Any]) -> tuple[str, float] | None:
    best: tuple[str, float] | None = None
    for item in row.get("protocols") or []:
        if not isinstance(item, dict):
            continue
        name = item.get("name")
        fees = item.get("fees_usd")
        if not isinstance(name, str) or not isinstance(fees, (int, float)):
            continue
        if best is None or float(fees) > best[1]:
            best = (name, float(fees))
    return best


def yi(usd: float) -> str:
    return f"{usd / 1e8:.2f} 亿美元"


def month_zh(month: str) -> str:
    return f"{int(month[:4])} 年 {int(month[5:7])} 月"


def latest_complete_month(index: dict[str, dict[str, Any]]) -> str | None:
    """最新完整 UTC 月：数据里最大月份若等于当月则退回上一月。"""
    if not index:
        return None
    months = sorted(index)
    now = datetime.now(timezone.utc)
    current = f"{now.year}-{now.month:02d}"
    candidates = [m for m in months if m < current]
    return candidates[-1] if candidates else None


def build_text(month: str, prev: str, first: tuple[str, float], before: tuple[str, float],
               cur_row: dict[str, Any], prev_row: dict[str, Any]) -> str:
    return (
        f"{THRESHOLD_MARK}\n"
        f"据吴说数据中心统计，{month_zh(month)} DEX 与发射台手续费第一名由 "
        f"{before[0]} 变为 {first[0]}。"
        f"{first[0]} 当月约 {yi(first[1])}，{month_zh(prev)}第一名 {before[0]} 约 {yi(before[1])}。"
        f"当月合计约 {yi(float(cur_row['fees_usd']))}，上月合计约 {yi(float(prev_row['fees_usd']))}。"
        f"口径为 DefiLlama Dexs 与 Launchpad 手续费，同协议多版本已合并。\n{PAGE}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        index = load_months()
    except (OSError, json.JSONDecodeError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    month = latest_complete_month(index)
    if not month:
        print("[dex-fees-leader] 还没有完整月")
        return 0
    prev = shift_month(month, -1)
    cur_row, prev_row = index.get(month), index.get(prev)
    if not cur_row or not prev_row:
        print(f"[skip] 缺 {month} 或 {prev} 数据")
        return 0
    first = top_protocol(cur_row)
    before = top_protocol(prev_row)
    if not first or not before:
        print("[skip] 协议明细不足")
        return 0
    state = load_state()
    cold = state.get("lastMonth") is None
    changed = first[0] != before[0]
    msg_id = f"dex-fees-leader-{first[0].lower().replace(' ', '-')}-{month}"
    print(
        f"[dex-fees-leader] month={month} first={first[0]} prev={before[0]} "
        f"changed={changed} cold={cold}"
    )
    if not changed:
        if args.push and state.get("lastMonth") != month:
            state["lastMonth"] = month
            state["leader"] = first[0]
            save_state(state)
        print("[skip] 第一名未变")
        return 0
    text = build_text(month, prev, first, before, cur_row, prev_row)
    print("---")
    print(f"id={msg_id} cold={cold} already={msg_id in state['sentIds']}")
    print(as_news(text))
    if not args.push:
        print("\n[dry-run] 未推送")
        return 0
    if cold and not args.force:
        state["lastMonth"] = month
        state["leader"] = first[0]
        save_state(state)
        print("[skip] 冷启动只建基线，不回补已发生的易主")
        return 0
    if msg_id in state["sentIds"] and not args.force:
        print(f"[skip] already {msg_id}")
        return 0
    env = load_env()
    webhook = (env.get("LARK_ALERT_WEBHOOK") or "").strip()
    secret = (env.get("LARK_ALERT_SECRET") or "").strip() or None
    if not webhook:
        print("[ERROR] 未配置 LARK_ALERT_WEBHOOK", file=sys.stderr)
        return 2
    stamp = datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S")
    try:
        send_lark(webhook, secret, text)
    except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
        print(f"[ERROR] Lark 失败 {msg_id}: {exc}", file=sys.stderr)
        append_log(stamp, msg_id, False, text)
        return 1
    print(f"[pushed] {msg_id}")
    if msg_id not in state["sentIds"]:
        state["sentIds"].append(msg_id)
    state["sentIds"] = state["sentIds"][-60:]
    state["lastMonth"] = month
    state["leader"] = first[0]
    save_state(state)
    append_log(stamp, msg_id, True, text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
