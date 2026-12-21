#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""预测市场近 7 日成交与持仓 → Lark 新闻。

只发最新一条，同一 UTC 日一次。不加警报头，不回扫。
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
    HERE / "output" / "json" / "pm_weekly.json",
    Path("/root/dashboard/public/json/pm-weekly/pm_weekly.json"),
]
STATE_PATH = HERE / "output" / "pm_weekly_lark.json"
LOG_PATH = HERE / "pm_weekly_flash.log"
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT.parent / "data-dashboard" / ".env.live",
    ROOT / ".env",
]
TZ_CN = timezone(timedelta(hours=8))
JSON_URL = "https://data.wublock123.com/dashboard/prediction-markets"

PAGE = "https://data.wublock123.com/dashboard/prediction-markets"
sys.path.insert(0, str(ROOT))
from lark_copy import as_news  # noqa: E402


def load_env_file(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.is_file():
        return out
    for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip().lstrip("\ufeff")
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        out[key.strip()] = value.strip().strip('"').strip("'")
    return out


def merge_env() -> dict[str, str]:
    env: dict[str, str] = {}
    for path in ENV_CANDIDATES:
        env.update(load_env_file(path))
    for key in ("LARK_ALERT_WEBHOOK", "LARK_ALERT_SECRET"):
        if os.environ.get(key):
            env[key] = os.environ[key]
    return env


def gen_lark_sign(secret: str, timestamp: str) -> str:
    digest = hmac.new(f"{timestamp}\n{secret}".encode(), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def send_lark_text(webhook: str, secret: str | None, text: str) -> None:
    payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
    if secret:
        ts = str(int(time.time()))
        payload["timestamp"] = ts
        payload["sign"] = gen_lark_sign(secret, ts)
    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload).encode("utf-8"),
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
    if not STATE_PATH.is_file():
        return {"sentIds": []}
    try:
        doc = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"sentIds": []}
    ids = doc.get("sentIds") if isinstance(doc, dict) else None
    return {"sentIds": [x for x in ids if isinstance(x, str)] if isinstance(ids, list) else []}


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


def load_doc(explicit: str = "") -> dict[str, Any]:
    paths = [Path(explicit)] if explicit else JSON_CANDIDATES
    for path in paths:
        if path.is_file():
            doc = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("latest"), dict):
                print(f"[pm-weekly] json={path}")
                return doc
    raise FileNotFoundError("找不到 pm_weekly.json")


def load_history(doc: dict[str, Any]) -> list[dict[str, Any]]:
    rows = doc.get("data")
    if not isinstance(rows, list):
        return []
    clean = [
        r
        for r in rows
        if isinstance(r, dict) and isinstance(r.get("time"), str) and isinstance(r.get("volume"), list)
    ]
    clean.sort(key=lambda r: str(r["time"]))
    return clean


def venue_usd(row: dict[str, Any], name: str) -> float | None:
    for item in row.get("volume") or []:
        if isinstance(item, dict) and item.get("name") == name:
            usd = item.get("usd")
            if isinstance(usd, (int, float)):
                return float(usd)
    return None


def detect_lead_flip(history: list[dict[str, Any]]) -> dict[str, Any] | None:
    """Kalshi 与 Polymarket 近 7 日成交领先关系翻转才返回。"""
    if len(history) < 2:
        return None
    cur, prev = history[-1], history[-2]
    a_now, b_now = venue_usd(cur, "Kalshi"), venue_usd(cur, "Polymarket")
    a_prev, b_prev = venue_usd(prev, "Kalshi"), venue_usd(prev, "Polymarket")
    if None in (a_now, b_now, a_prev, b_prev):
        return None
    now_side = a_now > b_now
    prev_side = a_prev > b_prev
    if now_side == prev_side:
        return None
    return {
        "cur": cur,
        "prev": prev,
        "kalshi": a_now,
        "poly": b_now,
        "kalshi_prev": a_prev,
        "poly_prev": b_prev,
        "kalshi_leads": now_side,
    }


def build_flip_text(event: dict[str, Any]) -> str:
    day = str(event["cur"]["time"])
    year, month, date = day.split("-")
    if event["kalshi_leads"]:
        head = (
            f"据吴说数据中心统计，截至 {year} 年 {int(month)} 月 {int(date)} 日，"
            f"Kalshi 近 7 日名义成交约 {yi(event['kalshi'])}，"
            f"超过 Polymarket 的约 {yi(event['poly'])}。"
        )
    else:
        head = (
            f"据吴说数据中心统计，截至 {year} 年 {int(month)} 月 {int(date)} 日，"
            f"Polymarket 近 7 日名义成交约 {yi(event['poly'])}，"
            f"超过 Kalshi 的约 {yi(event['kalshi'])}。"
        )
    return as_news(
        f"【历史阈值警报】\n{head}"
        f"上一数据日 Kalshi 约 {yi(event['kalshi_prev'])}、Polymarket 约 {yi(event['poly_prev'])}，"
        f"领先方向与最新一日相反。口径为 DefiLlama 预测市场近 7 日名义成交。"
        f"\n{PAGE}"
    )

def bits(rows: list[Any], limit: int = 3) -> str:
    parts = []
    for row in rows[:limit]:
        if not isinstance(row, dict):
            continue
        name = str(row.get("name") or "")
        usd = row.get("usd")
        if name and isinstance(usd, (int, float)):
            parts.append(f"{name} 约 {yi(float(usd))}")
    return "、".join(parts)


def yi(usd: float) -> str:
    return f"{usd / 1e8:.2f} 亿美元"


def build_news(latest: dict[str, Any]) -> str:
    day = str(latest["time"])
    year, month, date = day.split("-")
    vol = float(latest.get("volume_7d") or 0)
    oi = float(latest.get("open_interest") or 0)
    vol_top = bits(latest.get("volume") or [])
    oi_top = bits(latest.get("oi") or [])
    text = (
        f"吴说获悉，据吴说数据中心统计，截至 {year} 年 {int(month)} 月 {int(date)} 日，"
        f"按 DefiLlama 口径，预测市场近 7 日名义成交合计约 {yi(vol)}"
        f"{('，其中 ' + vol_top) if vol_top else ''}。"
        f"未平仓合计约 {yi(oi)}"
        f"{('，其中 ' + oi_top) if oi_top else ''}。"
        f"口径为 DefiLlama，不是 Artemis，名单里没有 Rothera。"
        f"\n{PAGE}"
    )
    return as_news(text)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--json", default="", help="覆盖 JSON 路径")
    args = parser.parse_args()
    try:
        doc = load_doc(args.json)
    except (OSError, json.JSONDecodeError, FileNotFoundError) as exc:
        print(f"[ERROR] 读数失败: {exc}", file=sys.stderr)
        return 1
    latest = doc["latest"]
    day = str(latest["time"])
    if (datetime.now(timezone.utc).date() - datetime.strptime(day, "%Y-%m-%d").date()).days > 2:
        print(f"[skip] latest {day} too stale")
        return 0
    msg_id = f"pm-weekly-{day}"
    text = build_news(latest)
    state = load_state()
    history = load_history(doc)
    cold = state.get("lastDay") is None
    flip = None if cold else detect_lead_flip(history)
    flip_id = f"pm-kalshi-poly-flip-{day}" if flip else ""
    flip_text = build_flip_text(flip) if flip else ""
    print("---")
    print(f"id={msg_id} already={msg_id in state['sentIds']} cold={cold}")
    print(text)
    if flip:
        print("---")
        print(f"id={flip_id} already={flip_id in state['sentIds']}")
        print(flip_text)
    if not args.push:
        print("\n[dry-run] 未推送")
        return 0
    env = merge_env()
    webhook = (env.get("LARK_ALERT_WEBHOOK") or "").strip()
    secret = (env.get("LARK_ALERT_SECRET") or "").strip() or None
    if not webhook:
        print("[ERROR] 未配置 LARK_ALERT_WEBHOOK", file=sys.stderr)
        return 2
    stamp = datetime.now(TZ_CN).strftime("%Y-%m-%d %H:%M:%S")
    failures = 0
    for item_id, item_text in [(msg_id, text), (flip_id, flip_text)]:
        if not item_id:
            continue
        if item_id in state["sentIds"] and not args.force:
            print(f"[skip] already {item_id}")
            continue
        try:
            send_lark_text(webhook, secret, item_text)
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"[ERROR] Lark 失败 {item_id}: {exc}", file=sys.stderr)
            append_log(stamp, item_id, False, item_text)
            failures += 1
            continue
        print(f"[pushed] {item_id}")
        if item_id not in state["sentIds"]:
            state["sentIds"].append(item_id)
        append_log(stamp, item_id, True, item_text)
    state["sentIds"] = state["sentIds"][-200:]
    state["lastDay"] = day
    save_state(state)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
