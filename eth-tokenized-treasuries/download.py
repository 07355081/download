# -*- coding: utf-8 -*-
"""以太坊代币化美国国债合计市值（rwa.xyz 公开页，免费）。

日序列用公开图表同一条接口：按网络汇总的 Ethereum，按日可回溯。
当日点仍用 leagueTableTabs.all.networks 的 Ethereum 截面，图表通常滞后一天。
图表失败时退回「只追加当天」。同时写入各网络截面柱图。非 Token Terminal。
"""
from __future__ import annotations

import base64
import json
import re
import urllib.error
import urllib.parse
import urllib.request
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OUT = HERE / "output" / "json" / "eth_tokenized_treasuries.json"
PAGE = "https://app.rwa.xyz/treasuries"
TS_URL = "https://app.rwa.xyz/api/trpc/tokenTimeseries.queryTimeseries"
UA = "Mozilla/5.0"
ETH_QUERY = {
    "aggregate": {
        "groupBy": "network",
        "aggregateFunction": "sum",
        "interval": "day",
        "mode": "stock",
    },
    "filter": {
        "operator": "and",
        "filters": [
            {"field": "asset_class_id", "operator": "equals", "value": 27},
            {"field": "is_investable", "operator": "equals", "value": True},
            {"field": "measure_slug", "operator": "equals", "value": "bridged_token_value_dollar"},
            {"field": "tokenization_type_id", "operator": "equals", "value": 3},
        ],
    },
    "sort": {"direction": "asc", "field": "date"},
    "pagination": {"page": 1, "perPage": 40},
}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def fetch_html() -> str:
    req = urllib.request.Request(PAGE, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=45) as resp:
        return resp.read().decode("utf-8", "replace")


def cell_num(value: Any) -> float | None:
    if isinstance(value, dict):
        value = value.get("val")
    if isinstance(value, (int, float)) and value == value and value > 0:
        return float(value)
    return None


def parse_networks(html: str) -> tuple[dict[str, Any], list[dict[str, Any]]]:
    match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if not match:
        raise RuntimeError("页面没有 __NEXT_DATA__")
    props = json.loads(match.group(1))["props"]["pageProps"]
    tabs = (props.get("leagueTableTabs") or {}).get("all") or []
    eth: dict[str, Any] | None = None
    networks: list[dict[str, Any]] = []
    for tab in tabs:
        if not isinstance(tab, dict) or tab.get("key") != "networks":
            continue
        if tab.get("loginRequired"):
            continue
        for row in ((tab.get("data") or {}).get("rows") or []):
            if not isinstance(row, dict):
                continue
            name = str((row.get("group") or {}).get("name") or "").strip()
            usd = cell_num(row.get("value"))
            if not name or usd is None:
                continue
            item: dict[str, Any] = {"name": name, "usd": usd, "market_cap": usd}
            ago = cell_num(row.get("value_7d_ago"))
            if ago is not None:
                item["usd_7d_ago"] = ago
            chg = row.get("value_7d_change")
            if isinstance(chg, (int, float)):
                item["chg_7d_pct"] = float(chg) * 100.0
            share = row.get("market_share_pct")
            if isinstance(share, (int, float)):
                item["share_pct"] = float(share) * 100.0
            networks.append(item)
            if name == "Ethereum":
                eth = {
                    "usd": usd,
                    "usd_7d_ago": ago,
                    "chg_7d_pct": item.get("chg_7d_pct"),
                }
    if eth is None:
        raise RuntimeError("找不到 Ethereum 网络市值")
    networks.sort(key=lambda row: -float(row["usd"]))
    return eth, networks


# 公开图表 2026-11 起不再回 gzip。字母表和移位与页面里的 deobfuscate 一致。
_CHART_ALPHABET = "6omPD0QLlIeBh187spFrGv3OfMujbZH_kNqR-a5XiTczJ9x4EyYC2dWVwKnAtUSg"
_CHART_INDEX = {ord(ch): i for i, ch in enumerate(_CHART_ALPHABET)}
_CHART_MOD = len(_CHART_ALPHABET)
# 对内第 507 行：BNB Chain 这条美债日序列不拿去补首页全口径。这里也不选它。
_PEER_SKIP = {"Ethereum", "BNB Chain"}


def _chart_index(code: int) -> int:
    found = _CHART_INDEX.get(code, -1) if code < 128 else -1
    if found < 0:
        raise ValueError("图表载荷无法解码")
    return found


def _decode_chart_chunk(text: str, salt: int) -> bytes:
    if len(text) % 4 == 1:
        raise ValueError("图表载荷长度无效")
    out = bytearray(len(text) * 3 // 4)
    written = 0
    for start in range(0, len(text), 4):
        size = min(len(text) - start, 4)
        packed = 0
        for offset in range(size):
            pos = start + offset
            packed |= (_chart_index(ord(text[pos])) - (salt + 29 * pos) % _CHART_MOD + _CHART_MOD) % _CHART_MOD << (
                18 - 6 * offset
            )
        for offset in range(size - 1):
            out[written] = (packed >> (16 - 8 * offset)) & 255
            written += 1
    return bytes(out[:written])


def _deobfuscate_chart(data: str) -> dict[str, Any]:
    mark = len(data) % 14
    start = 16 + _chart_index(ord(data[mark])) % 32
    tail = 16 + _chart_index(ord(data[mark + 1])) % 32
    salt = _chart_index(ord(data[mark + 2]))
    end = len(data) - tail
    if end <= start:
        raise ValueError("图表载荷窗口无效")
    raw = _decode_chart_chunk(data[start:end], salt)
    text = zlib.decompress(raw, -15)[::-1].decode("utf-8")
    parsed = json.loads(text)
    if not isinstance(parsed, dict):
        raise ValueError("图表不是对象")
    return parsed


def decode_chart(data: str) -> dict[str, Any]:
    if "H4sI" in data:
        body = data[data.find("H4sI") :]
        eq = body.find("=")
        cut = body[: eq + 1] if eq >= 0 else body[: len(body) - (len(body) % 4)]
        raw = base64.b64decode(cut)
        text = zlib.decompress(raw[10:], -15).decode("utf-8")[::-1]
        parsed = json.loads(text[text.find("{") : text.rfind("}") + 1])
        if not isinstance(parsed, dict):
            raise ValueError("图表不是对象")
        return parsed
    return _deobfuscate_chart(data)


def _points(series: Any) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(series, list):
        return out
    for point in series:
        if not isinstance(point, (list, tuple)) or len(point) < 2:
            continue
        day = str(point[0])[:10]
        usd = point[1]
        if len(day) != 10 or not isinstance(usd, (int, float)) or usd <= 0:
            continue
        out.append({"time": day, "usd": float(usd), "value": float(usd), "source": "chart"})
    out.sort(key=lambda row: row["time"])
    return out


def fetch_chart() -> dict[str, Any]:
    """公开图表。同一次响应里有各网络的美债日序列，不需要密钥。"""
    url = TS_URL + "?input=" + urllib.parse.quote(json.dumps({"query": ETH_QUERY}, separators=(",", ":")))
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": UA,
            "Accept": "application/json",
            "Referer": PAGE,
            "Origin": "https://app.rwa.xyz",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        payload = json.loads(resp.read().decode("utf-8"))["result"]["data"]
    if not isinstance(payload, str):
        raise RuntimeError("图表响应不是字符串")
    return decode_chart(payload)


def series_by_name(parsed: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    found: dict[str, list[dict[str, Any]]] = {}
    for item in parsed.get("results") or []:
        if not isinstance(item, dict):
            continue
        name = str((item.get("group") or {}).get("name") or "").strip()
        if not name:
            continue
        found[name] = _points(item.get("points"))
    return found


def fetch_eth_history() -> list[dict[str, Any]]:
    rows = series_by_name(fetch_chart()).get("Ethereum") or []
    if len(rows) < 30:
        raise RuntimeError(f"Ethereum 日序列过短: {len(rows)}")
    return rows


def pick_peer(parsed: dict[str, Any], networks: list[dict[str, Any]]) -> tuple[str, list[dict[str, Any]]] | None:
    """联赛表里除 Ethereum、BNB Chain 以外最大的网络。序列不够就不改用下一名。"""
    by_name = series_by_name(parsed)
    for row in networks:
        name = str(row.get("name") or "")
        if not name or name in _PEER_SKIP:
            continue
        points = by_name.get(name) or []
        if len(points) < 30:
            return None
        return name, points
    return None


def load_history() -> list[dict[str, Any]]:
    if not OUT.is_file():
        return []
    try:
        doc = json.loads(OUT.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return []
    rows = doc.get("data") if isinstance(doc, dict) else None
    if not isinstance(rows, list):
        return []
    out: list[dict[str, Any]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("time") or "")[:10]
        usd = row.get("usd")
        if len(day) == 10 and isinstance(usd, (int, float)):
            out.append({"time": day, "usd": float(usd), "value": float(usd)})
    return out


def enrich(rows: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if not rows:
        return []
    peak = max(float(r["usd"]) for r in rows)
    peak_day = next(r["time"] for r in rows if abs(float(r["usd"]) - peak) < 1e-6)
    out: list[dict[str, Any]] = []
    prev: float | None = None
    first = float(rows[0]["usd"])
    first_day = rows[0]["time"]
    for row in rows:
        usd = float(row["usd"])
        item: dict[str, Any] = {
            "time": row["time"],
            "usd": usd,
            "value": usd,
            "peak_usd": peak,
            "peak_day": peak_day,
            "vs_peak_pct": (usd / peak - 1.0) * 100.0 if peak else None,
        }
        if prev is not None and prev > 0:
            item["dod_pct"] = (usd / prev - 1.0) * 100.0
        if first > 0:
            item["vs_start_pct"] = (usd / first - 1.0) * 100.0
            item["start_day"] = first_day
            item["start_usd"] = first
        out.append(item)
        prev = usd
    return out


def main() -> int:
    snap, networks = parse_networks(fetch_html())
    usd = float(snap["usd"])
    day = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    chart_from = ""
    parsed: dict[str, Any] | None = None
    try:
        parsed = fetch_chart()
        chart_rows = series_by_name(parsed).get("Ethereum") or []
        if len(chart_rows) < 30:
            raise RuntimeError(f"Ethereum 日序列过短: {len(chart_rows)}")
    except (urllib.error.URLError, TimeoutError, RuntimeError, json.JSONDecodeError, OSError, ValueError, zlib.error) as exc:
        print(f"[eth-tokenized-treasuries] 图表回溯失败，沿用已落盘序列: {exc}")
        chart_rows = []
    peer = pick_peer(parsed, networks) if parsed else None
    if chart_rows:
        hist = {r["time"]: r for r in chart_rows}
        chart_from = chart_rows[0]["time"]
    else:
        hist = {r["time"]: r for r in load_history()}
    hist[day] = {"time": day, "usd": usd, "value": usd}

    # 图表没拿到、历史又不够 2 点时，用 7 日前锚点，页面才能出折线。
    ago = snap.get("usd_7d_ago")
    if isinstance(ago, (int, float)) and ago > 0 and len(hist) < 2:
        day7 = (datetime.strptime(day, "%Y-%m-%d") - timedelta(days=7)).strftime("%Y-%m-%d")
        if day7 not in hist:
            hist[day7] = {"time": day7, "usd": float(ago), "value": float(ago), "seed": "value_7d_ago"}

    rows = enrich([hist[k] for k in sorted(hist)])
    latest = rows[-1]
    if isinstance(snap.get("chg_7d_pct"), (int, float)):
        latest["chg_7d_pct"] = round(float(snap["chg_7d_pct"]), 2)
    if isinstance(ago, (int, float)):
        latest["usd_7d_ago"] = float(ago)

    doc = {
        "name": "eth_tokenized_treasuries",
        "source": "rwa.xyz treasuries networks",
        "source_url": PAGE,
        "note": "Ethereum 网络代币化美国国债。日序列来自 rwa.xyz 公开图表，当日点用联赛表截面。另附除 Ethereum、BNB Chain 以外最大网络的美债日序列，不是首页 BNB Chain 全口径。非 Token Terminal。",
        "updated_at": now_iso(),
        "as_of": day,
        "latest": latest,
        "data": rows,
        "networks": networks,
        "peer_name": peer[0] if peer else None,
        "peer_data": [{"time": row["time"], "usd": row["usd"]} for row in peer[1]] if peer else [],
        "latest_top": [
            {"symbol": row["name"], "name": row["name"], "market_cap": round(float(row["usd"]), 2)}
            for row in networks[:12]
        ],
        "meta": {
            "network": "Ethereum",
            "as_of": day,
            "chart_from": chart_from,
            "updated_at": now_iso(),
        },
    }
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    tmp.replace(OUT)
    print(
        f"[eth-tokenized-treasuries] day={day} usd={usd/1e8:.2f}亿 "
        f"peak={float(latest['peak_usd'])/1e8:.2f}亿 vs_peak={latest.get('vs_peak_pct'):.2f}% "
        f"n={len(rows)} from={rows[0]['time'] if rows else '-'} networks={len(networks)} "
        f"peer={peer[0] if peer else '-'} peer_n={len(peer[1]) if peer else 0} → {OUT}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
