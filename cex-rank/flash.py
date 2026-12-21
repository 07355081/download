#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CEX 日储备 / 日现货 / 日合约第一名易主 → Lark 阈值新闻。

读看板已有的 CoinGecko + DefiLlama 日序列。只看最新一日与前一日。
过滤：
- 排除 ALL 合计行
- Binance 与 OKX 当天都要有数
- 有效交易所少于 6 家不报
- 储备出现单日异常塌陷（第一名不到前一日一半）不报
冷启动只记基线，不回补已经发生的易主。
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
DASH_JSON_DIRS = [
    Path("/root/dashboard/public/json/cex-asset-vol"),
    ROOT.parent / "data-dashboard" / "public" / "json" / "cex-asset-vol",
]
STATE_PATH = HERE / "output" / "cex_rank_lark.json"
LOG_PATH = HERE / "flash.log"
BASE_URL = "https://data.wublock123.com/json/cex-asset-vol"
PAGE = "https://data.wublock123.com/dashboard/exchange_volume"
RESERVE_PAGE = "https://data.wublock123.com/dashboard/exchanges"
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT.parent / "data-dashboard" / ".env.live",
    ROOT / ".env",
]
TZ_CN = timezone(timedelta(hours=8))
FRESH_DAYS = 3
MIN_VENUES = 6
MUST_HAVE = ("Binance", "OKX")
THRESHOLD_MARK = "【历史阈值警报】"
SKIP_KEYS = {"date", "\ufeffdate", "ALL", "all"}

SPECS = (
    {
        "id": "reserve",
        "file": "cex_exchange_daily_assets_usd.json",
        "label": "储备",
        "page": RESERVE_PAGE,
        "note": "口径为 DefiLlama 交易所链上资产，按美元计。",
        "sanity": True,
    },
    {
        "id": "spot",
        "file": "cex_exchange_daily_spot_volume_usd.json",
        "label": "现货成交",
        "page": PAGE,
        "note": "口径为 CoinGecko 交易所现货成交，按美元计。",
        "sanity": False,
    },
    {
        "id": "futures",
        "file": "cex_exchange_daily_futures_volume_usd.json",
        "label": "合约成交",
        "page": PAGE,
        "note": "口径为 CoinGecko 交易所合约成交，按美元计。",
        "sanity": False,
    },
)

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
    empty = {"sentIds": [], "leaders": {}}
    if not STATE_PATH.is_file():
        return empty
    try:
        doc = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    if not isinstance(doc, dict):
        return empty
    ids = doc.get("sentIds")
    leaders = doc.get("leaders")
    return {
        "sentIds": [x for x in ids if isinstance(x, str)] if isinstance(ids, list) else [],
        "leaders": leaders if isinstance(leaders, dict) else {},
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


def fetch_remote(file_name: str) -> dict[str, Any]:
    req = urllib.request.Request(
        f"{BASE_URL}/{file_name}", headers={"User-Agent": "cex-rank-flash/1.0"}
    )
    with urllib.request.urlopen(req, timeout=90) as resp:
        return json.loads(resp.read().decode("utf-8"))


def rows_of(doc: Any) -> list[dict[str, Any]]:
    data = doc.get("data") if isinstance(doc, dict) else None
    rows = data.get("rows") if isinstance(data, dict) else None
    if not isinstance(rows, list):
        return []
    clean = [r for r in rows if isinstance(r, dict) and isinstance(r.get("date"), str)]
    clean.sort(key=lambda r: str(r["date"]))
    return clean


def load_rows(file_name: str) -> list[dict[str, Any]]:
    """优先本地镜像；本地最新日不新鲜时改读线上，避免拿旧副本排错名次。"""
    rows: list[dict[str, Any]] = []
    for folder in DASH_JSON_DIRS:
        local = folder / file_name
        if not local.is_file():
            continue
        try:
            rows = rows_of(json.loads(local.read_text(encoding="utf-8")))
        except (OSError, json.JSONDecodeError):
            rows = []
        if rows:
            break
    if rows and fresh(str(rows[-1]["date"])):
        return rows
    try:
        remote = rows_of(fetch_remote(file_name))
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        print(f"[WARN] {file_name} 线上读取失败，改用本地: {exc}", file=sys.stderr)
        return rows
    if remote and (not rows or str(remote[-1]["date"]) >= str(rows[-1]["date"])):
        return remote
    return rows

def venue_values(row: dict[str, Any]) -> dict[str, float]:
    out: dict[str, float] = {}
    for key, value in row.items():
        if key in SKIP_KEYS or not isinstance(value, (int, float)):
            continue
        if float(value) <= 0:
            continue
        out[str(key)] = float(value)
    return out


def cn_day(day: str) -> str:
    y, m, d = day.split("-")
    return f"{int(y)} 年 {int(m)} 月 {int(d)} 日"


def yi(usd: float) -> str:
    value = usd / 1e8
    if abs(value) >= 100:
        return f"{value:,.0f} 亿美元"
    if abs(value) >= 1:
        return f"{value:.2f} 亿美元"
    return f"{usd / 1e4:,.0f} 万美元"


def fresh(day: str) -> bool:
    d = datetime.strptime(day, "%Y-%m-%d").date()
    return (datetime.now(timezone.utc).date() - d).days <= FRESH_DAYS


def leader_of(row: dict[str, Any]) -> tuple[str, float] | None:
    values = venue_values(row)
    if len(values) < MIN_VENUES:
        return None
    for name in MUST_HAVE:
        if name not in values:
            return None
    name = max(values, key=lambda k: values[k])
    return name, values[name]


def detect(spec: dict[str, Any], rows: list[dict[str, Any]]) -> dict[str, Any] | None:
    if len(rows) < 2:
        return None
    cur, prev = rows[-1], rows[-2]
    if not fresh(str(cur["date"])):
        return None
    cur_leader = leader_of(cur)
    prev_leader = leader_of(prev)
    if not cur_leader or not prev_leader:
        return None
    if cur_leader[0] == prev_leader[0]:
        return None
    if spec.get("sanity") and cur_leader[1] < prev_leader[1] * 0.5:
        return None
    return {
        "cur": cur,
        "prev": prev,
        "leader": cur_leader[0],
        "value": cur_leader[1],
        "prev_leader": prev_leader[0],
        "prev_value": prev_leader[1],
        "venues": len(venue_values(cur)),
    }


def build_text(spec: dict[str, Any], event: dict[str, Any]) -> str:
    day = str(event["cur"]["date"])
    body = (
        f"据吴说数据中心统计，截至 {cn_day(day)}，"
        f"主要中心化交易所{spec['label']}第一名由 {event['prev_leader']} 变为 {event['leader']}。"
        f"{event['leader']} 当日约 {yi(event['value'])}，"
        f"上一日第一名 {event['prev_leader']} 约 {yi(event['prev_value'])}。"
        f"样本为当日有数的 {event['venues']} 家交易所。"
        f"{spec['note']}\n{spec['page']}"
    )
    return f"{THRESHOLD_MARK}\n{body}"


def collect_events(leaders: dict[str, Any]) -> list[tuple[str, str, str]]:
    """返回 [(spec_id, msg_id, text), ...]，同时更新 leaders 基线。"""
    events: list[tuple[str, str, str]] = []
    for spec in SPECS:
        try:
            rows = load_rows(spec["file"])
        except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
            print(f"[WARN] {spec['id']} 读数失败: {exc}", file=sys.stderr)
            continue
        if not rows:
            print(f"[WARN] {spec['id']} 无数据", file=sys.stderr)
            continue
        cur = rows[-1]
        current = leader_of(cur)
        if current is None:
            print(
                f"[cex-rank] {spec['id']} 当日有效所不足 {MIN_VENUES} 家或缺主所，跳过排名"
            )
        prev_name = leaders.get(spec["id"])
        if prev_name is None:
            if current:
                leaders[spec["id"]] = current[0]
            print(f"[cex-rank] {spec['id']} 冷启动基线 {leaders.get(spec['id'])}")
            continue
        event = detect(spec, rows)
        if event:
            msg_id = f"cex-rank-{spec['id']}-{event['leader'].lower()}-{event['cur']['date']}"
            events.append((spec["id"], msg_id, build_text(spec, event)))
            leaders[spec["id"]] = event["leader"]
        elif current:
            leaders[spec["id"]] = current[0]
    return events


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    state = load_state()
    events = collect_events(state["leaders"])
    print("---")
    print(f"events={len(events)} leaders={state['leaders']}")
    for _spec_id, msg_id, text in events:
        print("---")
        print(f"id={msg_id} already={msg_id in state['sentIds']}")
        print(as_news(text))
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
    for _spec_id, msg_id, text in events:
        if msg_id in state["sentIds"] and not args.force:
            print(f"[skip] already {msg_id}")
            continue
        try:
            send_lark(webhook, secret, text)
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"[ERROR] Lark 失败 {msg_id}: {exc}", file=sys.stderr)
            append_log(stamp, msg_id, False, text)
            failures += 1
            continue
        print(f"[pushed] {msg_id}")
        state["sentIds"].append(msg_id)
        append_log(stamp, msg_id, True, text)
    state["sentIds"] = state["sentIds"][-200:]
    save_state(state)
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
