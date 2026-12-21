#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""BTC 现价跌破 / 重新站上最高效主流矿机关机价 → Lark 阈值新闻。

只看最新快照里 BTC 机型中关机价最低的一台（效率最高那台），不逐台发。
现价取看板 btc_spot_daily.json（CoinGlass 日线）；读不到时退回 CoinGecko 现货价。
冷启动只记基线，不补发已经发生的跌破；之后跌破、重新站上都报。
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
SNAPSHOT_CANDIDATES = [
    HERE / "output" / "json" / "realtime_mining_shutdown_price_snapshot.json",
    Path("/root/dashboard/public/json/mining-shutdown-price/realtime_mining_shutdown_price_snapshot.json"),
    ROOT.parent / "data-dashboard" / "public" / "json" / "mining-shutdown-price" / "realtime_mining_shutdown_price_snapshot.json",
]
SPOT_CANDIDATES = [
    HERE / "output" / "json" / "btc_spot_daily.json",
    Path("/root/dashboard/public/json/btc-index/coinglass/btc_spot_daily.json"),
    ROOT.parent / "data-dashboard" / "public" / "json" / "btc-index" / "coinglass" / "btc_spot_daily.json",
]
STATE_PATH = HERE / "output" / "shutdown_price_lark.json"
LOG_PATH = HERE / "shutdown_price_flash.log"
PAGE = "https://data.wublock123.com/dashboard/mining_shutdown"
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT.parent / "data-dashboard" / ".env.live",
    ROOT / ".env",
]
TZ_CN = timezone(timedelta(hours=8))
FRESH_DAYS = 3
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
    empty = {"sentIds": [], "below": None, "lastDay": None}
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
        "below": doc.get("below") if isinstance(doc.get("below"), bool) else None,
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


REMOTE_SNAPSHOT = (
    "https://data.wublock123.com/json/mining-shutdown-price/"
    "realtime_mining_shutdown_price_snapshot.json"
)
REMOTE_SPOT = "https://data.wublock123.com/json/btc-index/coinglass/btc_spot_daily.json"


def fetch_json(url: str) -> Any | None:
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "shutdown-price-flash/1.0"})
        with urllib.request.urlopen(req, timeout=60) as resp:
            return json.loads(resp.read().decode("utf-8"))
    except (OSError, urllib.error.URLError, json.JSONDecodeError) as exc:
        print(f"[shutdown] 线上读取失败 {url}: {exc}", file=sys.stderr)
        return None


def load_snapshot() -> dict[str, Any]:
    for path in SNAPSHOT_CANDIDATES:
        if not path.is_file():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        if isinstance(doc, dict) and isinstance(doc.get("data"), list):
            print(f"[shutdown] snapshot={path} generated_at={doc.get('generated_at')}")
            if snapshot_fresh(doc):
                return doc
            print("[shutdown] 本地快照过旧，改读线上")
            remote = fetch_json(REMOTE_SNAPSHOT)
            if isinstance(remote, dict) and isinstance(remote.get("data"), list):
                return remote
            return doc
    remote = fetch_json(REMOTE_SNAPSHOT)
    if isinstance(remote, dict) and isinstance(remote.get("data"), list):
        print(f"[shutdown] snapshot=remote generated_at={remote.get('generated_at')}")
        return remote
    raise FileNotFoundError("找不到 realtime_mining_shutdown_price_snapshot.json")


def snapshot_fresh(doc: dict[str, Any]) -> bool:
    stamp = str(doc.get("generated_at") or "")
    if len(stamp) < 10:
        return False
    try:
        day = datetime.strptime(stamp[:10], "%Y-%m-%d").date()
    except ValueError:
        return False
    return (datetime.now(timezone.utc).date() - day).days <= FRESH_DAYS


def cheapest_btc(doc: dict[str, Any]) -> dict[str, Any] | None:
    rows = [
        r
        for r in doc.get("data") or []
        if isinstance(r, dict)
        and str(r.get("coin") or "").upper() == "BTC"
        and isinstance(r.get("shutdownPriceUsd"), (int, float))
        and float(r["shutdownPriceUsd"]) > 0
    ]
    if not rows:
        return None
    return min(rows, key=lambda r: float(r["shutdownPriceUsd"]))


def load_spot_from_json() -> tuple[str, float] | None:
    for path in SPOT_CANDIDATES:
        if not path.is_file():
            continue
        doc = json.loads(path.read_text(encoding="utf-8"))
        rows = doc.get("data") if isinstance(doc, dict) else None
        if not isinstance(rows, list) or not rows:
            continue
        clean = [
            r
            for r in rows
            if isinstance(r, dict)
            and isinstance(r.get("date"), str)
            and isinstance(r.get("price"), (int, float))
        ]
        if not clean:
            continue
        clean.sort(key=lambda r: str(r["date"]))
        last = clean[-1]
        if not fresh(str(last["date"])):
            print(f"[shutdown] 本地现价 {last['date']} 过旧，改读线上")
            remote = spot_from_doc(fetch_json(REMOTE_SPOT))
            if remote:
                return remote
        print(f"[shutdown] spot={path} {last['date']}")
        return str(last["date"]), float(last["price"])
    remote = spot_from_doc(fetch_json(REMOTE_SPOT))
    if remote:
        print(f"[shutdown] spot=remote {remote[0]}")
        return remote
    return None


def spot_from_doc(doc: Any) -> tuple[str, float] | None:
    rows = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        return None
    clean = [
        r
        for r in rows
        if isinstance(r, dict)
        and isinstance(r.get("date"), str)
        and isinstance(r.get("price"), (int, float))
    ]
    if not clean:
        return None
    clean.sort(key=lambda r: str(r["date"]))
    last = clean[-1]
    return str(last["date"]), float(last["price"])


def fetch_spot_live() -> tuple[str, float] | None:
    url = "https://api.coingecko.com/api/v3/simple/price?ids=bitcoin&vs_currencies=usd"
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "shutdown-price-flash/1.0"})
        with urllib.request.urlopen(req, timeout=30) as resp:
            doc = json.loads(resp.read().decode("utf-8"))
        price = float(doc["bitcoin"]["usd"])
    except (OSError, urllib.error.URLError, KeyError, TypeError, ValueError, json.JSONDecodeError) as exc:
        print(f"[shutdown] 现货价读取失败: {exc}", file=sys.stderr)
        return None
    return datetime.now(TZ_CN).strftime("%Y-%m-%d"), price


def cn_day(day: str) -> str:
    y, m, d = day.split("-")
    return f"{int(y)} 年 {int(m)} 月 {int(d)} 日"


def usd(value: float) -> str:
    return f"{value:,.0f} 美元"


def fresh(day: str) -> bool:
    d = datetime.strptime(day, "%Y-%m-%d").date()
    return (datetime.now(timezone.utc).date() - d).days <= FRESH_DAYS


def build_text(
    *,
    below: bool,
    day: str,
    price: float,
    shutdown: float,
    model: str,
    efficiency: float | None,
) -> str:
    if below:
        head = (
            f"据吴说数据中心统计，截至 {cn_day(day)}，比特币现价约 {usd(price)}，"
            f"已跌破当前主流机型中关机价最低的一台——{model} 的约 {usd(shutdown)}。"
        )
    else:
        head = (
            f"据吴说数据中心统计，截至 {cn_day(day)}，比特币现价约 {usd(price)}，"
            f"重新站上当前主流机型中关机价最低的一台——{model} 的约 {usd(shutdown)}。"
        )
    eff = f"该机型能效约 {efficiency:g} W/TH。" if isinstance(efficiency, (int, float)) and efficiency > 0 else ""
    return (
        f"{THRESHOLD_MARK}\n{head}{eff}"
        f"口径为 Bitmain 实时矿机收益快照，电价按 5 美分/度，只取 BTC 机型中关机价最低的一台，"
        f"不逐台罗列。\n{PAGE}"
    )


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--force", action="store_true")
    args = parser.parse_args()
    try:
        doc = load_snapshot()
    except (OSError, json.JSONDecodeError, FileNotFoundError) as exc:
        print(f"[ERROR] {exc}", file=sys.stderr)
        return 1
    row = cheapest_btc(doc)
    if not row:
        print("[shutdown] 快照里没有 BTC 机型关机价")
        return 0
    if not snapshot_fresh(doc):
        print(f"[skip] 关机价快照 {doc.get('generated_at')} 过旧，先等 misc 刷新")
        return 0
    spot = load_spot_from_json() or fetch_spot_live()
    if not spot:
        print("[shutdown] 没有现价，跳过", file=sys.stderr)
        return 1
    day, price = spot
    if not fresh(day):
        print(f"[skip] 现价日 {day} 过旧")
        return 0
    shutdown = float(row["shutdownPriceUsd"])
    model = str(row.get("minerModel") or "未知机型")
    efficiency = row.get("energyEfficiencyRatio")
    below = price < shutdown
    print(
        f"[shutdown] day={day} price={price:,.0f} shutdown={shutdown:,.0f} "
        f"model={model} below={below}"
    )
    state = load_state()
    cold = state.get("below") is None
    fire = (not cold) and state.get("below") != below
    direction = "below" if below else "above"
    msg_id = f"btc-shutdown-{direction}-{day}"
    text = build_text(
        below=below,
        day=day,
        price=price,
        shutdown=shutdown,
        model=model,
        efficiency=efficiency if isinstance(efficiency, (int, float)) else None,
    )
    print("---")
    print(f"id={msg_id} cold={cold} fire={fire} already={msg_id in state['sentIds']}")
    print(as_news(text))
    if not args.push:
        print("\n[dry-run] 未推送")
        return 0
    if not fire and not args.force:
        state["below"] = below
        state["lastDay"] = day
        save_state(state)
        print("[skip] 穿越状态未变")
        return 0
    env = load_env()
    webhook = (env.get("LARK_ALERT_WEBHOOK") or "").strip()
    secret = (env.get("LARK_ALERT_SECRET") or "").strip() or None
    if not webhook:
        print("[ERROR] 未配置 LARK_ALERT_WEBHOOK", file=sys.stderr)
        return 2
    if msg_id in state["sentIds"] and not args.force:
        print(f"[skip] already {msg_id}")
        state["below"] = below
        state["lastDay"] = day
        save_state(state)
        return 0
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
    state["sentIds"] = state["sentIds"][-120:]
    state["below"] = below
    state["lastDay"] = day
    save_state(state)
    append_log(stamp, msg_id, True, text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
