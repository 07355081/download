#!/usr/bin/env python3
"""观察池以外的美股免费数据。一天或一周一次，失败就留上一份。

不打付费站，不打上次超时的站点。SEC 只查观察池，公司全量 XBRL 只在申报号变了才重下。
"""
from __future__ import annotations

import argparse
import csv
import io
import json
import os
import re
import shutil
import subprocess
import sys
import time
import zipfile
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from download import SPECS  # noqa: E402

UA = "wublock123 data-dashboard admin@wublock123.com"
STOCKS = [row for row in SPECS if row["group"] not in {"index", "macro"}]
TICKERS = {row["ticker"] for row in STOCKS}
NAMES = {row["ticker"]: row["name_zh"] for row in STOCKS}


def now_iso() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def load_json(path: Path) -> dict:
    if not path.is_file():
        return {}
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return payload if isinstance(payload, dict) else {}


def save_json(path: Path, payload: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def fetch(url: str, timeout: int = 40, raw: bool = False) -> bytes | None:
    req = Request(url, headers={"User-Agent": UA, "Accept": "*/*"})
    try:
        with urlopen(req, timeout=timeout) as resp:
            return resp.read()
    except (HTTPError, URLError, TimeoutError, OSError) as exc:
        curl = shutil.which("curl") or shutil.which("curl.exe")
        if curl:
            try:
                completed = subprocess.run(
                    [curl, "-fsSL", "--max-time", str(timeout), "-A", UA, url],
                    capture_output=True,
                    timeout=timeout + 5,
                    check=False,
                )
            except (OSError, subprocess.TimeoutExpired):
                completed = None
            if completed and completed.returncode == 0 and completed.stdout:
                return completed.stdout
        print(f"fetch fail {url[:90]} {exc}", flush=True)
        return None


def text_of(body: bytes | None) -> str:
    if not body:
        return ""
    return body.decode("utf-8", "replace")


def keep(path: Path, reason: str) -> None:
    print(f"keep {path.name}: {reason}", flush=True)


def stock_tickers() -> list[str]:
    return [row["ticker"] for row in STOCKS]


def cik_map() -> dict[str, str]:
    body = fetch("https://www.sec.gov/files/company_tickers.json", timeout=40)
    raw = text_of(body)
    if not raw.startswith("{") and not raw.startswith("["):
        return {}
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return {}
    out: dict[str, str] = {}
    rows = payload.values() if isinstance(payload, dict) else payload
    for row in rows:
        if not isinstance(row, dict):
            continue
        ticker = str(row.get("ticker") or "").upper()
        cik = row.get("cik_str")
        if ticker in TICKERS and cik is not None:
            out[ticker] = f"{int(cik):010d}"
    return out


def fred_series(series_id: str) -> list[dict]:
    body = fetch(f"https://fred.stlouisfed.org/graph/fredgraph.csv?id={series_id}", timeout=40)
    raw = text_of(body)
    if series_id not in raw[:200] and "DATE" not in raw[:80]:
        return []
    rows: list[dict] = []
    for row in csv.DictReader(io.StringIO(raw)):
        day = (row.get("observation_date") or row.get("DATE") or "")[:10]
        value = row.get(series_id)
        if not day or value in (None, "", "."):
            continue
        try:
            number = float(value)
        except ValueError:
            continue
        rows.append({"date": day, "value": number})
    return rows[-800:]


def write_valuation(out: Path) -> None:
    path = out / "valuation.json"
    previous = load_json(path)
    cape = shiller_cape()
    dgs2 = fred_series("DGS2")
    dgs10 = fred_series("DGS10")
    spread = fred_series("T10Y2Y")
    equity = fred_series("NCBEILQ027S")
    gdp = fred_series("GDP")
    if not cape and not dgs10:
        keep(path, "上游没有新数")
        return
    payload = {
        "updated_at": now_iso(),
        "source": "yale-shiller+fred",
        "cape": cape or previous.get("cape") or [],
        "dgs2": dgs2 or previous.get("dgs2") or [],
        "dgs10": dgs10 or previous.get("dgs10") or [],
        "t10y2y": spread or previous.get("t10y2y") or [],
        "equity": equity or previous.get("equity") or [],
        "gdp": gdp or previous.get("gdp") or [],
    }
    save_json(path, payload)
    print(f"valuation cape={len(payload['cape'])} dgs10={len(payload['dgs10'])}", flush=True)


def shiller_file_url() -> str:
    page = text_of(fetch("https://shillerdata.com/", timeout=30))
    match = re.search(r'(?:https?:)?//[^"\']+ie_data\.xls[^"\']*', page)
    if not match:
        return ""
    url = match.group(0).replace("&amp;", "&")
    if url.startswith("//"):
        url = "https:" + url
    return url


def shiller_cape() -> list[dict]:
    url = shiller_file_url()
    if not url:
        print("shiller file link missing", flush=True)
        return []
    body = fetch(url, timeout=60, raw=True)
    if not body or body[:4] != b"\xd0\xcf\x11\xe0":
        return []
    try:
        import xlrd
    except ImportError:
        print("xlrd missing, skip shiller", flush=True)
        return []
    book = xlrd.open_workbook(file_contents=body)
    sheet = book.sheet_by_name("Data")
    rows: list[dict] = []
    for index in range(8, sheet.nrows):
        stamp = sheet.cell_value(index, 0)
        cape = sheet.cell_value(index, 12)
        if not isinstance(stamp, (int, float)) or not isinstance(cape, (int, float)):
            continue
        year = int(stamp)
        month = int(round((stamp - year) * 100))
        if month < 1 or month > 12:
            continue
        rows.append({"date": f"{year:04d}-{month:02d}-01", "value": round(float(cape), 2)})
    return rows[-240:]


def write_sentiment(out: Path) -> None:
    path = out / "sentiment.json"
    previous = load_json(path)
    vix = vix_history()
    if not vix:
        keep(path, "上游没有新数")
        return
    payload = {
        "updated_at": now_iso(),
        "source": "cboe-vix",
        "vix": vix,
        "naaim": previous.get("naaim") or [],
        "gdpnow": previous.get("gdpnow") if isinstance(previous.get("gdpnow"), dict) and previous.get("source") != "cboe+naaim+atlanta-fed" else None,
    }
    save_json(path, payload)
    print(f"sentiment vix={len(payload['vix'])} naaim={len(payload['naaim'])}", flush=True)


def iso_day(value: str) -> str:
    value = value.strip()
    if re.match(r"\d{4}-\d{2}-\d{2}", value):
        return value[:10]
    slash = re.match(r"(\d{1,2})/(\d{1,2})/(\d{4})", value)
    if slash:
        return f"{slash.group(3)}-{int(slash.group(1)):02d}-{int(slash.group(2)):02d}"
    named = re.match(r"(\d{1,2})-([A-Za-z]{3})-(\d{4})", value)
    if named:
        months = {name: index for index, name in enumerate(["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"], start=1)}
        month = months.get(named.group(2).title())
        if month:
            return f"{named.group(3)}-{month:02d}-{int(named.group(1)):02d}"
    return ""


def vix_history() -> list[dict]:
    body = fetch("https://cdn.cboe.com/api/global/us_indices/daily_prices/VIX_History.csv", timeout=40)
    raw = text_of(body)
    if "DATE" not in raw[:40] and "Date" not in raw[:40]:
        return []
    rows: list[dict] = []
    for row in csv.DictReader(io.StringIO(raw)):
        day = iso_day(row.get("DATE") or row.get("Date") or "")
        close = row.get("CLOSE") or row.get("Close")
        try:
            number = float(close) if close not in (None, "") else None
        except ValueError:
            number = None
        if day and number is not None:
            rows.append({"date": day, "value": number})
    return rows[-800:]


def write_shorts(out: Path) -> None:
    path = out / "shorts.json"
    previous = load_json(path)
    day = date.today()
    text = ""
    session = ""
    for delta in range(0, 8):
        stamp = (day - timedelta(days=delta)).strftime("%Y%m%d")
        body = fetch(f"https://cdn.finra.org/equity/regsho/daily/CNMSshvol{stamp}.txt", timeout=30)
        raw = text_of(body)
        if raw.startswith("Date|") or "|ShortVolume|" in raw[:80]:
            text = raw
            session = f"{stamp[:4]}-{stamp[4:6]}-{stamp[6:8]}"
            break
    if not text:
        keep(path, "近 8 天没有卖空文件")
        return
    rows = []
    for line in text.splitlines()[1:]:
        parts = line.split("|")
        if len(parts) < 5:
            continue
        ticker = parts[1].strip().upper()
        if ticker not in TICKERS:
            continue
        try:
            short_volume = float(parts[2])
            total = float(parts[4])
        except ValueError:
            continue
        if total <= 0:
            continue
        rows.append(
            {
                "ticker": ticker,
                "name_zh": NAMES.get(ticker, ticker),
                "short_volume": round(short_volume),
                "total_volume": round(total),
                "short_ratio": round(short_volume / total * 100, 1),
            }
        )
    if not rows:
        keep(path, "观察池没有匹配行")
        return
    rows.sort(key=lambda item: item["short_ratio"], reverse=True)
    save_json(path, {"updated_at": now_iso(), "session_date": session, "source": "finra-regsho", "rows": rows})
    print(f"shorts {session} n={len(rows)}", flush=True)
    if previous.get("session_date") == session:
        return


def write_tape(out: Path) -> None:
    path = out / "tape_extra.json"
    previous = load_json(path)
    spy = spy_closes()
    btc = btc_closes()
    if not spy and not btc:
        keep(path, "上游没有新数")
        return
    payload = {
        "updated_at": now_iso(),
        "source": "ssga+coingecko",
        "spy": spy or previous.get("spy") or [],
        "btc": btc or previous.get("btc") or [],
    }
    save_json(path, payload)
    print(f"tape spy={len(payload['spy'])} btc={len(payload['btc'])}", flush=True)


def spy_closes() -> list[dict]:
    url = "https://www.ssga.com/us/en/intermediary/etfs/library-content/products/fund-data/etfs/us/navhist-us-en-spy.xlsx"
    body = fetch(url, timeout=60, raw=True)
    if not body or body[:2] != b"PK":
        return []
    try:
        import openpyxl
    except ImportError:
        print("openpyxl missing, skip spy", flush=True)
        return []
    book = openpyxl.load_workbook(io.BytesIO(body), read_only=True, data_only=True)
    sheet = book.active
    rows: list[dict] = []
    for record in sheet.iter_rows(values_only=True):
        if not record or record[0] is None:
            continue
        day = record[0]
        nav = None
        for cell in record[1:]:
            if isinstance(cell, (int, float)) and cell > 10:
                nav = float(cell)
                break
        if hasattr(day, "strftime"):
            stamp = day.strftime("%Y-%m-%d")
        else:
            stamp = iso_day(str(day))
        if stamp and nav:
            rows.append({"date": stamp, "value": round(nav, 4)})
    book.close()
    rows.sort(key=lambda item: item["date"])
    return rows[-160:]


def btc_closes() -> list[dict]:
    body = fetch(
        "https://api.coingecko.com/api/v3/coins/bitcoin/market_chart?vs_currency=usd&days=200&interval=daily",
        timeout=40,
    )
    raw = text_of(body)
    if "prices" not in raw[:200]:
        return []
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return []
    rows = []
    for item in payload.get("prices") or []:
        if not isinstance(item, list) or len(item) < 2:
            continue
        stamp = datetime.fromtimestamp(item[0] / 1000, timezone.utc).strftime("%Y-%m-%d")
        rows.append({"date": stamp, "value": round(float(item[1]), 2)})
    return rows[-160:]


def write_positioning(out: Path) -> None:
    path = out / "positioning.json"
    previous = load_json(path)
    fresh = previous.get("updated_at") or ""
    age_ok = False
    if fresh[:10]:
        try:
            age = (date.today() - date.fromisoformat(fresh[:10])).days
            age_ok = age < 6 and previous.get("cot") and previous.get("dataroma") is not None
        except ValueError:
            age_ok = False
    if age_ok:
        print("positioning still fresh", flush=True)
        return
    cot = cftc_rows() or previous.get("cot") or []
    holders = dataroma_rows() 
    if holders is None:
        holders = previous.get("dataroma") or []
    if not cot and not holders:
        keep(path, "上游没有新数")
        return
    save_json(
        path,
        {
            "updated_at": now_iso(),
            "source": "cftc+dataroma",
            "cot": cot,
            "dataroma": holders,
        },
    )
    print(f"positioning cot={len(cot)} dataroma={len(holders)}", flush=True)


def cftc_rows() -> list[dict]:
    year = date.today().year
    body = None
    for candidate in (year, year - 1):
        body = fetch(f"https://www.cftc.gov/files/dea/history/fut_fin_txt_{candidate}.zip", timeout=90, raw=True)
        if body and body[:2] == b"PK":
            break
        body = None
    if not body:
        return []
    if len(body) > 40_000_000:
        print("cftc zip too large, skip", flush=True)
        return []
    wanted = (
        ("E-MINI S&P 500", "标普迷你"),
        ("NASDAQ-100", "纳指迷你"),
        ("MICRO E-MINI", ""),
        ("GOLD", "黄金"),
        ("BITCOIN", "比特币"),
    )
    rows: list[dict] = []
    with zipfile.ZipFile(io.BytesIO(body)) as archive:
        name = archive.namelist()[0]
        raw = archive.read(name).decode("utf-8", "replace")
    reader = csv.DictReader(io.StringIO(raw))
    fields = reader.fieldnames or []

    def norm(name: str) -> str:
        return name.lower().replace("_", " ")

    market_key = next((item for item in fields if "market" in norm(item) and "name" in norm(item)), "")
    date_key = next((item for item in fields if "yyyy-mm-dd" in norm(item)), "")
    long_key = next((item for item in fields if "lev money" in norm(item) and "long" in norm(item) and "all" in norm(item) and "change" not in norm(item) and "pct" not in norm(item)), "")
    short_key = next((item for item in fields if "lev money" in norm(item) and "short" in norm(item) and "all" in norm(item) and "change" not in norm(item) and "pct" not in norm(item)), "")
    if not (market_key and date_key and long_key and short_key):
        print(f"cftc headers unrecognized {fields[:8]}", flush=True)
        return []
    for record in reader:
        market = record.get(market_key) or ""
        upper = market.upper()
        if "MICRO" in upper or "OPTION" in upper:
            continue
        label = ""
        for needle, name_zh in wanted:
            if needle and needle in upper:
                label = name_zh
                break
        if not label:
            continue
        if "E-MINI S&P" in upper and "S&P" not in label and label != "标普迷你":
            continue
        try:
            long_pos = float(record[long_key].replace(",", ""))
            short_pos = float(record[short_key].replace(",", ""))
        except (ValueError, AttributeError):
            continue
        day = (record.get(date_key) or "")[:10]
        rows.append(
            {
                "date": day,
                "market": market.split(" - ")[0].strip(),
                "name_zh": label,
                "long": long_pos,
                "short": short_pos,
                "net": long_pos - short_pos,
            }
        )
    # 每个品种只留最近约一年，避免全年文件太大。
    grouped: dict[str, list[dict]] = {}
    for row in rows:
        grouped.setdefault(row["name_zh"], []).append(row)
    trimmed: list[dict] = []
    for name, items in grouped.items():
        items.sort(key=lambda item: item["date"])
        trimmed.extend(items[-60:])
        print(f"cftc {name} {len(items[-60:])}", flush=True)
    return trimmed


def dataroma_rows() -> list[dict] | None:
    body = fetch("https://www.dataroma.com/m/home.php", timeout=40)
    raw = text_of(body)
    if "dataroma" not in raw.lower() and "sym=" not in raw:
        return None
    rows: list[dict] = []
    for match in re.finditer(r"sym=([A-Z.]+)", raw):
        ticker = match.group(1)
        if ticker not in TICKERS:
            continue
        window = raw[max(0, match.start() - 80) : match.end() + 80]
        action = "持仓"
        if re.search(r"buy|add|增", window, re.I):
            action = "增持"
        elif re.search(r"sell|reduc", window, re.I):
            action = "减持"
        rows.append({"ticker": ticker, "name_zh": NAMES.get(ticker, ticker), "action": action})
    # 首页通常是经理列表，个股链接可能很少。空列表也算这次看过，不要用 None 触发保留旧文件之外的覆盖。
    dedup = []
    seen = set()
    for row in rows:
        if row["ticker"] in seen:
            continue
        seen.add(row["ticker"])
        dedup.append(row)
    return dedup


def write_sec(out: Path) -> None:
    filings_path = out / "filings.json"
    insiders_path = out / "insiders.json"
    state_path = out / "sec_state.json"
    previous_filings = load_json(filings_path)
    previous_insiders = load_json(insiders_path)
    state = load_json(state_path)
    mapping = cik_map()
    if len(mapping) < 8:
        keep(filings_path, "CIK 名单没取到")
        return
    filings = []
    insiders = []
    changed = False
    for ticker in stock_tickers():
        cik = mapping.get(ticker)
        if not cik:
            print(f"sec no cik {ticker}", flush=True)
            continue
        time.sleep(0.25)
        submission = sec_json(f"https://data.sec.gov/submissions/CIK{cik}.json")
        if not submission:
            old = next((row for row in previous_filings.get("rows") or [] if row.get("ticker") == ticker), None)
            if old:
                filings.append(old)
            continue
        recent = ((submission.get("filings") or {}).get("recent")) or {}
        forms = recent.get("form") or []
        dates = recent.get("filingDate") or []
        accessions = recent.get("accessionNumber") or []
        documents = recent.get("primaryDocument") or []
        latest = latest_periodic(forms, dates, accessions)
        prior = state.get(ticker) if isinstance(state.get(ticker), dict) else {}
        row = None
        if latest and prior.get("accession") == latest["accession"] and prior.get("facts"):
            row = prior["facts"]
        elif latest:
            time.sleep(0.25)
            facts = company_facts(cik, ticker)
            if facts:
                row = facts
                state[ticker] = {"accession": latest["accession"], "facts": facts}
                changed = True
            elif prior.get("facts"):
                row = prior["facts"]
        if row:
            filings.append(row)
        insiders.extend(form4_rows(ticker, cik, forms, dates, accessions, documents))
    if filings:
        save_json(filings_path, {"updated_at": now_iso(), "source": "sec-companyfacts", "rows": filings})
        print(f"filings n={len(filings)}", flush=True)
    else:
        keep(filings_path, "没有财报行")
    insiders.sort(key=lambda item: item.get("date") or "", reverse=True)
    if insiders or not previous_insiders.get("rows"):
        save_json(insiders_path, {"updated_at": now_iso(), "source": "sec-form4", "rows": insiders[:80]})
        print(f"insiders n={len(insiders)}", flush=True)
    if changed or filings:
        save_json(state_path, state)


def sec_json(url: str) -> dict | None:
    body = fetch(url, timeout=50)
    raw = text_of(body)
    if not raw.startswith("{"):
        return None
    try:
        payload = json.loads(raw)
    except json.JSONDecodeError:
        return None
    return payload if isinstance(payload, dict) else None


def latest_periodic(forms: list, dates: list, accessions: list) -> dict | None:
    for index, form in enumerate(forms):
        if form not in {"10-Q", "10-K", "20-F", "40-F", "6-K"}:
            continue
        if index >= len(accessions):
            continue
        return {"form": form, "filed": dates[index] if index < len(dates) else "", "accession": accessions[index]}
    return None


def company_facts(cik: str, ticker: str) -> dict | None:
    payload = sec_json(f"https://data.sec.gov/api/xbrl/companyfacts/CIK{cik}.json")
    if not payload:
        return None
    usgaap = ((payload.get("facts") or {}).get("us-gaap")) or {}
    ifrs = ((payload.get("facts") or {}).get("ifrs-full")) or {}
    revenue_facts = quarterly_facts(usgaap, ("Revenues", "RevenueFromContractWithCustomerExcludingAssessedTax", "SalesRevenueNet"))
    if not revenue_facts:
        revenue_facts = quarterly_facts(ifrs, ("Revenue",))
    eps_facts = quarterly_facts(usgaap, ("EarningsPerShareDiluted",))
    income_facts = quarterly_facts(usgaap, ("NetIncomeLoss",))
    if not income_facts:
        income_facts = quarterly_facts(ifrs, ("ProfitLoss",))
    ends = [item.get("end") or "" for item in (*revenue_facts, *eps_facts, *income_facts)]
    anchor = max(ends) if any(ends) else None
    revenue = pick_fact(revenue_facts, anchor)
    eps = pick_fact(eps_facts, anchor)
    income = pick_fact(income_facts, anchor)
    period = revenue or eps or income
    if not period:
        return {"ticker": ticker, "name_zh": NAMES.get(ticker, ticker), "period_end": None, "form": None, "filed": None, "revenue": None, "eps": None, "net_income": None}
    return {
        "ticker": ticker,
        "name_zh": NAMES.get(ticker, ticker),
        "period_end": period.get("end"),
        "form": period.get("form"),
        "filed": period.get("filed"),
        "revenue": None if revenue is None else revenue.get("val"),
        "eps": None if eps is None else eps.get("val"),
        "net_income": None if income is None else income.get("val"),
    }


def quarterly_facts(taxonomy: dict, names: tuple[str, ...]) -> list[dict]:
    found: list[dict] = []
    for name in names:
        concept = taxonomy.get(name) or {}
        units = concept.get("units") or {}
        series = units.get("USD") or units.get("USD/shares") or units.get("pure") or []
        for item in series:
            if not isinstance(item, dict):
                continue
            if (item.get("form") or "") not in {"10-Q", "10-K", "20-F", "40-F"}:
                continue
            end = item.get("end") or ""
            start = item.get("start") or ""
            if len(end) != 10 or len(start) != 10:
                continue
            span = (date.fromisoformat(end) - date.fromisoformat(start)).days
            if 80 <= span <= 100:
                found.append(item)
    return found


def pick_fact(facts: list[dict], end: str | None = None) -> dict | None:
    pool = [item for item in facts if item.get("end") == end] if end else facts
    if not pool:
        pool = facts
    if not pool:
        return None
    return max(pool, key=lambda item: (item.get("end") or "", item.get("filed") or ""))


def form4_rows(ticker: str, cik: str, forms: list, dates: list, accessions: list, documents: list) -> list[dict]:
    cutoff = (date.today() - timedelta(days=40)).isoformat()
    rows = []
    pulled = 0
    for index, form in enumerate(forms):
        if form != "4" or pulled >= 4:
            continue
        filed = dates[index] if index < len(dates) else ""
        if filed < cutoff:
            continue
        accession = accessions[index] if index < len(accessions) else ""
        document = documents[index] if index < len(documents) else ""
        if not accession or not document:
            continue
        pulled += 1
        time.sleep(0.2)
        accession_path = accession.replace("-", "")
        filename = document.split("/")[-1] or "ownership.xml"
        url = f"https://www.sec.gov/Archives/edgar/data/{int(cik)}/{accession_path}/{filename}"
        xml = text_of(fetch(url, timeout=30))
        if "<transactionShares>" not in xml and "<transactionAcquiredDisposedCode>" not in xml:
            continue
        owner = re.search(r"<rptOwnerName>([^<]+)</rptOwnerName>", xml)
        shares = re.search(r"<transactionShares>.*?<value>([0-9.]+)</value>", xml, re.S)
        code = re.search(r"<transactionAcquiredDisposedCode>.*?<value>([AD])</value>", xml, re.S)
        price = re.search(r"<transactionPricePerShare>.*?<value>([0-9.]+)</value>", xml, re.S)
        try:
            share_count = float(shares.group(1)) if shares else None
            px = float(price.group(1)) if price else None
        except ValueError:
            share_count = None
            px = None
        direction = "买入" if code and code.group(1) == "A" else "卖出" if code and code.group(1) == "D" else ""
        rows.append(
            {
                "ticker": ticker,
                "name_zh": NAMES.get(ticker, ticker),
                "date": filed,
                "owner": owner.group(1).strip() if owner else "",
                "direction": direction,
                "shares": share_count,
                "value": round(share_count * px, 0) if share_count and px else None,
                "url": url,
            }
        )
    return rows


STEPS = {
    "valuation": write_valuation,
    "sentiment": write_sentiment,
    "shorts": write_shorts,
    "tape": write_tape,
    "positioning": write_positioning,
    "sec": write_sec,
}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--out", required=True, help="json 目录")
    parser.add_argument("--only", default="", help="逗号分隔：valuation,sentiment,shorts,tape,positioning,sec")
    args = parser.parse_args()
    out = Path(args.out)
    out.mkdir(parents=True, exist_ok=True)
    chosen = [item.strip() for item in args.only.split(",") if item.strip()] or list(STEPS)
    for name in chosen:
        step = STEPS.get(name)
        if not step:
            print(f"unknown {name}", flush=True)
            continue
        print(f"== {name}", flush=True)
        try:
            step(out)
        except Exception as exc:  # noqa: BLE001
            print(f"{name} error {exc}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
