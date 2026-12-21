#!/usr/bin/env python3
"""RootData 公开列表第一页。不使用官方 OpenAPI，也不改融资明细。

网站不用登录就能打开这些表。官方批量融资、日历接口和付费榜不在这里。
输出：output/json/rootdata_boards.json
"""
from __future__ import annotations

import json
import re
import time
import urllib.request
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote

HERE = Path(__file__).resolve().parent
OUT_PATH = HERE / "output" / "json" / "rootdata_boards.json"
BASE = "https://www.rootdata.com"
UA = "dashboard-data/rootdata-boards"
TIMEOUT = 40


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def clean_label(value: str) -> str:
    text = re.sub(r"\s+", " ", value or "").strip()
    if len(text) >= 2 and text[0].isalpha() and text[0].lower() == text[1].lower():
        rest = text[1:]
        if not (rest.isupper() and " " not in rest and len(rest) <= 6):
            text = rest
    match = re.match(r"^(.+?)([A-Z]{2,6})$", text)
    if match and len(match.group(1)) >= 2 and not match.group(1)[-1].isupper():
        text = match.group(1).strip()
    return text


def fetch(path: str) -> str:
    request = urllib.request.Request(
        BASE + path,
        headers={"User-Agent": UA, "Accept": "text/html"},
    )
    last_error: Exception | None = None
    for attempt in range(3):
        try:
            with urllib.request.urlopen(request, timeout=TIMEOUT) as response:
                return response.read().decode("utf-8")
        except Exception as error:
            last_error = error
            time.sleep(1.5 * (attempt + 1))
    raise SystemExit(f"{path} failed: {last_error}")


class TableParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[dict[str, str]]] = []
        self._row: list[dict[str, str]] | None = None
        self._cell: dict[str, str] | None = None
        self._href = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attr = {key: value or "" for key, value in attrs}
        if tag == "tr":
            self._row = []
        elif tag == "td" and self._row is not None:
            self._cell = {"text": "", "href": ""}
        elif tag == "a" and self._cell is not None and not self._cell["href"]:
            href = attr.get("href", "")
            if href and not href.startswith("#"):
                self._href = href

    def handle_endtag(self, tag: str) -> None:
        if tag == "a" and self._cell is not None and self._href:
            if not self._cell["href"]:
                self._cell["href"] = self._href
            self._href = ""
        elif tag == "td" and self._row is not None and self._cell is not None:
            self._cell["text"] = re.sub(r"\s+", " ", self._cell["text"]).strip()
            self._row.append(self._cell)
            self._cell = None
        elif tag == "tr" and self._row is not None:
            if self._row:
                self.rows.append(self._row)
            self._row = None

    def handle_data(self, data: str) -> None:
        if self._cell is not None:
            self._cell["text"] += data


def table_rows(path: str) -> list[list[dict[str, str]]]:
    parser = TableParser()
    parser.feed(fetch(path))
    return parser.rows


def name_from_href(href: str, fallback: str) -> str:
    decoded = unquote(href or "")
    match = re.search(r"/(?:detail|member)/([^?]+)", decoded)
    if match:
        slug = match.group(1).replace("-", " ").strip()
        if slug:
            return slug
    return clean_label(fallback)


def absolute(href: str) -> str:
    if not href:
        return ""
    if href.startswith("http://") or href.startswith("https://"):
        return href
    if href.startswith("/"):
        return BASE + href
    return ""


def tags_of(value: str) -> list[str]:
    parts = [part.strip() for part in value.split("#")]
    return [part for part in parts if part and part != "--"]


def blank(value: str) -> str:
    text = value.strip()
    return "" if text in {"", "--", "-"} else text


def projects() -> list[dict[str, object]]:
    rows = []
    for cells in table_rows("/projects"):
        if len(cells) < 6:
            continue
        name = name_from_href(cells[0]["href"], cells[0]["text"])
        if not name:
            continue
        rows.append(
            {
                "name": name,
                "url": absolute(cells[0]["href"]),
                "tags": tags_of(cells[1]["text"]),
                "intro": blank(cells[3]["text"]),
                "rd_growth": blank(cells[4]["text"]),
                "rd_popularity": blank(cells[5]["text"]),
            }
        )
    return rows


def investors() -> list[dict[str, object]]:
    rows = []
    for cells in table_rows("/investors"):
        if len(cells) < 6:
            continue
        name = name_from_href(cells[0]["href"], cells[0]["text"])
        if not name:
            continue
        rows.append(
            {
                "name": name,
                "url": absolute(cells[0]["href"]),
                "founded": blank(cells[1]["text"]),
                "latest_investment": blank(cells[2]["text"]),
                "rounds_1y": blank(cells[3]["text"]),
                "portfolio": blank(cells[4]["text"]),
                "total_raised": blank(cells[5]["text"]),
            }
        )
    return rows


def people() -> list[dict[str, object]]:
    rows = []
    for cells in table_rows("/people"):
        if len(cells) < 3:
            continue
        name = name_from_href(cells[0]["href"], cells[0]["text"])
        if not name:
            continue
        rows.append(
            {
                "name": name,
                "url": absolute(cells[0]["href"]),
                "company": blank(cells[1]["text"]),
                "position": blank(cells[2]["text"]),
            }
        )
    return rows


def transparency() -> list[dict[str, object]]:
    rows = []
    for cells in table_rows("/rankings/transparency"):
        if len(cells) < 5:
            continue
        name = name_from_href(cells[1]["href"], cells[1]["text"])
        if not name:
            continue
        rows.append(
            {
                "rank": blank(cells[0]["text"]),
                "name": name,
                "url": absolute(cells[1]["href"]),
                "rating": blank(cells[2]["text"]),
                "change_7d": blank(cells[3]["text"]),
                "tags": tags_of(cells[4]["text"]),
            }
        )
    return rows


def exchanges() -> list[dict[str, object]]:
    rows = []
    for cells in table_rows("/exchanges/ranking"):
        if len(cells) < 6:
            continue
        name = name_from_href(cells[1]["href"], cells[1]["text"])
        if not name:
            continue
        rows.append(
            {
                "rank": blank(cells[0]["text"]),
                "name": name,
                "url": absolute(cells[1]["href"]),
                "transparency": blank(cells[2]["text"]),
                "wealth": blank(cells[3]["text"]),
                "volume_24h": blank(cells[4]["text"]),
                "overall": blank(cells[5]["text"]),
            }
        )
    return rows


def main() -> None:
    sections = [
        ("projects", projects),
        ("investors", investors),
        ("people", people),
        ("transparency", transparency),
        ("exchanges", exchanges),
    ]
    payload: dict[str, object] = {
        "meta": {
            "source": "rootdata.com public html",
            "updated_at": now_iso(),
            "note": "公开列表第一页。融资明细仍用原来的 Fundraising 表。官方 OpenAPI 要密钥，日历页没有服务端表格，这两处不接。",
        }
    }
    for index, (key, loader) in enumerate(sections):
        if index:
            time.sleep(1.2)
        rows = loader()
        if len(rows) < 5:
            raise SystemExit(f"{key} rows {len(rows)}")
        payload[key] = rows
        print(f"[rootdata-boards] {key} {len(rows)}")
    OUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUT_PATH.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"[rootdata-boards] wrote {OUT_PATH}")


if __name__ == "__main__":
    main()
