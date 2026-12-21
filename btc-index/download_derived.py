#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""btc-index 派生指标:MVRV Z-Score 与 SSR(稳定币供应比)。

为什么需要这个脚本:
    glassnode 会员到期后, 001_mvrv-z-score 与 066_stablecoin-supply-ratio-ssr
    分别停在 2026-06-15 和 2026-03-21, 首页两个 tile 长期显示几个月前的数字。
    这两个指标用免费源可以重建, 因此不再依赖 glassnode:

    MVRV Z-Score —— 取 bitcoin-data.com(BGeometrics) 的成品值。
        本来想用 CoinMetrics 自算, 但 CapRealUSD(已实现市值)属付费指标;
        改用 市值/MVRV 反推已实现市值算出来的 Z 与主流口径差约 11%,
        而且 2010 年那几天样本太少会让标准差趋零、Z 值冲到 20 以上。
        BGeometrics 直接给成品, 口径与 Glassnode 一致, 只是历史从 2022-08 起,
        涵盖 2022 熊底到本轮牛市, 做历史分位够用。

    SSR —— BTC 市值(CoinMetrics community 免费档) / 稳定币总市值(本地 stablecoin 管线)。

    ETH MVRV Z-Score —— Glassnode 停在 2026-06-15。2015-07-30 到这一天仍用
        history/201_eth-mvrv-z-score.json 里的原序列。之后接 bitcoin-data.com
        的 /v1/eth-mvrv-zscore。免费档不含最近 7 天。直接覆盖页面正在读的
        glassnode/201_eth-mvrv-z-score.json。不要把这个文件放进
        output/json/glassnode/:那一目录一旦只有残缺文件,拷贝会把其余
        Glassnode 图整目录删掉。

输出沿用 Coinglass 的信封格式写进 btc-index/output/json/coinglass/,
文件名与前端 catalog 的 slug 对齐;前端在 btc-index-catalog.ts 里把
glassnode/001_mvrv-z-score 与 glassnode/066_stablecoin-supply-ratio-ssr
别名到这两个文件, 首页、报告页、估值面板会一起切过来。

另外 11 个单值指标同样停更。冻结日及之前仍用 Glassnode 原值,
之后接 bitcoin-data.com 免费档。冻结日当天两边相差超过 15% 就不拼接,
整段改用新源,避免单位不同接出台阶。不要写进 output/json/glassnode/。
/v1/profit-loss 的字段不是供应占比(数值会到几千),不接入。

用法:
    python btc-index/download_derived.py [--only mvrv-z|ssr|eth-mvrv|sopr|...] [--dry-run]
"""
from __future__ import annotations

import argparse
import json
import sys
import urllib.error
import urllib.request
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

SCRIPT_DIR = Path(__file__).resolve().parent
REPO_ROOT = SCRIPT_DIR.parent
OUT_DIR = SCRIPT_DIR / "output" / "json" / "coinglass"
STABLECOIN_JSON = REPO_ROOT / "stablecoin" / "output" / "json" / "stablecoins_marketcap.json"

BGEO_MVRVZ_URL = "https://bitcoin-data.com/v1/mvrv-zscore"
ETH_MVRV_URL = "https://bitcoin-data.com/v1/eth-mvrv-zscore"
ETH_HISTORY = SCRIPT_DIR / "history" / "201_eth-mvrv-z-score.json"
# Glassnode 会员停更的最后一天。这一天及之前保留原值,避免口径切换出现台阶。
ETH_GLASSNODE_LAST = "2026-06-15"
ETH_MIN_POINTS = 4000
ETH_MIN_NEW_POINTS = 30
COINMETRICS_URL = (
    "https://community-api.coinmetrics.io/v4/timeseries/asset-metrics"
    "?assets=btc&metrics=CapMrktCurUSD&frequency=1d&page_size=10000"
)
USER_AGENT = "btc-index-derived/1.0"
HTTP_TIMEOUT = 60

# 产出健全性下限。低于这个点数说明上游给的是残缺响应, 不覆盖既有文件。
MIN_POINTS = 300
# 冻结日当天相对差超过这个比例就整段改用新源。
SPLICE_REL_TOL = 0.15
BGEO_BASE = "https://bitcoin-data.com/v1/"
BGEO_META_KEYS = {"d", "unixTs", "unix_ts", "date", "time"}

# name, 输出文件, Glassnode 文件, 路径, 冻结日, BGeometrics 字段, Glassnode 对象字段
SPLICE_SPECS: list[tuple[str, str, str, str, str, str | None, str | None]] = [
    ("sopr", "sopr.json", "031_sopr.json", "sopr", "2026-03-21", None, "aggregated"),
    ("mvrv", "mvrv-ratio.json", "002_mvrv-ratio.json", "mvrv", "2026-03-21", None, None),
    ("sth-mvrv", "sth-mvrv.json", "036_sth-mvrv.json", "sth-mvrv", "2026-03-21", None, None),
    ("lth-mvrv", "lth-mvrv.json", "011_lth-mvrv.json", "lth-mvrv", "2026-03-21", None, None),
    ("sth-nupl", "sth-nupl.json", "037_sth-nupl.json", "nupl-sth", "2026-03-21", None, None),
    ("lth-nupl", "lth-nupl.json", "010_lth-nupl.json", "nupl-lth", "2026-03-21", None, None),
    ("nrpl", "net-realized-profit-loss.json", "029_net-realized-profit-loss.json", "nrpl-btc", "2026-03-21", None, None),
    ("asopr", "asopr.json", "033_asopr.json", "asopr", "2026-06-15", None, None),
    ("realized-price", "realized-price.json", "004_realized-price.json", "realized-price", "2026-06-15", None, None),
    (
        "median-realized-price",
        "median-realized-price.json",
        "027_median-realized-price.json",
        "median-realized-price",
        "2026-03-21",
        "medianRealizedPrice",
        None,
    ),
    ("aviv", "aviv.json", "005_aviv.json", "aviv", "2026-03-21", "aviv", None),
]


def http_get_json(url: str, retries: int = 3) -> Any:
    last_err: Exception | None = None
    for attempt in range(1, retries + 1):
        req = urllib.request.Request(
            url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
        )
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                return json.load(resp)
        except urllib.error.HTTPError as e:
            last_err = e
            # 429 会计入免费档配额, 不再重试。
            if e.code == 429 or attempt >= retries:
                break
        except (urllib.error.URLError, TimeoutError, json.JSONDecodeError, OSError) as e:
            last_err = e
            if attempt >= retries:
                break
    raise RuntimeError(f"GET {url} failed after {retries} attempts: {last_err}")


def day_to_ms(day: str) -> int | None:
    try:
        dt = datetime.strptime(day[:10], "%Y-%m-%d").replace(tzinfo=timezone.utc)
    except ValueError:
        return None
    return int(dt.timestamp() * 1000)


def write_envelope(path: Path, source: str, points: list[tuple[str, float]]) -> None:
    """按 Coinglass 信封格式落盘(前端 parseCoinglassEnvelope 直接吃这个结构)。"""
    points = sorted(points, key=lambda p: p[0])
    time_list: list[int] = []
    data_list: list[dict[str, float]] = []
    for day, value in points:
        ms = day_to_ms(day)
        if ms is None:
            continue
        time_list.append(ms)
        data_list.append({"value": value})

    payload = {
        "code": "0",
        "msg": "success",
        # 保留真实来源:文件放在 coinglass/ 目录只是沿用前端既有的目录约定。
        "source": source,
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "data": {"time_list": time_list, "data_list": data_list},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(payload, ensure_ascii=False), encoding="utf-8")
    tmp.replace(path)
    print(f"  wrote {path.name}  points={len(data_list)}  last={points[-1][0]}={points[-1][1]:.4f}")


def build_mvrv_z() -> list[tuple[str, float]]:
    rows = http_get_json(BGEO_MVRVZ_URL)
    if not isinstance(rows, list):
        raise RuntimeError("bitcoin-data.com returned a non-list payload")
    out: list[tuple[str, float]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("d") or "")[:10]
        raw = row.get("mvrvZscore")
        if not day or raw is None:
            continue
        try:
            out.append((day, float(raw)))
        except (TypeError, ValueError):
            continue
    return out


def load_stablecoin_totals() -> dict[str, float]:
    if not STABLECOIN_JSON.is_file():
        raise RuntimeError(f"stablecoin json not found: {STABLECOIN_JSON}")
    payload = json.loads(STABLECOIN_JSON.read_text(encoding="utf-8"))
    rows = payload.get("data") if isinstance(payload, dict) else payload
    if not isinstance(rows, list):
        raise RuntimeError("stablecoin json has no data array")
    out: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("time") or "")[:10]
        total = row.get("all_stablecoins")
        if not day or total is None:
            continue
        try:
            total = float(total)
        except (TypeError, ValueError):
            continue
        if total > 0:
            out[day] = total
    return out


def build_ssr() -> list[tuple[str, float]]:
    payload = http_get_json(COINMETRICS_URL)
    rows = payload.get("data") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        raise RuntimeError("CoinMetrics returned no data array")

    market_cap: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("time") or "")[:10]
        raw = row.get("CapMrktCurUSD")
        if not day or raw is None:
            continue
        try:
            value = float(raw)
        except (TypeError, ValueError):
            continue
        if value > 0:
            market_cap[day] = value

    stablecoins = load_stablecoin_totals()
    # SSR 只在两边都有数据的日子有定义;稳定币序列从 2017-11 起, 因此天然从那时开始。
    out = [
        (day, market_cap[day] / stablecoins[day])
        for day in sorted(market_cap.keys() & stablecoins.keys())
    ]
    return out


def build_eth_mvrv_series() -> list[dict[str, float | int]]:
    if not ETH_HISTORY.is_file():
        raise RuntimeError(f"missing ETH MVRV history: {ETH_HISTORY}")
    base = json.loads(ETH_HISTORY.read_text(encoding="utf-8"))
    rows = base.get("series") if isinstance(base, dict) else None
    if not isinstance(rows, list) or not rows:
        raise RuntimeError("ETH MVRV history has no series")

    kept: list[dict[str, float | int]] = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        try:
            ts = int(row["t"])
            value = float(row["v"])
        except (KeyError, TypeError, ValueError):
            continue
        day = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")
        if day <= ETH_GLASSNODE_LAST:
            kept.append({"t": ts, "v": value})
    if not kept:
        raise RuntimeError("ETH MVRV history is empty after the cutoff filter")
    last_day = datetime.fromtimestamp(int(kept[-1]["t"]), timezone.utc).strftime("%Y-%m-%d")
    if last_day != ETH_GLASSNODE_LAST:
        raise RuntimeError(f"ETH MVRV history ends on {last_day}, expected {ETH_GLASSNODE_LAST}")

    fresh = http_get_json(ETH_MVRV_URL)
    if not isinstance(fresh, list):
        raise RuntimeError("bitcoin-data.com eth-mvrv-zscore returned a non-list payload")
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    added = 0
    for row in fresh:
        if not isinstance(row, dict):
            continue
        day = str(row.get("d") or "")[:10]
        raw = row.get("ethMvrvZscore")
        if not day or raw is None or day <= ETH_GLASSNODE_LAST or day >= today:
            continue
        try:
            value = float(raw)
            ts = int(row["unixTs"]) if row.get("unixTs") is not None else day_to_ms(day)
        except (TypeError, ValueError):
            continue
        if ts is None:
            continue
        # bitcoin-data.com 的 unixTs 是秒; day_to_ms 返回毫秒,这里统一成秒。
        if ts > 10_000_000_000:
            ts //= 1000
        kept.append({"t": ts, "v": value})
        added += 1
    if added < ETH_MIN_NEW_POINTS:
        raise RuntimeError(f"only {added} ETH MVRV points after {ETH_GLASSNODE_LAST}")
    kept.sort(key=lambda row: int(row["t"]))
    if len(kept) < ETH_MIN_POINTS:
        raise RuntimeError(f"only {len(kept)} ETH MVRV points (< {ETH_MIN_POINTS})")
    return kept


def eth_output_paths() -> list[Path]:
    """页面读 glassnode 这份。不要写进 output/json/glassnode,避免残缺目录被整目录同步删掉。"""
    paths = [SCRIPT_DIR / "output" / "eth-mvrv-z-score.json"]
    for candidate in (
        Path("/root/dashboard/public/json/btc-index/glassnode/201_eth-mvrv-z-score.json"),
        REPO_ROOT.parent / "data-dashboard" / "public" / "json" / "btc-index" / "glassnode" / "201_eth-mvrv-z-score.json",
    ):
        if candidate.parent.is_dir():
            paths.append(candidate)
    return paths


def write_eth_mvrv(series: list[dict[str, float | int]]) -> None:
    payload = {
        "rank": 201,
        "name": "ETH MVRV Z Score",
        "source": "glassnode through 2026-06-15 + bitcoin-data.com (BGeometrics)",
        "generated_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "series": series,
    }
    text = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    last = series[-1]
    last_day = datetime.fromtimestamp(int(last["t"]), timezone.utc).strftime("%Y-%m-%d")
    for path in eth_output_paths():
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(path.suffix + ".tmp")
        tmp.write_text(text, encoding="utf-8")
        tmp.replace(path)
        print(f"  wrote {path}  points={len(series)}  last={last_day}={float(last['v']):.4f}")


def ts_to_day(ts: int) -> str:
    if ts > 10_000_000_000:
        ts //= 1000
    return datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d")


def glassnode_number(raw: Any, field: str | None) -> float | None:
    if isinstance(raw, str):
        text = raw.strip()
        if text.startswith("{") and text.endswith("}"):
            try:
                raw = json.loads(text)
            except json.JSONDecodeError:
                return None
        else:
            try:
                return float(text)
            except ValueError:
                return None
    if isinstance(raw, dict):
        if field and field in raw:
            raw = raw[field]
        elif "aggregated" in raw:
            raw = raw["aggregated"]
        elif "v" in raw:
            raw = raw["v"]
        else:
            return None
        return glassnode_number(raw, None)
    if isinstance(raw, bool) or not isinstance(raw, (int, float)):
        return None
    return float(raw)


def find_glassnode_history(filename: str) -> Path:
    candidates = [
        Path("/root/dashboard/public/json/btc-index/glassnode") / filename,
        REPO_ROOT.parent / "data-dashboard" / "public" / "json" / "btc-index" / "glassnode" / filename,
    ]
    for path in candidates:
        if path.is_file():
            return path
    raise RuntimeError(f"glassnode history not found: {filename}")


def load_glassnode_points(filename: str, field: str | None) -> dict[str, float]:
    path = find_glassnode_history(filename)
    payload = json.loads(path.read_text(encoding="utf-8"))
    rows = payload.get("series") if isinstance(payload, dict) else None
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"{filename} has no series")
    out: dict[str, float] = {}
    for row in rows:
        if not isinstance(row, dict) or "t" not in row:
            continue
        try:
            day = ts_to_day(int(row["t"]))
        except (TypeError, ValueError, OSError):
            continue
        value = glassnode_number(row.get("v"), field)
        if value is None:
            continue
        out[day] = value
    if not out:
        raise RuntimeError(f"{filename} has no numeric points")
    return out


def bgeo_points(path: str, preferred: str | None) -> tuple[list[tuple[str, float]], str]:
    """免费档每天只打一次, 不重试。返回按日期排序的点和实际取值字段。"""
    rows = http_get_json(f"{BGEO_BASE}{path}", retries=1)
    if not isinstance(rows, list) or not rows:
        raise RuntimeError(f"{path} returned no rows")
    key = preferred
    out: list[tuple[str, float]] = []
    today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
    for row in rows:
        if not isinstance(row, dict):
            continue
        day = str(row.get("d") or "")[:10]
        if not day or day > today:
            continue
        if key is None:
            nums = [
                (name, float(value))
                for name, value in row.items()
                if name not in BGEO_META_KEYS and isinstance(value, (int, float)) and not isinstance(value, bool)
            ]
            if len(nums) != 1:
                raise RuntimeError(f"{path} value field is ambiguous: {[name for name, _ in nums]}")
            key = nums[0][0]
        raw = row.get(key)
        if raw is None:
            continue
        try:
            out.append((day, float(raw)))
        except (TypeError, ValueError):
            continue
    if not key or not out:
        raise RuntimeError(f"{path} produced no points")
    out.sort(key=lambda item: item[0])
    return out, key


def values_close(old: float, new: float) -> bool:
    scale = max(abs(old), abs(new), 1e-12)
    return abs(new - old) / scale <= SPLICE_REL_TOL


def build_spliced(spec: tuple[str, str, str, str, str, str | None, str | None]) -> tuple[list[tuple[str, float]], str]:
    name, _filename, glass_file, path, cutoff, bgeo_key, glass_field = spec
    history = load_glassnode_points(glass_file, glass_field)
    fresh, used_key = bgeo_points(path, bgeo_key)
    fresh_by_day = dict(fresh)
    print(f"  [{name}] bgeo field {used_key}, last={fresh[-1][0]}")
    if cutoff not in history or cutoff not in fresh_by_day:
        raise RuntimeError(f"{name} missing {cutoff} on one side")
    old = history[cutoff]
    new = fresh_by_day[cutoff]
    if fresh[-1][0] <= cutoff:
        raise RuntimeError(f"{name} bgeo ends on {fresh[-1][0]}, not past {cutoff}")
    if values_close(old, new):
        points = [(day, value) for day, value in sorted(history.items()) if day <= cutoff]
        points.extend((day, value) for day, value in fresh if day > cutoff)
        source = f"glassnode through {cutoff} + bitcoin-data.com (BGeometrics)"
        print(f"  splice {cutoff}: glassnode={old:.6g} bgeo={new:.6g}")
    else:
        points = fresh
        source = "bitcoin-data.com (BGeometrics); not spliced (scale mismatch vs Glassnode)"
        print(f"  no splice {cutoff}: glassnode={old:.6g} bgeo={new:.6g}")
    return points, source


def run_splices(selected: set[str] | None, dry_run: bool) -> list[str]:
    failed: list[str] = []
    for spec in SPLICE_SPECS:
        name = spec[0]
        if selected is not None and name not in selected:
            continue
        filename = spec[1]
        print(f"[{name}] bitcoin-data.com/v1/{spec[3]} cutoff {spec[4]}")
        try:
            points, source = build_spliced(spec)
        except (RuntimeError, OSError, ValueError) as e:
            print(f"  [ERROR] {e}")
            failed.append(name)
            continue
        if len(points) < MIN_POINTS:
            print(f"  [ERROR] only {len(points)} points (< {MIN_POINTS}); refusing to overwrite")
            failed.append(name)
            continue
        if dry_run:
            print(f"  [dry-run] {len(points)} points, last={points[-1]} source={source}")
            continue
        write_envelope(OUT_DIR / filename, source, points)
    return failed


TARGETS = {
    "mvrv-z": ("mvrv-z-score.json", "bitcoin-data.com (BGeometrics)", build_mvrv_z),
    "ssr": (
        "stablecoin-supply-ratio-ssr.json",
        "CoinMetrics community (BTC market cap) / DefiLlama (stablecoin supply)",
        build_ssr,
    ),
}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    splice_names = [spec[0] for spec in SPLICE_SPECS]
    parser.add_argument("--only", choices=[*sorted(TARGETS), *splice_names, "eth-mvrv"], default=None)
    parser.add_argument("--dry-run", action="store_true", help="只取数与校验,不落盘")
    args = parser.parse_args()

    names = [args.only] if args.only else sorted(TARGETS)
    if args.only == "eth-mvrv" or args.only in splice_names:
        names = []
    failed: list[str] = []

    for name in names:
        filename, source, builder = TARGETS[name]
        print(f"[{name}] {source}")
        try:
            points = builder()
        except (RuntimeError, OSError, ValueError) as e:
            print(f"  [ERROR] {e}")
            failed.append(name)
            continue
        if len(points) < MIN_POINTS:
            # 宁可留着旧文件也不要用残缺数据把好数据覆盖掉。
            print(f"  [ERROR] only {len(points)} points (< {MIN_POINTS}); refusing to overwrite")
            failed.append(name)
            continue
        if args.dry_run:
            print(f"  [dry-run] {len(points)} points, last={points[-1]}")
            continue
        write_envelope(OUT_DIR / filename, source, points)

    if args.only is None or args.only == "eth-mvrv":
        print("[eth-mvrv] glassnode through 2026-06-15 + bitcoin-data.com (BGeometrics)")
        try:
            series = build_eth_mvrv_series()
        except (RuntimeError, OSError, ValueError) as e:
            print(f"  [ERROR] {e}")
            failed.append("eth-mvrv")
        else:
            last = series[-1]
            last_day = datetime.fromtimestamp(int(last["t"]), timezone.utc).strftime("%Y-%m-%d")
            if args.dry_run:
                print(f"  [dry-run] {len(series)} points, last={last_day}={float(last['v']):.4f}")
            else:
                write_eth_mvrv(series)

    splice_selected = None if args.only is None else ({args.only} if args.only in splice_names else set())
    if splice_selected is None or splice_selected:
        failed.extend(run_splices(splice_selected, args.dry_run))

    if failed:
        raise SystemExit(f"[FATAL] failed: {', '.join(failed)}")


if __name__ == "__main__":
    main()
