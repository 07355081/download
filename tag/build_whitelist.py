#!/usr/bin/env python3
"""按固定分类名重建 CoinGecko 分类白名单 CSV。

只用 /coins/categories 一次请求；分类名对不上就跳过并打印，不中断。
输出：tag/output/csv/coingecko_categories_by_market_cap.csv
"""
from __future__ import annotations

import csv
import json
import time
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / "output" / "csv" / "coingecko_categories_by_market_cap.csv"
URL = "https://api.coingecko.com/api/v3/coins/categories?order=market_cap_desc"
UA = "coingecko-category-downloader/1.0"

KEEP = [
    "Decentralized Finance (DeFi)",
    "Meme",
    "Artificial Intelligence (AI)",
    "Gaming (GameFi)",
    "Layer 1 (L1)",
    "Real World Assets (RWA)",
    "Made in USA",
    "NFT",
    "DePIN",
    "Decentralized Exchange (DEX)",
    "Layer 2 (L2)",
    "Zero Knowledge (ZK)",
    "Stablecoins",
    "Proof of Work (PoW)",
    "SocialFi",
    "Privacy",
    "Wallets",
    "Alleged SEC Securities",
    "Centralized Exchange (CEX) Token",
    "Storage",
    "World Liberty Financial Portfolio",
    "Prediction Markets",
    "Chinese Meme",
    "Stock market-themed",
    "Binance Alpha Spotlight",
]


def fetch(retries: int = 6) -> list[dict]:
    last: Exception | None = None
    for attempt in range(retries):
        try:
            req = urllib.request.Request(URL, headers={"User-Agent": UA})
            with urllib.request.urlopen(req, timeout=120) as resp:
                rows = json.loads(resp.read().decode("utf-8"))
            if not isinstance(rows, list):
                raise RuntimeError(f"unexpected type {type(rows).__name__}")
            return rows
        except (urllib.error.HTTPError, urllib.error.URLError, TimeoutError, OSError) as exc:
            last = exc
            code = getattr(exc, "code", None)
            wait = 30 * (attempt + 1) if code == 429 else 10 * (attempt + 1)
            print(f"  retry {attempt + 1}/{retries} in {wait}s: {exc}", flush=True)
            time.sleep(wait)
    raise RuntimeError(f"fetch failed: {last}")


def main() -> int:
    rows = fetch()
    print(f"api rows {len(rows)}", flush=True)
    by_name = {str(r.get("name") or "").strip(): r for r in rows}
    missing = [n for n in KEEP if n not in by_name]
    kept = [by_name[n] for n in KEEP if n in by_name]
    print(f"kept {len(kept)}, missing {missing}", flush=True)
    if not kept:
        raise SystemExit("白名单为空，放弃覆盖")
    kept.sort(key=lambda r: float(r.get("market_cap") or 0), reverse=True)
    OUT.parent.mkdir(parents=True, exist_ok=True)
    tmp = OUT.with_name(OUT.name + ".tmp")
    with tmp.open("w", encoding="utf-8-sig", newline="") as f:
        w = csv.writer(f)
        w.writerow(["rank", "id", "name", "market_cap"])
        for i, r in enumerate(kept, 1):
            w.writerow([i, r.get("id"), r.get("name"), r.get("market_cap") or ""])
    tmp.replace(OUT)
    print(f"wrote {OUT}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
