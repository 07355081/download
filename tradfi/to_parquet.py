"""JSON 产物 → Parquet 分块派生器(下载中转管道 · VPS 侧)。

契约(本机 rsync 拉取据此设计):
- 读取 tradfi/output/json/<module>/*.json,每个文件转一个 parquet。
- 输出布局:<outbox>/<module>/<EXCHANGE>/<EXCHANGE>_<SYMBOL>_<interval>.parquet
- 原子写:先写 <outbox>/.staging/<uuid>.parquet,写完 os.replace() 原子改名到最终路径
  (同一文件系统 rename 原子)。因此 outbox 下(除 .staging/ 外)出现的任何 *.parquet
  都是**完整文件**,本机拉取永不会拿到写一半的分块。无需 .done 标记。
- 列:原始行列(time/open/high/low/close/volume_usd 等)+ 常量元列
  (exchange/symbol/base_asset/sector/interval/form)+ ingested_at(本次派生时刻 ms,PIT/vintage)。
- 压缩:zstd(parquet 内建,已很小,本机 rsync 不必再 -z)。

日常只转源 JSON 有变化的文件。outbox 会被拉走并删除，进度记在
tradfi/.parquet_stamp.json，不进 outbox。整库重写必须显式加 --full。

用法:
  ./.venv/bin/python tradfi/to_parquet.py                  # 转全部模块
  ./.venv/bin/python tradfi/to_parquet.py --modules tradfi-price
  ./.venv/bin/python tradfi/to_parquet.py --outbox /root/outbox
  ./.venv/bin/python tradfi/to_parquet.py --full
  ./.venv/bin/python tradfi/to_parquet.py --stamp-only
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import time
import uuid
from pathlib import Path

import pyarrow as pa
import pyarrow.parquet as pq

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
import _watermark as WM  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parent
JSON_DIR = ROOT_DIR / "output" / "json"
DEFAULT_OUTBOX = Path("/root/outbox")
STAMP_PATH = ROOT_DIR / ".parquet_stamp.json"
MODULES = ["tradfi-price", "tradfi-oi", "tradfi-funding"]
META_KEYS = ["exchange", "symbol", "base_asset", "sector", "interval", "form"]


def load_stamp(path: Path) -> dict:
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    return data if isinstance(data, dict) else {}


def save_stamp(path: Path, stamp: dict) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(stamp, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")
    os.replace(tmp, path)


def src_sig(src: Path) -> list:
    st = src.stat()
    return [st.st_size, st.st_mtime_ns]


def _safe_seg(value: str) -> str:
    return "".join(c if (c.isalnum() or c in "._-") else "-" for c in (value or ""))


def convert_file(src: Path, module: str, outbox: Path, ingested_at: int) -> tuple[bool, int]:
    """转一个 json → parquet(原子)。返回 (是否写出, 行数)。"""
    try:
        doc = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, 0
    rows = doc.get("data") if isinstance(doc, dict) else doc
    if not isinstance(rows, list) or not rows:
        return False, 0

    table = pa.Table.from_pylist(rows)
    n = table.num_rows
    meta = {k: (doc.get(k) if isinstance(doc, dict) else None) for k in META_KEYS}
    for k in META_KEYS:
        table = table.append_column(k, pa.array([meta.get(k)] * n, type=pa.string()))
    table = table.append_column("ingested_at", pa.array([ingested_at] * n, type=pa.int64()))

    exchange = _safe_seg(str(meta.get("exchange") or "unknown"))
    dest_dir = outbox / module / exchange
    dest_dir.mkdir(parents=True, exist_ok=True)
    final = dest_dir / (src.stem + ".parquet")

    staging = outbox / ".staging"
    staging.mkdir(parents=True, exist_ok=True)
    tmp = staging / f"{uuid.uuid4().hex}.parquet"
    pq.write_table(table, tmp, compression="zstd")
    os.replace(tmp, final)  # 原子:此刻起 outbox 里这个分块才可见且完整
    return True, n


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modules", nargs="*", default=MODULES, help=f"默认全部:{MODULES}")
    ap.add_argument("--outbox", default=str(DEFAULT_OUTBOX))
    ap.add_argument("--json-dir", default=str(JSON_DIR))
    ap.add_argument("--full", action="store_true", help="忽略进度，重写全部 JSON。日常不要加")
    ap.add_argument("--stamp-only", action="store_true", help="只把当前 JSON 记成已导出，不写 parquet")
    args = ap.parse_args()

    outbox = Path(args.outbox)
    json_dir = Path(args.json_dir)
    ingested_at = int(time.time() * 1000)
    stamp_path = STAMP_PATH if json_dir == JSON_DIR else json_dir.parent / ".parquet_stamp.json"
    stamp = load_stamp(stamp_path)

    if args.stamp_only:
        marked = 0
        for module in args.modules:
            src_dir = json_dir / module
            if not src_dir.is_dir():
                continue
            for src in src_dir.glob("*.json"):
                try:
                    stamp[f"{module}/{src.name}"] = src_sig(src)
                except OSError:
                    continue
                marked += 1
        save_stamp(stamp_path, stamp)
        print(f"已记录 {marked} 个 JSON，未写 parquet。stamp={stamp_path}")
        return

    gate = WM.Gate(outbox)
    grand_files = grand_rows = grand_skipped = 0
    stopped = False
    for module in args.modules:
        if gate.blocked():
            print(f"[watermark BLOCK] {gate.status().reason};停止派生,剩余 JSON 留待下轮")
            stopped = True
            break
        src_dir = json_dir / module
        if not src_dir.is_dir():
            print(f"[{module}] 跳过(无目录 {src_dir})")
            continue
        files = sorted(src_dir.glob("*.json"))
        wrote = rows_sum = skipped = 0
        for i, src in enumerate(files):
            if i % 200 == 0 and gate.blocked():  # 大模块中途也复查,避免撑爆 outbox
                print(f"[watermark BLOCK] {gate.status().reason};中止 {module} 剩余派生")
                stopped = True
                break
            key = f"{module}/{src.name}"
            try:
                sig = src_sig(src)
            except OSError:
                continue
            if not args.full and stamp.get(key) == sig:
                skipped += 1
                continue
            ok, n = convert_file(src, module, outbox, ingested_at)
            if ok:
                stamp[key] = sig
                wrote += 1
                rows_sum += n
        save_stamp(stamp_path, stamp)
        grand_files += wrote
        grand_rows += rows_sum
        grand_skipped += skipped
        print(f"[{module}] 转出 {wrote}/{len(files)} 文件, 跳过未变 {skipped}, {rows_sum} 行 → {outbox / module}")
        if stopped:
            break

    print(f"\n合计:{grand_files} 个 parquet, 跳过未变 {grand_skipped}, {grand_rows} 行。outbox={outbox}"
          + ("  [因水位提前停止]" if stopped else ""))


if __name__ == "__main__":
    main()
