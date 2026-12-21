"""JSON 产物 → Parquet 分块派生器(下载中转管道 · VPS 侧,非 coinglass/tradfi 的杂项模块)。

不传 --modules 时,扫描仓库下每个含 output/json 的目录。
coinglass-history 与 tradfi 有自己的 to_parquet,这里排除,避免整库再转一遍。
契约与 coinglass-history/to_parquet.py、tradfi/to_parquet.py 一致(本机 pull_outbox.sh 零改动):
- 递归读取 <module>/output/json/**/*.json,每个可表格化的文件转一个 parquet。
- 输出布局:<outbox>/<module>/<相对 output/json 的子路径>.parquet
  (保留 btc-index/coinglass/ 这类子目录,便于本机湖按模块归位)。
- 原子写:先写 <outbox>/.staging/<uuid>.parquet,写完 os.replace() 原子改名到最终路径。

这些模块 json 顶层统一是 {code?,msg?,...,data:...},data 结构分几类,自动识别(见 _extract_rows):
  A) data 为 list[dict] —— options / stablecoin / mining-shutdown-price(时间序列/快照,直取)。
  B) data 为 {time_list:[...], data_list:[dict,...]} 并行数组 —— btc-index/coinglass 指标,zip 成
     每行 {time: time_list[i], **data_list[i]}。
  C) data 为 {time_list, price_list, data_map:{k:[...]}} 宽表 —— pivot 成长表(与 coinglass 同款兜底)。
  D) data 为 {rows:[dict,...]} —— cex 风格宽表(此处备用)。
  其余(如 crypto-treasuries 的嵌套 overview/entity dict、index.json)非表格,返回 None 优雅跳过,
  json 仍照常经 copy_to_dashboard 上网页,只是不进 parquet 湖。

列:原始行列 + 常量元列(module + source(相对 stem) + doc 顶层其余标量键)+ ingested_at(派生时刻 ms,PIT)。
压缩:zstd。

日常只转源 JSON 有变化的文件。outbox 会被拉走并删除，进度记在
.parquet_stamp_misc.json，不进 outbox。整库重写必须显式加 --full。

用法:
  ./.venv/bin/python to_parquet_misc.py
  ./.venv/bin/python to_parquet_misc.py --modules options stablecoin
  ./.venv/bin/python to_parquet_misc.py --outbox /root/outbox
  ./.venv/bin/python to_parquet_misc.py --full
  ./.venv/bin/python to_parquet_misc.py --stamp-only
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

sys.path.insert(0, str(Path(__file__).resolve().parent))
import _watermark as WM  # noqa: E402

ROOT_DIR = Path(__file__).resolve().parent
DEFAULT_OUTBOX = Path("/root/outbox")
STAMP_PATH = ROOT_DIR / ".parquet_stamp_misc.json"
# 这两套有专用 to_parquet,且 CoinGlass 全量会撑满根分区。发现模块时排除。
EXCLUDE_MODULES = frozenset({"coinglass-history", "tradfi", "data-lake"})

# 一个 JSON 里常见的表格字段。data 已由 _extract_rows 处理。
ROW_KEYS = (
    "rows",
    "series",
    "history",
    "days",
    "weeks",
    "months",
    "filings",
    "snapshots",
    "points",
    "returns",
    "ranking",
)

# 部分模块 output/json 里有"带日期归档 + 稳定 latest"两份(如 options 的 dvol_*_YYYYMMDD_* 与
# dvol_*_latest_*):dashboard/量化只认稳定 latest,归档逐日变名会污染 parquet 湖,故只挑 latest。
MODULE_INCLUDE_GLOBS: dict[str, str] = {
    "options": "*_latest_*.json",
}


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


def _jsonify_nested(row: dict) -> dict:
    """行内嵌套 dict/list 值就地转 JSON 字符串,保证能塞进 parquet 的标量列。"""
    out = {}
    for k, v in row.items():
        out[k] = json.dumps(v, ensure_ascii=False) if isinstance(v, (dict, list)) else v
    return out


def discover_modules(root: Path) -> list[str]:
    """含 output/json 的一级目录。排除已有专用 parquet 管道的大模块。"""
    found: list[str] = []
    for child in sorted(root.iterdir()):
        if not child.is_dir() or child.name.startswith(".") or child.name in EXCLUDE_MODULES:
            continue
        if (child / "output" / "json").is_dir():
            found.append(child.name)
    return found


def _positional_rows(data: list) -> list[dict] | None:
    first = data[0]
    if not isinstance(first, (list, tuple)):
        return None
    ncol = len(first)
    cols = (
        ["date", "open", "high", "low", "close"]
        if ncol == 5
        else [f"c{i}" for i in range(ncol)]
    )
    rows = [
        {cols[i]: (row[i] if i < len(row) else None) for i in range(len(cols))}
        for row in data
        if isinstance(row, (list, tuple))
    ]
    return rows or None


def _extract_rows(doc: dict) -> list[dict] | None:
    """按 doc 结构识别行:A)data 列表 / B)time_list+data_list 并行 / C)宽表 pivot / D)data.rows。"""
    data = doc.get("data")

    # A) data 直接是行列表
    if isinstance(data, list):
        if not data:
            return None
        first = data[0]
        if isinstance(first, dict):
            return data
        # A') 位置数组行(options DVOL:[date,open,high,low,close];其余按 c0..cn 兜底)
        return _positional_rows(data)

    if isinstance(data, dict):
        # C) coinglass 同款宽表 {time_list, price_list, data_map}
        if "time_list" in data and "data_map" in data:
            time_list = data.get("time_list") or []
            price_list = data.get("price_list") or []
            data_map = data.get("data_map") or {}
            rows = []
            for idx, t in enumerate(time_list):
                price = price_list[idx] if idx < len(price_list) else None
                for ex, vals in data_map.items():
                    v = vals[idx] if isinstance(vals, list) and idx < len(vals) else None
                    if v is None:
                        continue
                    rows.append({"time": t, "exchange": ex, "value": v, "price": price})
            return rows or None

        # B) btc-index 并行数组 {time_list, data_list}
        if "time_list" in data and "data_list" in data:
            time_list = data.get("time_list") or []
            data_list = data.get("data_list") or []
            rows = []
            for idx, item in enumerate(data_list):
                t = time_list[idx] if idx < len(time_list) else None
                if isinstance(item, dict):
                    rows.append({"time": t, **item})
                else:
                    rows.append({"time": t, "value": item})
            return rows or None

        # D) cex 风格宽表 {rows:[...]}(备用)
        rows_src = data.get("rows")
        if isinstance(rows_src, list) and rows_src and isinstance(rows_src[0], dict):
            return rows_src

    return None


def _row_sets(doc: dict) -> list[tuple[str, list[dict]]]:
    """一个 JSON 里能落成表的全部列表。已识别的 data 表优先,不再拆它的内层。"""
    primary = _extract_rows(doc)
    if primary:
        return [("", primary)]
    found: list[tuple[str, list]] = []

    def take(path: str, value: object) -> None:
        if not isinstance(value, list) or not value:
            return
        if isinstance(value[0], dict):
            found.append((path, value))
            return
        positional = _positional_rows(value)
        if positional:
            found.append((path, positional))

    def walk(obj: dict, prefix: str, depth: int) -> None:
        if depth > 2:
            return
        for key, value in obj.items():
            path = f"{prefix}.{key}" if prefix else str(key)
            if isinstance(value, list):
                take(path, value)
            elif (
                isinstance(value, dict)
                and len(value) >= 2
                and all(isinstance(item, dict) for item in value.values())
            ):
                # 日期或代码做键的表，例如 {"2026-07-23": {...}}。
                mapped = []
                for item_key, item in value.items():
                    row = {"key": item_key}
                    row.update(item)
                    mapped.append(row)
                found.append((path, mapped))
            elif isinstance(value, dict):
                walk(value, path, depth + 1)

    for key in ROW_KEYS:
        if key in doc:
            take(key, doc.get(key))
    walk(doc, "", 0)
    # 同一列表可能既被点名又被 walk 收到。按对象身份去掉重复。
    seen: set[int] = set()
    unique: list[tuple[str, list]] = []
    for path, rows in found:
        marker = id(rows)
        if marker in seen:
            continue
        seen.add(marker)
        unique.append((path, rows))
    if unique:
        return unique
    # 没有序列时，把当页快照收成一行，避免只含 live/最新价的文件被丢掉。
    flat: dict = {}
    for key, value in doc.items():
        if isinstance(value, (str, int, float, bool)) or value is None:
            flat[key] = value
        elif isinstance(value, dict) and value and all(
            not isinstance(item, (dict, list)) for item in value.values()
        ):
            for inner_key, inner in value.items():
                flat[f"{key}_{inner_key}"] = inner
        elif isinstance(value, (dict, list)):
            flat[key] = value
    return [("__snapshot", [flat])] if flat else []


def _write_table(
    rows: list[dict],
    module: str,
    rel: Path,
    suffix: str,
    doc: dict,
    outbox: Path,
    ingested_at: int,
) -> tuple[bool, int]:
    rows = [_jsonify_nested(row) for row in rows if isinstance(row, dict)]
    if not rows:
        return False, 0
    try:
        table = pa.Table.from_pylist(rows)
    except (pa.lib.ArrowInvalid, pa.lib.ArrowTypeError):
        rows = [{k: (v if v is None else str(v)) for k, v in row.items()} for row in rows]
        table = pa.Table.from_pylist(rows)
    n = table.num_rows
    source = rel.with_suffix("").as_posix()
    if suffix:
        source = f"{source}__{suffix}"
    meta = {"module": module, "source": source}
    for key, value in doc.items():
        if key in ("data", "snapshots", "code", "msg"):
            continue
        if isinstance(value, (str, int, float)) or value is None:
            meta[key] = value
    existing_cols = set(table.schema.names)
    for key, value in meta.items():
        if key in existing_cols:
            continue
        table = table.append_column(key, pa.array([str(value) if value is not None else None] * n, type=pa.string()))
    if "ingested_at" not in existing_cols:
        table = table.append_column("ingested_at", pa.array([ingested_at] * n, type=pa.int64()))

    dest_dir = outbox / module / rel.parent
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem = rel.stem if not suffix else f"{rel.stem}__{_safe_seg(suffix)}"
    final = dest_dir / f"{stem}.parquet"
    staging = outbox / ".staging"
    staging.mkdir(parents=True, exist_ok=True)
    tmp = staging / f"{uuid.uuid4().hex}.parquet"
    pq.write_table(table, tmp, compression="zstd")
    os.replace(tmp, final)
    return True, n


def convert_file(src: Path, module: str, rel: Path, outbox: Path, ingested_at: int) -> tuple[bool, int]:
    """转一个 json → 一张或多张 parquet(原子)。返回 (是否写出, 行数)。"""
    try:
        doc = json.loads(src.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return False, 0
    if not isinstance(doc, dict):
        return False, 0
    sets = _row_sets(doc)
    if not sets:
        return False, 0
    wrote = rows_sum = 0
    for suffix, rows in sets:
        ok, nrows = _write_table(rows, module, rel, suffix, doc, outbox, ingested_at)
        if ok:
            wrote += 1
            rows_sum += nrows
    return wrote > 0, rows_sum


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--modules", nargs="*", default=None, help="不传则扫描全部含 output/json 的模块")
    ap.add_argument("--outbox", default=str(DEFAULT_OUTBOX))
    ap.add_argument("--root", default=str(ROOT_DIR))
    ap.add_argument("--full", action="store_true", help="忽略进度，重写全部 JSON。日常不要加")
    ap.add_argument("--stamp-only", action="store_true", help="只把当前 JSON 记成已导出，不写 parquet")
    args = ap.parse_args()

    outbox = Path(args.outbox)
    root = Path(args.root)
    modules = args.modules or discover_modules(root)
    if not args.modules:
        print(f"发现 {len(modules)} 个含 output/json 的模块(已排除 coinglass-history、tradfi)")
    ingested_at = int(time.time() * 1000)
    stamp_path = root / ".parquet_stamp_misc.json" if root != ROOT_DIR else STAMP_PATH
    stamp = load_stamp(stamp_path)

    if args.stamp_only:
        marked = 0
        for module in modules:
            src_dir = root / module / "output" / "json"
            if not src_dir.is_dir():
                continue
            for src in src_dir.rglob(MODULE_INCLUDE_GLOBS.get(module, "*.json")):
                rel = src.relative_to(src_dir).as_posix()
                try:
                    stamp[f"{module}/{rel}"] = src_sig(src)
                except OSError:
                    continue
                marked += 1
        save_stamp(stamp_path, stamp)
        print(f"已记录 {marked} 个 JSON，未写 parquet。stamp={stamp_path}")
        return

    gate = WM.Gate(outbox)
    grand_files = grand_rows = grand_unchanged = 0
    stopped = False
    for module in modules:
        if gate.blocked():
            print(f"[watermark BLOCK] {gate.status().reason};停止派生,剩余 JSON 留待下轮")
            stopped = True
            break
        src_dir = root / module / "output" / "json"
        if not src_dir.is_dir():
            print(f"[{module}] 跳过(无目录 {src_dir})")
            continue
        files = sorted(src_dir.rglob(MODULE_INCLUDE_GLOBS.get(module, "*.json")))
        wrote = rows_sum = skipped = unchanged = 0
        for i, src in enumerate(files):
            if i % 200 == 0 and gate.blocked():
                print(f"[watermark BLOCK] {gate.status().reason};中止 {module} 剩余派生")
                stopped = True
                break
            rel = src.relative_to(src_dir)
            key = f"{module}/{rel.as_posix()}"
            try:
                sig = src_sig(src)
            except OSError:
                continue
            if not args.full and stamp.get(key) == sig:
                unchanged += 1
                continue
            ok, nrows = convert_file(src, module, rel, outbox, ingested_at)
            if ok:
                stamp[key] = sig
                wrote += 1
                rows_sum += nrows
            else:
                skipped += 1
        save_stamp(stamp_path, stamp)
        grand_files += wrote
        grand_rows += rows_sum
        grand_unchanged += unchanged
        note = f", 跳过 {skipped}(非表格)" if skipped else ""
        print(
            f"[{module}] 转出 {wrote}/{len(files)} 文件, 跳过未变 {unchanged}, {rows_sum} 行{note} → {outbox / module}"
        )
        if stopped:
            break

    print(
        f"\n合计:{grand_files} 个 parquet, 跳过未变 {grand_unchanged}, {grand_rows} 行。outbox={outbox}"
        + ("  [因水位提前停止]" if stopped else "")
    )


if __name__ == "__main__":
    main()
