# -*- coding: utf-8 -*-
"""代币化美国国债发行平台份额 → 最新新闻。

主数：rwa.xyz 公开页「全部 / 平台」。
同专题旁证：Ethereum 合计与分网络、CoinGecko 产品样本、BNB Chain 全口径 RWA、
以太坊货基 BENJI/BUIDL。旁证缺文件时只写平台份额。
同一天只发最新一份，不回扫。正文是可直接发稿的新闻。

用法：
  python flash.py
  python flash.py --push
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import json
import os
import re
import time
import urllib.error
import urllib.request
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
import sys
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
from _rwa_page import fetch_html as fetch_rwa_html, table_rows  # noqa: E402
OUT_PATH = HERE / "output" / "json" / "treasury_platforms.json"
STATE_PATH = HERE / "output" / "treasury_platforms_lark.json"
PAGE_URL = "https://app.rwa.xyz/treasuries"
NEWS_URL = "https://data.wublock123.com/dashboard/lark-feeds/eth-tokenized-treasuries"
PUBLIC_JSON = Path("/root/dashboard/public/json")
ENV_CANDIDATES = [
    Path("/root/dashboard/.env.live"),
    ROOT.parent / "data-dashboard" / ".env.live",
    ROOT / ".env",
]
TZ_CN = timezone(timedelta(hours=8))
TOP_N = 8
COMPANION = {
    "eth": {
        "paths": [
            HERE.parent / "eth-tokenized-treasuries" / "output" / "json" / "eth_tokenized_treasuries.json",
            PUBLIC_JSON / "eth-tokenized-treasuries" / "eth_tokenized_treasuries.json",
        ],
        "url": "https://data.wublock123.com/json/eth-tokenized-treasuries/eth_tokenized_treasuries.json",
    },
    "products": {
        "paths": [
            HERE.parent / "tokenized-treasury-products" / "output" / "json" / "tokenized_treasury_products.json",
            PUBLIC_JSON / "tokenized-treasury-products" / "tokenized_treasury_products.json",
        ],
        "url": "https://data.wublock123.com/json/tokenized-treasury-products/tokenized_treasury_products.json",
    },
    "bnb": {
        "paths": [
            HERE.parent / "bnb-chain-rwa" / "output" / "json" / "bnb_chain_rwa.json",
            PUBLIC_JSON / "bnb-chain-rwa" / "bnb_chain_rwa.json",
        ],
        "url": "https://data.wublock123.com/json/bnb-chain-rwa/bnb_chain_rwa.json",
    },
    "mmf": {
        "paths": [
            HERE.parent / "eth-mmf" / "output" / "json" / "eth_mmf.json",
            PUBLIC_JSON / "eth-mmf" / "eth_mmf.json",
        ],
        "url": "https://data.wublock123.com/json/eth-mmf/eth_mmf.json",
    },
}


def _ensure_lark_copy() -> None:
    folder = Path(__file__).resolve().parent
    while folder != folder.parent and not (folder / "lark_copy.py").is_file():
        folder = folder.parent
    if str(folder) not in __import__("sys").path:
        __import__("sys").path.insert(0, str(folder))


_ensure_lark_copy()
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


def fetch_rows() -> list[dict[str, Any]]:
    rows = table_rows(fetch_rwa_html(PAGE_URL), "platforms")
    out: list[dict[str, Any]] = []
    for row in rows:
        group = row.get("group") or {}
        name = str(group.get("name") or "").strip()
        value = row.get("value")
        if isinstance(value, dict):
            value = value.get("val")
        if not name or not isinstance(value, (int, float)):
            continue
        out.append({
            "name": name,
            "value_usd": round(float(value), 2),
            "share_pct": None,
        })
    total = sum(item["value_usd"] for item in out)
    if total <= 0 or len(out) < 4:
        raise RuntimeError("平台份额不足")
    for item in out:
        item["share_pct"] = round(item["value_usd"] / total * 100, 2)
    out.sort(key=lambda item: -item["value_usd"])
    return out


def save_doc(rows: list[dict[str, Any]]) -> dict[str, Any]:
    now = datetime.now(timezone.utc)
    doc = {
        "updated_at": now.strftime("%Y-%m-%dT%H:%M:%SZ"),
        "day": datetime.now(TZ_CN).strftime("%Y-%m-%d"),
        "source": "rwa.xyz",
        "source_url": PAGE_URL,
        "total_usd": round(sum(item["value_usd"] for item in rows), 2),
        "rows": rows,
    }
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT_PATH.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OUT_PATH)
    return doc


def yi(n: float) -> str:
    a = abs(float(n)) / 1e8
    if a >= 10:
        return f"{a:.1f} 亿美元"
    return f"{a:.2f} 亿美元"


def cn_day(day: str) -> str:
    parts = str(day)[:10].split("-")
    if len(parts) != 3:
        return str(day)
    y, m, d = parts
    return f"{int(y)} 年 {int(m)} 月 {int(d)} 日"


def load_json(spec: dict[str, Any]) -> dict[str, Any] | None:
    url = str(spec.get("url") or "").strip()
    if url:
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "application/json"})
            with urllib.request.urlopen(req, timeout=25) as resp:
                doc = json.loads(resp.read().decode("utf-8", "replace"))
            if isinstance(doc, dict):
                return doc
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError):
            pass
    for path in spec.get("paths") or []:
        if not isinstance(path, Path) or not path.is_file():
            continue
        try:
            doc = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            continue
        if isinstance(doc, dict):
            return doc
    return None


def short_name(name: str) -> str:
    text = str(name or "").strip()
    aliases = {
        "Franklin Templeton Benji Investments": "Franklin Templeton Benji",
        "Kinexys Digital Assets": "Kinexys",
        "OpenEden Digital": "OpenEden",
        "Galaxy Digital": "Galaxy",
    }
    return aliases.get(text, text)


def companion_bits() -> list[str]:
    out: list[str] = []
    eth = load_json(COMPANION["eth"])
    if eth:
        latest = eth.get("latest") if isinstance(eth.get("latest"), dict) else None
        usd = latest.get("usd") if latest else None
        if isinstance(usd, (int, float)) and usd > 0:
            bit = f"Ethereum 网络代币化美债合计约 {yi(usd)}"
            peak = latest.get("peak_usd") if latest else None
            peak_day = str((latest or {}).get("peak_day") or "")[:10]
            if isinstance(peak, (int, float)) and peak > usd and peak_day:
                bit += f"，较 {cn_day(peak_day)} 峰值约 {yi(peak)}回落约 {abs(usd / peak - 1.0) * 100:.0f}%"
            nets = eth.get("networks") if isinstance(eth.get("networks"), list) else []
            net_bits: list[str] = []
            for row in nets[:4]:
                if not isinstance(row, dict):
                    continue
                name = str(row.get("name") or "").strip()
                value = row.get("usd")
                if name and isinstance(value, (int, float)) and value > 0:
                    net_bits.append(f"{name} 约 {yi(value)}")
            if net_bits:
                bit += "；按网络看，" + "、".join(net_bits)
            out.append(bit + "。")

    products = load_json(COMPANION["products"])
    if products:
        latest = products.get("latest") if isinstance(products.get("latest"), dict) else {}
        total = latest.get("total_usd")
        top = latest.get("products") if isinstance(latest.get("products"), list) else []
        if isinstance(total, (int, float)) and total > 0 and top:
            bits: list[str] = []
            for row in top[:3]:
                if not isinstance(row, dict):
                    continue
                symbol = str(row.get("symbol") or "").upper()
                mcap = row.get("market_cap_usd")
                if symbol and isinstance(mcap, (int, float)) and mcap > 0:
                    bits.append(f"{symbol} 约 {yi(mcap)}")
            if bits:
                out.append(
                    f"CoinGecko「tokenized-treasuries」样本合计约 {yi(total)}，"
                    f"产品居前的为 " + "、".join(bits) + "；样本可能缺部分发行方，常低于 rwa.xyz 全市场合计。"
                )

    mmf = load_json(COMPANION["mmf"])
    if mmf and isinstance(mmf.get("funds"), list):
        by_ticker: dict[str, dict[str, Any]] = {}
        for row in mmf["funds"]:
            if isinstance(row, dict) and row.get("ticker"):
                by_ticker[str(row["ticker"]).upper()] = row
        benji = by_ticker.get("BENJI")
        buidl = by_ticker.get("BUIDL")
        wtgxx = by_ticker.get("WTGXX")
        if benji and buidl and isinstance(benji.get("eth_usd"), (int, float)) and isinstance(buidl.get("eth_usd"), (int, float)):
            bit = (
                f"以太坊代币化货基对照里，BlackRock BUIDL 链上市值约 {yi(float(buidl['eth_usd']))}，"
                f"仍高于 Franklin Templeton BENJI 的约 {yi(float(benji['eth_usd']))}"
            )
            if wtgxx and isinstance(wtgxx.get("eth_usd"), (int, float)) and float(wtgxx["eth_usd"]) > float(buidl["eth_usd"]):
                bit += f"；同页样本中 WisdomTree WTGXX 约 {yi(float(wtgxx['eth_usd']))}，更大"
            out.append(bit + "。")

    bnb = load_json(COMPANION["bnb"])
    if bnb:
        latest = bnb.get("latest") if isinstance(bnb.get("latest"), dict) else None
        usd = latest.get("usd") if latest else None
        if isinstance(usd, (int, float)) and usd > 0:
            out.append(
                f"BNB Chain 全口径 RWA 合计约 {yi(usd)}，范围大于代币化美债，"
                f"与上列美债分网络数不可直接相加。"
            )
    return out


def build_news(doc: dict[str, Any]) -> str:
    rows = doc["rows"][:TOP_N]
    bits = [f"{short_name(row['name'])}（{row['share_pct']:.1f}%）" for row in rows]
    top4 = sum(float(row["share_pct"]) for row in doc["rows"][:4])
    total = doc.get("total_usd")
    lead = (
        f"吴说获悉，据吴说数据中心统计，截至 {cn_day(str(doc['day']))}，"
        f"代币化美国国债按发行平台计，全市场合计约 {yi(float(total))}，"
        f"份额居前的为：" + "、".join(bits) + f"。前四家合计约 {top4:.1f}%。"
        if isinstance(total, (int, float)) and total > 0
        else (
            f"吴说获悉，据吴说数据中心统计，截至 {cn_day(str(doc['day']))}，"
            f"代币化美国国债按发行平台计，份额居前的为："
            + "、".join(bits)
            + f"。前四家合计约 {top4:.1f}%。"
        )
    )
    extras = companion_bits()
    body = lead + ("".join(extras) if extras else "")
    return f"{body}\n{NEWS_URL}"


def gen_sign(secret: str, timestamp: str) -> str:
    digest = hmac.new(f"{timestamp}\n{secret}".encode(), b"", hashlib.sha256).digest()
    return base64.b64encode(digest).decode("utf-8")


def send_lark(webhook: str, secret: str | None, text: str) -> None:
    payload: dict[str, Any] = {"msg_type": "text", "content": {"text": text}}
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
    if body and str(json.loads(body).get("code", "0")) != "0":
        raise RuntimeError(body)


def load_state() -> dict[str, Any]:
    if not STATE_PATH.is_file():
        return {"sentIds": []}
    try:
        doc = json.loads(STATE_PATH.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {"sentIds": []}
    ids = doc.get("sentIds") if isinstance(doc, dict) else None
    return {"sentIds": [item for item in ids if isinstance(item, str)] if isinstance(ids, list) else []}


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
    args = parser.parse_args()
    try:
        rows = fetch_rows()
    except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError, OSError, KeyError) as exc:
        print(f"[ERROR] {exc}")
        return 1
    doc = save_doc(rows)
    text = as_news(build_news(doc))
    msg_id = f"treasury-platforms-{doc['day']}"
    print(f"[treasury] day={doc['day']} n={len(rows)} top={rows[0]['name']} {rows[0]['share_pct']}%")
    print("---")
    print(text)
    if not args.push:
        print("\n[dry-run] 未推送")
        return 0
    env = load_env()
    webhook = (env.get("LARK_ALERT_WEBHOOK") or "").strip()
    secret = (env.get("LARK_ALERT_SECRET") or "").strip() or None
    if not webhook:
        print("[ERROR] 未配置 LARK_ALERT_WEBHOOK")
        return 2
    state = load_state()
    if msg_id in state["sentIds"] and not args.force:
        print(f"[skip] already {msg_id}")
        return 0
    try:
        send_lark(webhook, secret, text)
    except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError, OSError) as exc:
        print(f"[ERROR] Lark 失败: {exc}")
        return 1
    print(f"[pushed] {msg_id}")
    if msg_id not in state["sentIds"]:
        state["sentIds"].append(msg_id)
    state["sentIds"] = state["sentIds"][-60:]
    save_state(state)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
