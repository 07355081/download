# -*- coding: utf-8 -*-
"""Deribit 周到期（最近一个周五到期）的 BTC、ETH 期权 → Lark。

- 最新快照：【实时日常报告】，写最近一个周五到期的期权，不是周一到周四的小到期
- 若网页那条同一天已经发出，不再发第二条日常
- 周到期占该币持仓首次达到 15%，或该币全部持仓较前一日增减达到 20%：【历史阈值警报】
- 全部持仓或周到期占比创历史新高：同一条再加【特殊警报】
- 全部到期合计 PCR 穿过 1：单独一条【历史阈值警报】
- 只看最新一天，不回扫旧日期，不补推历史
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
    HERE / "output" / "json" / "options_expiry.json",
    Path("/root/dashboard/public/json/options-expiry/options_expiry.json"),
]
STATE_PATH = HERE / "output" / "options_expiry_lark.json"
LOG_PATH = HERE / "options_expiry_flash.log"
PAGE_STATE = Path("/root/dashboard/data/options-delivery-lark.json")
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT / ".env",
]
TZ_CN = timezone(timedelta(hours=8))
DASHBOARD_URL = "https://data.wublock123.com/dashboard/options"
MIN_PRIOR = 30
SHARE_THRESHOLD = 0.15
MOVE_THRESHOLD = 0.20
WEEK_KEYS = {"btc": "btc_week", "eth": "eth_week"}


def _ensure_lark_copy() -> None:
    import sys as _sys
    from pathlib import Path as _Path
    folder = _Path(__file__).resolve().parent
    while folder != folder.parent and not (folder / "lark_copy.py").is_file():
        folder = folder.parent
    if str(folder) not in _sys.path:
        _sys.path.insert(0, str(folder))


_ensure_lark_copy()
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


def load_doc(explicit: str) -> tuple[Path, dict[str, Any]]:
    paths = [Path(explicit)] if explicit else JSON_CANDIDATES
    for path in paths:
        if path.is_file():
            doc = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(doc, dict) and isinstance(doc.get("history"), list):
                return path, doc
    raise FileNotFoundError("找不到 options_expiry.json")


def cn_day(day: str) -> str:
    year, month, date = day.split("-")
    return f"{year} 年 {int(month)} 月 {int(date)} 日"


def contracts(n: float) -> str:
    if abs(n) >= 10000:
        return f"{n / 10000:.2f} 万张"
    return f"{n:,.0f} 张"


def notional(n: int) -> str:
    if abs(n) >= 100_000_000:
        return f"{n / 1e8:.2f} 亿美元"
    if abs(n) >= 10_000:
        return f"{n / 1e4:.0f} 万美元"
    return f"{n:,} 美元"


def pct(n: float) -> str:
    return f"{n * 100:.1f}%"


def move_text(cur: float, prev: float) -> str:
    if prev == 0:
        return "无法比较"
    change = (cur - prev) / prev
    direction = "上升" if change > 0 else "下降" if change < 0 else "持平"
    return f"{direction} {abs(change) * 100:.1f}%"


def week_row(row: dict[str, Any], asset: str) -> dict[str, Any] | None:
    """取周到期那一行；老快照没有这个字段时退回最近到期。"""
    value = row.get(WEEK_KEYS[asset])
    return value if isinstance(value, dict) else None


def leg(name: str, row: dict[str, Any], prev: dict[str, Any] | None) -> str:
    pcr = row.get("pcr")
    pcr_text = "看涨仓位为 0，未计算 Put/Call Ratio" if pcr is None else f"Put/Call Ratio {float(pcr):.2f}"
    pain = row.get("max_pain")
    pain_text = "最大痛点暂缺" if not pain else f"最大痛点 {int(pain):,} 美元"
    share = row.get("share")
    share_text = "占持仓比例暂缺" if share is None else f"约占 Deribit {name} 期权持仓 {pct(float(share))}"
    oi = ""
    if prev is not None:
        oi = f"全部持仓较前一日{move_text(float(row['total_contracts']), float(prev['total_contracts']))}。"
    return (
        f"{cn_day(str(row['expiry']))}到期的 {name} 周到期期权未平仓 {contracts(float(row['contracts']))}，"
        f"{pcr_text}，{pain_text}，名义价值约 {notional(int(row['notional']))}，{share_text}。{oi}"
    )


def core(row: dict[str, Any], prev: dict[str, Any] | None) -> str:
    btc_prev = None if prev is None else week_row(prev, "btc")
    eth_prev = None if prev is None else week_row(prev, "eth")
    btc = week_row(row, "btc") or row["btc"]
    eth = week_row(row, "eth") or row["eth"]
    return (
        f"据吴说数据中心统计，截至 {cn_day(str(row['time']))}，"
        f"{leg('BTC', btc, btc_prev)}"
        f"{leg('ETH', eth, eth_prev)}"
        f"口径为最近一个周五到期的周到期合约。"
        f"\n{DASHBOARD_URL}"
    )


def prior_rows(rows: list[dict[str, Any]], day: str) -> list[dict[str, Any]]:
    return [row for row in rows if str(row.get("time")) < day]


def is_new_high(rows: list[dict[str, Any]], day: str, asset: str, field: str) -> tuple[bool, str | None]:
    """周到期口径下，该币全部持仓或周到期占比是否创序列新高。返回 (是否新高, 到期日)。"""
    prior = prior_rows(rows, day)
    if len(prior) < MIN_PRIOR:
        return False, None
    values = []
    for row in prior:
        asset_row = week_row(row, asset)
        if isinstance(asset_row, dict) and isinstance(asset_row.get(field), (int, float)):
            values.append(float(asset_row[field]))
    current = week_row(rows[-1], asset) if rows else None
    if not isinstance(current, dict) or not isinstance(current.get(field), (int, float)):
        return False, None
    if len(values) < MIN_PRIOR:
        return False, None
    return float(current[field]) > max(values), str(current.get("expiry") or "") or None


def share_cross(row: dict[str, Any], asset: str) -> dict[str, Any] | None:
    """周到期占持仓首次达到 15%。同一个周五到期只报一次。"""
    week = week_row(row, asset)
    if not isinstance(week, dict):
        return None
    share = week.get("share")
    if not isinstance(share, (int, float)) or float(share) < SHARE_THRESHOLD:
        return None
    return {
        "asset": asset,
        "expiry": str(week.get("expiry")),
        "share": float(share),
        "contracts": week.get("contracts"),
        "day": str(row.get("time")),
    }


def share_hit(row: dict[str, Any]) -> bool:
    for asset in ("btc", "eth"):
        if share_cross(row, asset):
            return True
    return False


def move_hit(row: dict[str, Any], prev: dict[str, Any] | None) -> bool:
    if prev is None:
        return False
    for asset in ("btc", "eth"):
        cur = week_row(row, asset)
        old = week_row(prev, asset)
        if not isinstance(cur, dict) or not isinstance(old, dict):
            continue
        before = float(old.get("total_contracts") or 0)
        after = float(cur.get("total_contracts") or 0)
        if before > 0 and abs(after - before) / before >= MOVE_THRESHOLD:
            return True
    return False


PCR_LEVEL = 1.0
PCR_BUFFER = 0.03
ASSET_NAMES = {"btc": "BTC", "eth": "ETH"}


def detect_total_pcr(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """全部到期合计 PCR 穿过 1。周到期 PCR 噪声大，这里不用它。"""
    if len(rows) < 2:
        return []
    cur, prev = rows[-1], rows[-2]
    out: list[dict[str, Any]] = []
    for asset in ("btc", "eth"):
        cur_row = week_row(cur, asset) or cur.get(asset)
        prev_row = week_row(prev, asset) or prev.get(asset)
        if not isinstance(cur_row, dict) or not isinstance(prev_row, dict):
            continue
        now = cur_row.get("total_pcr")
        before = prev_row.get("total_pcr")
        if not isinstance(now, (int, float)) or not isinstance(before, (int, float)):
            continue
        now_f, before_f = float(now), float(before)
        if (before_f - PCR_LEVEL) * (now_f - PCR_LEVEL) >= 0:
            continue
        if abs(now_f - PCR_LEVEL) < PCR_BUFFER:
            continue
        out.append(
            {
                "asset": asset,
                "now": now_f,
                "before": before_f,
                "dir": "up" if now_f > PCR_LEVEL else "down",
                "call": cur_row.get("total_call"),
                "put": cur_row.get("total_put"),
                "day": str(cur.get("time")),
            }
        )
    return out


def pcr_text(event: dict[str, Any]) -> str:
    name = ASSET_NAMES.get(str(event["asset"]), str(event["asset"]).upper())
    now = float(event["now"])
    before = float(event["before"])
    call = event.get("call")
    put = event.get("put")
    verb = "上穿" if event["dir"] == "up" else "跌破"
    legs = ""
    if isinstance(call, (int, float)) and isinstance(put, (int, float)):
        legs = f"全部到期看跌约 {contracts(float(put))}、看涨约 {contracts(float(call))}。"
    return (
        f"据吴说数据中心统计，截至 {cn_day(str(event['day']))}，"
        f"Deribit 上 {name} 期权全部到期合计 Put/Call Ratio 约 {now:.2f}，{verb} 1。"
        f"上一数据日约 {before:.2f}。{legs}"
        f"口径为全部到期日未平仓张数合计，不是某一个到期日；不是成交额加权。"
        f"\n{DASHBOARD_URL}"
    )


def shanghai_today() -> str:
    return datetime.now(TZ_CN).strftime("%Y-%m-%d")


def page_already_sent() -> bool:
    """网页那条日常稿按上海日期只发一次。同一天发过就不再发第二条日常。"""
    if not PAGE_STATE.is_file():
        return False
    try:
        doc = json.loads(PAGE_STATE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False
    ids = doc.get("sentIds") if isinstance(doc, dict) else []
    return isinstance(ids, list) and f"options-delivery-{shanghai_today()}" in ids


def gen_sign(secret: str, timestamp: str) -> str:
    digest = hmac.new(f"{timestamp}\n{secret}".encode("utf-8"), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def send_lark(webhook: str, secret: str | None, text: str) -> None:
    text = as_news(text)
    payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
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
        body = json.loads(resp.read().decode("utf-8"))
    if str(body.get("code", "0")) != "0":
        raise RuntimeError(body)


def load_state() -> dict[str, Any]:
    empty = {"sentIds": [], "lastDay": None, "shareReported": [], "weeklySince": None}
    if not STATE_PATH.is_file():
        return empty
    try:
        doc = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return empty
    if not isinstance(doc, dict):
        return empty
    ids = doc.get("sentIds")
    shares = doc.get("shareReported")
    return {
        "sentIds": [str(x) for x in ids] if isinstance(ids, list) else [],
        "lastDay": doc.get("lastDay") if isinstance(doc.get("lastDay"), str) else None,
        "shareReported": [str(x) for x in shares] if isinstance(shares, list) else [],
        "weeklySince": doc.get("weeklySince") if isinstance(doc.get("weeklySince"), str) else None,
    }


def save_state(state: dict[str, Any]) -> None:
    STATE_PATH.parent.mkdir(parents=True, exist_ok=True)
    state["updatedAt"] = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
    tmp = STATE_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(state, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(STATE_PATH)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--push", action="store_true")
    parser.add_argument("--force", action="store_true")
    parser.add_argument("--json", default="")
    parser.add_argument("--skip-daily", action="store_true", help="日常稿交给网页路由时用，只发阈值")
    args = parser.parse_args()
    try:
        path, doc = load_doc(args.json)
        rows = [r for r in doc["history"] if isinstance(r, dict) and r.get("time")]
        rows.sort(key=lambda r: str(r["time"]))
        if not rows:
            raise RuntimeError("没有快照")
        row = rows[-1]
        prev = rows[-2] if len(rows) > 1 else None
    except (OSError, json.JSONDecodeError, FileNotFoundError, RuntimeError, ValueError) as exc:
        print(f"[ERROR] 读数失败: {exc}", file=sys.stderr)
        return 1

    day = str(row["time"])
    age = (datetime.now(timezone.utc).date() - datetime.strptime(day, "%Y-%m-%d").date()).days
    print(f"[options-expiry] json={path} as_of={day} age={age}d")
    if age > 1:
        print("[ERROR] 最新期权快照超过 1 天，不发", file=sys.stderr)
        return 1

    missing = [name for name, key in WEEK_KEYS.items() if not isinstance(row.get(key), dict)]
    if missing:
        print(f"[ERROR] 快照没有周到期字段 {missing}，先跑 download.py", file=sys.stderr)
        return 1

    body = core(row, prev)
    state = load_state()
    first_week = state.get("weeklySince") is None

    briefs: list[tuple[str, str, str]] = []
    reported = list(state.get("shareReported") or [])
    # 同一个周五到期的一周里，新高只报一次；否则这一周每天都会说「再创新高」
    record_hits: list[str] = []
    for asset in ("btc", "eth"):
        for field in ("total_contracts", "share"):
            hit, expiry = is_new_high(rows, day, asset, field)
            if not hit or not expiry:
                continue
            key = f"high|{asset.upper()}|{expiry}"
            if key in reported:
                continue
            reported.append(key)
            record_hits.append(key)
    record = bool(record_hits) and not first_week
    if record_hits and first_week:
        print(f"[options-expiry] 首次按周到期计算，新高只记基线 {record_hits}")

    if move_hit(row, prev) or record:
        mark = "【历史阈值警报】"
        text = "周到期占比或全部持仓变动，超过了日常波动。" + body
        if record:
            mark = "【历史阈值警报】\n【特殊警报】"
            text = "这是周到期口径下的历史高点，不是日常新闻。" + text
        briefs.append(("threshold", f"options-expiry-threshold-{shanghai_today()}", f"{mark}\n{text}"))
    for asset in ("btc", "eth"):
        event = share_cross(row, asset)
        if not event:
            continue
        key = f"share|{event['asset'].upper()}|{event['expiry']}"
        if key in reported:
            continue
        reported.append(key)
        if first_week:
            print(f"[options-expiry] 首次按周到期计算，只记基线 {key}")
            continue
        # 同一天若已按「占比创新高」发过同一条到期，不再重复一条占比过 15%
        if f"high|{event['asset'].upper()}|{event['expiry']}" in record_hits:
            print(f"[options-expiry] 已按新高发出，跳过占比条 {key}")
            continue
        name = ASSET_NAMES[event["asset"]]
        share_text = (
            f"据吴说数据中心统计，截至 {cn_day(event['day'])}，"
            f"{cn_day(event['expiry'])}到期的 {name} 周到期期权未平仓 {contracts(float(event['contracts'] or 0))}，"
            f"约占 Deribit {name} 期权全部持仓 {pct(event['share'])}，首次超过 15%。"
            f"口径为最近一个周五到期的周到期合约。"
            f"\n{DASHBOARD_URL}"
        )
        briefs.append(("share", f"options-week-share-{event['asset']}-{event['expiry']}", f"【历史阈值警报】\n{share_text}"))

    if not state.get("lastDay"):
        print("[options-expiry] 首次运行，PCR 交叉只记基线")
    else:
        for event in detect_total_pcr(rows):
            msg_id = f"options-total-pcr-{event['asset']}-{event['dir']}-{day}"
            briefs.append(("pcr", msg_id, f"【历史阈值警报】\n{pcr_text(event)}"))
    if args.skip_daily:
        print("[options-expiry] --skip-daily：日常稿交给网页路由")
    elif not page_already_sent():
        briefs.append(("daily", f"options-expiry-daily-{shanghai_today()}", f"【实时日常报告】\n{body}"))
    else:
        print(f"[options-expiry] 网页日报已发过 {shanghai_today()}，跳过日常")

    for kind, msg_id, text in briefs:
        print("---")
        print(f"id={msg_id} kind={kind} already={msg_id in state['sentIds']}")
        print(text)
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
    sent_any = False
    for _kind, msg_id, text in briefs:
        if msg_id in state["sentIds"] and not args.force:
            print(f"skip {msg_id}")
            continue
        try:
            send_lark(webhook, secret, text)
        except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError) as exc:
            print(f"[ERROR] Lark 失败 {msg_id}: {exc}", file=sys.stderr)
            return 1
        print(f"  → Lark OK {msg_id}")
        state["sentIds"].append(msg_id)
        sent_any = True
        with LOG_PATH.open("a", encoding="utf-8") as handle:
            handle.write(f"=== {stamp} id={msg_id}\n{text}\n\n")
        time.sleep(0.4)
    if sent_any:
        state["sentIds"] = state["sentIds"][-80:]
    state["lastDay"] = day
    # 基线标记与已报的周到期，无论是否发出去都要落盘
    if state.get("weeklySince") is None:
        state["weeklySince"] = day
    state["shareReported"] = reported[-40:]
    save_state(state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
