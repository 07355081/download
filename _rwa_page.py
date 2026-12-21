# -*- coding: utf-8 -*-
"""从 rwa.xyz 公开页取出联赛表。

2026-12 起页面不再内嵌 __NEXT_DATA__，表在 Next flight 载荷里。
"""
from __future__ import annotations

import json
import re
import urllib.request
from typing import Any

UA = "Mozilla/5.0"


def fetch_html(url: str, timeout: int = 45) -> str:
    req = urllib.request.Request(url, headers={"User-Agent": UA, "Accept": "text/html"})
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode("utf-8", "replace")


def league_tabs(html: str) -> dict[str, Any]:
    match = re.search(r'<script id="__NEXT_DATA__"[^>]*>(.*?)</script>', html, re.S)
    if match:
        props = json.loads(match.group(1))["props"]["pageProps"]
        tabs = props.get("leagueTableTabs") or {}
        if isinstance(tabs, dict) and tabs:
            return tabs
    needle = "leagueTableTabs"
    index = html.find(needle)
    if index < 0:
        raise RuntimeError("页面没有联赛表")
    raw = html[index : index + 3_000_000]
    text = raw.replace('\\"', '"').replace("\\\\", "\\")
    brace = text.find("{")
    if brace < 0:
        raise RuntimeError("联赛表不是对象")
    obj, _ = json.JSONDecoder().raw_decode(text[brace:])
    if not isinstance(obj, dict):
        raise RuntimeError("联赛表解析失败")
    return obj


def table_rows(html: str, key: str) -> list[dict[str, Any]]:
    tabs = league_tabs(html)
    for group in ("all", "distributed"):
        for tab in tabs.get(group) or []:
            if not isinstance(tab, dict) or tab.get("key") != key or tab.get("loginRequired"):
                continue
            rows = (tab.get("data") or {}).get("rows") or []
            if rows:
                return [row for row in rows if isinstance(row, dict)]
    raise RuntimeError(f"找不到 {key} 表")


def asset_payload(html: str) -> dict[str, Any]:
    """资产页上带 tokens 和 raw_supply 的那一个对象。"""
    index = html.find("raw_supply")
    if index < 0:
        raise RuntimeError("资产页没有 raw_supply")
    raw = html[max(0, index - 12_000) : index + 250_000]
    text = raw.replace('\\"', '"').replace("\\\\", "\\")
    rel = text.find("raw_supply")
    positions = [m.start() for m in re.finditer(r"\{", text[:rel])]
    for pos in reversed(positions[-40:]):
        try:
            obj, _ = json.JSONDecoder().raw_decode(text[pos:])
        except json.JSONDecodeError:
            continue
        if isinstance(obj, dict) and isinstance(obj.get("tokens"), list) and "raw_supply" in obj:
            return obj
    raise RuntimeError("资产页解析不出代币列表")
