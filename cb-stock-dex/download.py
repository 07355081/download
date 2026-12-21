#!/usr/bin/env python3
"""Coinbase 在 Base 上发行的股票代币，DEX 日成交。

Dune query 9240982，表 dex.trades，链 Base。
一笔兑换只计一行。2026-10-28 及以前用冻结的原查询结果；
之后只统计合约前缀 0xb200、代号以 c 结尾的股票代币，不含 Aero CL。
"""
from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
OUT = HERE / "output" / "json"
HISTORY = HERE / "history" / "through_2026-10-28.json"
CUTOFF = "2026-10-28"

sys.path.insert(0, str(ROOT))
from _dune import add_common_args, run_module  # noqa: E402

QUERIES = {
    "cb_stock_dex": (
        9240982,
        "Base 上 Coinbase 股票代币的 DEX 日成交，按项目和版本拆开",
    ),
}


def _day(row: dict) -> str:
    return str(row.get("day") or "")[:10]


def splice_history(out_dir: Path) -> None:
    """原查询已删除。10 月 28 日及以前的行以冻结文件为准，避免每日重跑把旧图改掉。"""
    dest = out_dir / "cb_stock_dex.json"
    if not dest.is_file() or not HISTORY.is_file():
        print("[cb-stock-dex] 缺少结果或冻结历史，未拼接")
        return
    doc = json.loads(dest.read_text(encoding="utf-8"))
    frozen = json.loads(HISTORY.read_text(encoding="utf-8"))
    if isinstance(frozen, dict):
        frozen = frozen.get("data") or []
    kept = [row for row in frozen if isinstance(row, dict) and _day(row) <= CUTOFF]
    fresh = [
        row
        for row in (doc.get("data") or [])
        if isinstance(row, dict) and _day(row) > CUTOFF
    ]
    data = kept + fresh
    data.sort(key=lambda row: (_day(row), str(row.get("project")), str(row.get("version"))))
    doc["data"] = data
    doc["row_count"] = len(data)
    doc["history_cutoff"] = CUTOFF
    dest.write_text(json.dumps(doc, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    last = _day(data[-1]) if data else "-"
    print(f"[cb-stock-dex] 已接上 rows={len(data)} kept={len(kept)} fresh={len(fresh)} last={last}")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--only", default=None, choices=sorted(QUERIES))
    parser.add_argument("--out", default=str(OUT))
    add_common_args(parser, default_max_age_hours=30.0)
    args = parser.parse_args()
    run_module("cb-stock-dex", QUERIES, args, Path(args.out), ROOT)
    splice_history(Path(args.out))


if __name__ == "__main__":
    main()
