#!/usr/bin/env python3
"""美股收盘看板。

日线用新浪（带成交量、成交额），新浪没有的指数再用东财日线。
市值、市盈率、换手用来自东财免费批量行情。解析不到的代码跳过，不补假数据。
"""
from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import time
import urllib.parse
import urllib.request
from datetime import datetime, timezone
from pathlib import Path

KLINE = "https://push2his.eastmoney.com/api/qt/stock/kline/get"
SEARCH = "https://searchadapter.eastmoney.com/api/suggest/get"
ULIST = "https://push2.eastmoney.com/api/qt/ulist.np/get"
# 东财公开网页令牌。批量行情接口(ulist)缺它会返回 rc:102 / data:null。
EM_UT = "fa5fd1943c7b386f172d6893dbfba10b"
# 新浪 hq.sinajs.cn 已对机房出口封禁（任何 UA / Referer 都 403），
# 报价统一改走东财批量接口；历史日线仍用 stock.finance.sina.com.cn 的 json 接口。
SINA = "https://stock.finance.sina.com.cn/usstock/api/json.php/US_MinKService.getDailyK?symbol={symbol}"
SINA_SYMBOL = {"SPX": ".inx", "NDX": ".ixic"}
SINA_SKIP = {"SOX", "UDI", "US10Y"}
UA = "Mozilla/5.0"
# 东财会拦 curl 的默认特征（200 空体），requests 必须带完整浏览器 UA。
UA_FULL = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)
KEEP = 260

SPECS: list[dict[str, str]] = [
    {"ticker": "SPX", "secid": "100.SPX", "name_zh": "标普500", "name_en": "S&P 500", "group": "index"},
    {"ticker": "NDX", "secid": "100.NDX", "name_zh": "纳斯达克100", "name_en": "Nasdaq-100", "group": "index"},
    {"ticker": "SOX", "secid": "251.SOX", "name_zh": "费城半导体", "name_en": "PHLX Semiconductor", "group": "index"},
    {"ticker": "UDI", "secid": "100.UDI", "name_zh": "美元指数", "name_en": "Dollar index", "group": "macro"},
    {"ticker": "US10Y", "secid": "171.US10Y", "name_zh": "美国10年期国债", "name_en": "US 10-year", "group": "macro"},
    {"ticker": "NVDA", "secid": "105.NVDA", "name_zh": "英伟达", "name_en": "NVIDIA", "group": "tech"},
    {"ticker": "TSM", "secid": "106.TSM", "name_zh": "台积电", "name_en": "TSMC", "group": "tech"},
    {"ticker": "AVGO", "secid": "105.AVGO", "name_zh": "博通", "name_en": "Broadcom", "group": "tech"},
    {"ticker": "MU", "secid": "105.MU", "name_zh": "美光科技", "name_en": "Micron", "group": "tech"},
    {"ticker": "AMD", "secid": "105.AMD", "name_zh": "AMD", "name_en": "AMD", "group": "tech"},
    {"ticker": "INTC", "secid": "105.INTC", "name_zh": "英特尔", "name_en": "Intel", "group": "tech"},
    {"ticker": "GOOGL", "secid": "105.GOOGL", "name_zh": "谷歌", "name_en": "Alphabet", "group": "tech"},
    {"ticker": "MSFT", "secid": "105.MSFT", "name_zh": "微软", "name_en": "Microsoft", "group": "tech"},
    {"ticker": "META", "secid": "105.META", "name_zh": "Meta", "name_en": "Meta", "group": "tech"},
    {"ticker": "AMZN", "secid": "105.AMZN", "name_zh": "亚马逊", "name_en": "Amazon", "group": "tech"},
    {"ticker": "TSLA", "secid": "105.TSLA", "name_zh": "特斯拉", "name_en": "Tesla", "group": "tech"},
    {"ticker": "ORCL", "secid": "106.ORCL", "name_zh": "甲骨文", "name_en": "Oracle", "group": "tech"},
    {"ticker": "PLTR", "secid": "105.PLTR", "name_zh": "Palantir", "name_en": "Palantir", "group": "tech"},
    {"ticker": "CRWV", "secid": "105.CRWV", "name_zh": "CoreWeave", "name_en": "CoreWeave", "group": "tech"},
    {"ticker": "NBIS", "secid": "105.NBIS", "name_zh": "Nebius", "name_en": "Nebius", "group": "tech"},
    {"ticker": "MSTR", "secid": "105.MSTR", "name_zh": "Strategy", "name_en": "Strategy", "group": "crypto"},
    {"ticker": "COIN", "secid": "105.COIN", "name_zh": "Coinbase", "name_en": "Coinbase", "group": "crypto"},
    {"ticker": "CRCL", "secid": "106.CRCL", "name_zh": "Circle", "name_en": "Circle", "group": "crypto"},
    {"ticker": "HOOD", "secid": "105.HOOD", "name_zh": "Robinhood", "name_en": "Robinhood", "group": "crypto"},
    {"ticker": "BMNR", "secid": "106.BMNR", "name_zh": "BitMine", "name_en": "BitMine", "group": "crypto"},
    {"ticker": "IREN", "secid": "105.IREN", "name_zh": "IREN", "name_en": "IREN", "group": "crypto"},
    {"ticker": "MARA", "secid": "105.MARA", "name_zh": "马拉松", "name_en": "MARA", "group": "miner"},
    {"ticker": "RIOT", "secid": "105.RIOT", "name_zh": "Riot", "name_en": "Riot", "group": "miner"},
    {"ticker": "CLSK", "secid": "105.CLSK", "name_zh": "CleanSpark", "name_en": "CleanSpark", "group": "miner"},
    {"ticker": "WULF", "secid": "105.WULF", "name_zh": "TeraWulf", "name_en": "TeraWulf", "group": "miner"},
    {"ticker": "SMCI", "secid": "105.SMCI", "name_zh": "超微电脑", "name_en": "Super Micro", "group": "power"},
    {"ticker": "DELL", "secid": "106.DELL", "name_zh": "戴尔科技", "name_en": "Dell", "group": "power"},
    {"ticker": "VRT", "secid": "106.VRT", "name_zh": "Vertiv", "name_en": "Vertiv", "group": "power"},
    {"ticker": "ANET", "secid": "106.ANET", "name_zh": "Arista", "name_en": "Arista", "group": "power"},
    {"ticker": "CEG", "secid": "105.CEG", "name_zh": "Constellation", "name_en": "Constellation", "group": "power"},
    {"ticker": "VST", "secid": "106.VST", "name_zh": "Vistra", "name_en": "Vistra", "group": "power"},
    {"ticker": "TLN", "secid": "105.TLN", "name_zh": "Talen", "name_en": "Talen", "group": "power"},
    {"ticker": "GEV", "secid": "106.GEV", "name_zh": "GE Vernova", "name_en": "GE Vernova", "group": "power"},
]


def get_json(url: str) -> dict:
    """取东财 JSON。

    先用 requests：东财对 curl 的默认请求特征会返回 200 空体（curl rc=0 但
    stdout 为空），2026-12-22 起 board 因此一直失败。requests 带完整浏览器 UA
    可以正常拿到数据。requests 不可用时再退回 curl。
    """
    last = ""
    try:
        import requests

        for attempt in range(4):
            try:
                resp = requests.get(
                    url,
                    headers={"User-Agent": UA_FULL, "Referer": "https://quote.eastmoney.com/"},
                    timeout=25,
                )
                if resp.status_code == 200 and resp.text.strip():
                    return json.loads(resp.text)
                last = f"http {resp.status_code} len={len(resp.text)}"
            except Exception as exc:  # noqa: BLE001
                last = str(exc)[:160]
            time.sleep(0.5 + attempt)
    except ImportError:
        last = "requests missing"

    curl = shutil.which("curl") or shutil.which("curl.exe")
    if curl:
        for attempt in range(2):
            proc = subprocess.run(
                [curl, "-sS", "-A", UA_FULL, "-H", "Referer: https://quote.eastmoney.com/", "--max-time", "20", url],
                capture_output=True,
            )
            if proc.returncode == 0 and proc.stdout:
                return json.loads(proc.stdout.decode("utf-8"))
            last = (proc.stderr or proc.stdout or b"").decode("utf-8", "replace")[:160]
            time.sleep(0.5 + attempt)
    raise RuntimeError(last or "eastmoney failed")


def num(value: object) -> float | None:
    if value is None or value == "-" or value == "":
        return None
    try:
        out = float(value)
    except (TypeError, ValueError):
        return None
    if out != out:
        return None
    return out


def bar(day: str, close: float, volume: float | None, amount: float | None) -> list:
    row: list = [day, round(close, 4)]
    row.append(round(volume, 2) if volume and volume > 0 else 0)
    row.append(round(amount, 2) if amount and amount > 0 else 0)
    return row


def resolve_secid(ticker: str) -> str | None:
    query = urllib.parse.urlencode({"input": ticker, "type": "14", "count": "8"})
    payload = get_json(f"{SEARCH}?{query}")
    rows = ((payload.get("QuotationCodeTable") or {}).get("Data")) or []
    for row in rows:
        if str(row.get("Code") or "") != ticker:
            continue
        if row.get("Classify") != "UsStock":
            continue
        if str(row.get("JYS") or "") not in {"NASDAQ", "NYSE", "AMEX"}:
            continue
        if str(row.get("TypeUS") or "") not in {"1", "3"}:
            continue
        secid = str(row.get("QuoteID") or "")
        if secid:
            return secid
    return None


def fetch_closes(secid: str) -> list[list]:
    query = urllib.parse.urlencode(
        {
            "secid": secid,
            "klt": "101",
            "fqt": "1",
            "lmt": "320",
            "end": "20500101",
            "fields1": "f1,f2,f3,f4,f5,f6",
            "fields2": "f51,f52,f53,f54,f55,f56,f57,f58,f59,f60,f61",
        }
    )
    payload = get_json(f"{KLINE}?{query}")
    lines = ((payload.get("data") or {}).get("klines")) or []
    bars: list[list] = []
    for line in lines:
        parts = str(line).split(",")
        if len(parts) < 3:
            continue
        close = num(parts[2])
        if len(parts[0]) != 10 or close is None or close <= 0:
            continue
        volume = num(parts[5]) if len(parts) > 5 else None
        amount = num(parts[6]) if len(parts) > 6 else None
        bars.append(bar(parts[0], close, volume, amount))
    return bars[-KEEP:]


def fetch_sina(ticker: str) -> list[list]:
    symbol = urllib.parse.quote(SINA_SYMBOL.get(ticker, ticker.lower()))
    req = urllib.request.Request(SINA.format(symbol=symbol), headers={"User-Agent": UA})
    with urllib.request.urlopen(req, timeout=30) as resp:
        payload = json.loads(resp.read().decode("utf-8"))
    bars: list[list] = []
    for row in payload if isinstance(payload, list) else []:
        if not isinstance(row, dict):
            continue
        day = str(row.get("d") or "")
        close = num(row.get("c"))
        if len(day) != 10 or close is None or close <= 0:
            continue
        bars.append(bar(day, close, num(row.get("v")), num(row.get("a"))))
    return bars[-KEEP:]


def fetch_quotes(secids: list[str]) -> dict[str, dict]:
    out: dict[str, dict] = {}
    fields = "f12,f2,f3,f4,f6,f8,f9,f20"
    for start in range(0, len(secids), 20):
        chunk = [item for item in secids[start : start + 20] if item]
        if not chunk:
            continue
        # ut 令牌不能省：缺了它东财只回 {"rc":102,"data":null}，一条行情都取不到。
        # 逗号必须保持原样，urlencode 默认会编成 %2C，东财会当成一个非法 secid。
        query = urllib.parse.urlencode(
            {
                "ut": EM_UT,
                "invt": "2",
                "fltt": "2",
                "secids": ",".join(chunk),
                "fields": fields,
            },
            safe=",",
        )
        payload = get_json(f"{ULIST}?{query}")
        for row in ((payload.get("data") or {}).get("diff")) or []:
            code = str(row.get("f12") or "")
            if not code:
                continue
            out[code] = {
                "price": num(row.get("f2")),
                "day_pct": num(row.get("f3")),
                "change": num(row.get("f4")),
                "amount": num(row.get("f6")),
                "turnover": num(row.get("f8")),
                "pe": num(row.get("f9")),
                "mcap": num(row.get("f20")),
            }
        time.sleep(0.25)
    return out


def clean_quote(raw: dict | None) -> dict:
    if not raw:
        return {}
    quote: dict = {}
    for key in ("price", "day_pct", "change"):
        value = raw.get(key)
        if isinstance(value, (int, float)):
            quote[key] = value
    for key in ("amount", "turnover", "mcap"):
        value = raw.get(key)
        if isinstance(value, (int, float)) and value > 0:
            quote[key] = value
    pe = raw.get("pe")
    if isinstance(pe, (int, float)) and pe != 0:
        quote["pe"] = pe
    return quote


def load_previous(path: Path) -> dict[str, dict]:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    rows = payload.get("symbols") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return {}
    return {str(row.get("ticker")): row for row in rows if isinstance(row, dict) and row.get("ticker")}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="board.json 输出路径")
    args = parser.parse_args()
    out = Path(args.out)
    previous = load_previous(out)
    symbols = []
    failed = []
    secid_by_ticker: dict[str, str] = {}
    for spec in SPECS:
        ticker = spec["ticker"]
        secid = spec.get("secid") or ""
        bars: list[list] = []
        try:
            if ticker not in SINA_SKIP:
                bars = fetch_sina(ticker)
            if len(bars) < 2 and secid:
                bars = fetch_closes(secid)
        except Exception as exc:  # noqa: BLE001
            print(f"fetch {ticker}: {exc}", flush=True)
            bars = []
        if len(bars) < 2:
            old = previous.get(ticker) or {}
            old_bars = old.get("bars") if isinstance(old.get("bars"), list) else []
            if len(old_bars) >= 2:
                bars = old_bars
                print(f"keep {ticker} previous bars", flush=True)
        if secid:
            secid_by_ticker[ticker] = secid
        if len(bars) < 2 and ticker not in SINA_SKIP:
            failed.append(ticker)
            print(f"skip {ticker}", flush=True)
            continue
        symbols.append(
            {
                "ticker": ticker,
                "name_zh": spec["name_zh"],
                "name_en": spec["name_en"],
                "group": spec["group"],
                "bars": bars,
            }
        )
        last = bars[-1][1] if bars else "quote-only"
        print(f"ok {ticker} {last} n={len(bars)}", flush=True)
        time.sleep(0.05)

    quotes = fetch_quotes(list(secid_by_ticker.values()))
    kept = []
    for row in symbols:
        quote = clean_quote(quotes.get(row["ticker"]))
        bars = row["bars"]
        if quote and bars:
            last_close = bars[-1][1] if len(bars[-1]) > 1 else None
            qprice = quote.get("price")
            if isinstance(last_close, (int, float)) and isinstance(qprice, (int, float)) and last_close > 0:
                if abs(qprice - last_close) / last_close > 0.015:
                    # 行情已经走到下一时段，成交额和换手不再对得上这个收盘。
                    for key in ("price", "day_pct", "change", "amount", "turnover"):
                        quote.pop(key, None)
        if quote:
            row["quote"] = quote
        if len(row["bars"]) < 2 and not quote:
            failed.append(row["ticker"])
            continue
        kept.append(row)
    symbols = kept

    if not any(row["ticker"] == "SPX" and len(row["bars"]) >= 2 for row in symbols):
        print("missing SPX bars, refuse to write", flush=True)
        return 1
    if not any(row["ticker"] == "NDX" and len(row["bars"]) >= 2 for row in symbols):
        print("missing NDX bars, refuse to write", flush=True)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "updated_at": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "source": "sina-daily+eastmoney-quote",
        "symbols": symbols,
        "skipped": failed,
    }
    out.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    print(f"wrote {out} symbols={len(symbols)} skipped={','.join(failed) or '-'}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
