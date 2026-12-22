#!/usr/bin/env python3
"""换 Dune key 后的自检：代码里引用到的 query，当前 key 是否都能读到。

为什么需要这个脚本
------------------
Dune 的私有查询(private=True)只对「所属账号」的 key 可见。
同账号内重新生成 key 不受影响；一旦换成**另一个账号**的 key，
所有私有查询都会变成 HTTP 404，而且报错发生在跑数中途，很难一眼看出根因。

本脚本把「代码里引用的所有 query id」和「当前 key 的可见性」对一遍，
在改完 .env 之后立刻能发现问题，而不是等某个模块半夜静默失败。

判定标准
--------
  可读      GET /query/{id} 返回 200
  不存在/不可见  404
  额度耗尽  402(与 key 有效性无关，换 key 时通常不会遇到)

退出码
------
  0  全部可读
  1  有 query 读不到(私有跨账号、或查询已被删除)
  2  没有可用的 key，或读取 key 本身失败

用法
----
  python check_dune_keys.py                # 用 .env 里的 DUNE_API_KEY
  python check_dune_keys.py --api-key xxx   # 临时指定
  python check_dune_keys.py --json          # 机器可读输出
  python check_dune_keys.py --strict-private  # 私有查询也算失败(换账号时用)

只发 GET /query/{id}，不执行任何查询，不消耗 credits。
"""
from __future__ import annotations

import argparse
import json
import re
import sys
import urllib.error
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent
API = "https://api.dune.com/api/v1"

# 扫这些后缀的文件里的 query id
SCAN_SUFFIXES = {".py", ".sql", ".sh", ".md"}
SKIP_DIR_PARTS = {".venv", "__pycache__", "node_modules", "output", "cache", ".git"}

# 7~9 位数字才可能是 Dune query id；用词边界避免把 epoch、版本号当 id
NUMBER_RE = re.compile(r"(?<![\w.])(\d{7,9})(?![\w.])")

# 显式带 query 语义的写法，任何位置都算
STRONG_PATTERNS = (
    re.compile(r"dune\.com/queries/(\d{7,9})"),                      # URL
    re.compile(r"(?i)\b(?:query_id|qid)\b\s*[=:]\s*(\d{7,9})"),       # query_id=xxx
    re.compile(r"(?i)\b\w*query\w*\s*=\s*(\d{7,9})"),                 # FOO_QUERY = 123
)

# 一行里出现这些词，说明该行讨论的是 query，行内数字按 id 处理
QUERY_WORD_RE = re.compile(r"(?i)quer")

# 开启一个「名字带 query 的容器」，例如 QUERIES = { / DUNE_QUERIES: dict[...] = {
QUERY_BLOCK_OPEN_RE = re.compile(r"(?i)\w*quer\w*\s*(?::[^=]+)?=\s*[\{\(\[]")

# 明显不是 id 的数字：8 位且形如 YYYYMMDD 的日期、整天数毫秒等
DATE_LIKE_RE = re.compile(r"^(?:19|20)\d{2}(?:0[1-9]|1[0-2])(?:0[1-9]|[12]\d|3[01])$")
ROUND_CONSTANTS = frozenset({86_400_000, 3_600_000, 60_000, 1_000_000, 100_000_000})

MIN_ID = 1_000_000
MAX_ID = 999_999_999

# 已知停用：查询已从 Dune 删除，代码里仍留有引用但不再取数。
# 这些不算「换 key 引起的问题」，不计入失败；命中时会单独列出，避免被当成新故障。
#   9240982  Base 上 Coinbase 股票代币 DEX 日成交(已删除，由 cb-base-stock-dex 用
#            GeckoTerminal 免费接口替代，不占 Dune)
#   8958296  旧 Coinbase Base 股票代币查询(已删除)
RETIRED_QUERIES: dict[int, str] = {
    9240982: "已删除；改由 cb-base-stock-dex 走 GeckoTerminal，不占 Dune",
    8958296: "已删除；旧 Coinbase Base 股票代币查询",
}


def _depth_delta(line: str) -> int:
    """粗略的括号深度变化，够用来判断是否走出了 query 块。"""
    code = line.split("#", 1)[0]
    return sum(code.count(ch) for ch in "{([") - sum(code.count(ch) for ch in "})]")


def load_env_key(root: Path) -> str | None:
    """按 _dune.resolve_api_key 的顺序取 key：环境变量优先，其次 .env。"""
    import os

    key = (os.environ.get("DUNE_API_KEY") or "").strip()
    if key:
        return key
    env_file = root / ".env"
    if not env_file.is_file():
        return None
    for line in env_file.read_text(encoding="utf-8", errors="replace").splitlines():
        line = line.strip()
        if line.startswith("DUNE_API_KEY="):
            return line.split("=", 1)[1].strip().strip('"').strip("'")
    return None


def collect_query_ids(root: Path) -> dict[int, set[str]]:
    """返回 {query_id: {出现位置}}。

    只在「确实在说 query」的上下文里取数字，避免把毫秒常量、日期、代币数量
    当成 query id。判定顺序：
      1) 显式写法(dune.com/queries/<id>、query_id=<id>、XXX_QUERY = <id>)直接采信
      2) 该行出现 query 字样，且数字不是日期/取整常量
      3) 位于一个「名字带 query 的容器」(如 QUERIES = { ... })内部
    """
    found: dict[int, set[str]] = {}
    for path in root.rglob("*"):
        if not path.is_file() or path.suffix not in SCAN_SUFFIXES:
            continue
        if SKIP_DIR_PARTS & set(path.parts):
            continue
        try:
            lines = path.read_text(encoding="utf-8", errors="ignore").splitlines()
        except OSError:
            continue
        rel = str(path.relative_to(root))

        depth = 0
        block_depth = None  # 进入 query 容器时的深度
        for line in lines:
            if block_depth is None and QUERY_BLOCK_OPEN_RE.search(line):
                block_depth = depth
            in_block = block_depth is not None and depth >= block_depth

            strong = set()
            for pattern in STRONG_PATTERNS:
                for match in pattern.finditer(line):
                    strong.add(int(match.group(1)))
            line_is_query = bool(QUERY_WORD_RE.search(line))

            for match in NUMBER_RE.finditer(line):
                value = int(match.group(1))
                if not (MIN_ID <= value <= MAX_ID):
                    continue
                text = match.group(1)
                if value in ROUND_CONSTANTS or DATE_LIKE_RE.match(text):
                    continue
                if value in strong or line_is_query or in_block:
                    found.setdefault(value, set()).add(rel)

            depth += _depth_delta(line)
            if block_depth is not None and depth < block_depth:
                block_depth = None
    return found


def probe(query_id: int, key: str, timeout: float = 45.0) -> tuple[str, dict]:
    """返回 (状态, 元信息)。状态: ok / missing / credits / error。"""
    req = urllib.request.Request(f"{API}/query/{query_id}", headers={"X-Dune-API-Key": key})
    try:
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return "ok", json.load(resp)
    except urllib.error.HTTPError as exc:
        detail = exc.read().decode("utf-8", "replace")[:160]
        if exc.code == 402:
            return "credits", {"detail": detail}
        if exc.code == 404:
            return "missing", {"detail": detail}
        return "error", {"detail": f"HTTP {exc.code}: {detail}"}
    except Exception as exc:  # noqa: BLE001
        return "error", {"detail": str(exc)[:160]}


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Check every Dune query id referenced in this repo against the current API key.",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--api-key", default=None, help="Dune API key (default: env / .env)")
    parser.add_argument("--root", default=str(ROOT), help="Repo root to scan (default: script dir)")
    parser.add_argument("--json", action="store_true", help="Emit machine-readable JSON")
    parser.add_argument(
        "--strict-private",
        action="store_true",
        help="Treat private=True queries as failures too (use when switching Dune accounts)",
    )
    args = parser.parse_args(argv)

    root = Path(args.root).resolve()
    key = (args.api_key or "").strip() or load_env_key(root)
    if not key:
        print(
            "ERROR: 没有可用的 DUNE_API_KEY。用 --api-key 传入，"
            f"或写入 {root / '.env'} (DUNE_API_KEY=xxxx)。",
            file=sys.stderr,
        )
        return 2

    ids = collect_query_ids(root)
    if not ids:
        print("没有在仓库里找到任何 Dune query id。", file=sys.stderr)
        return 2

    results = []
    for query_id in sorted(ids):
        status, meta = probe(query_id, key)
        entry = {
            "query_id": query_id,
            "status": status,
            "name": meta.get("name"),
            "owner": meta.get("owner"),
            "is_private": meta.get("is_private"),
            "referenced_in": sorted(ids[query_id]),
            "detail": meta.get("detail"),
            "retired": query_id in RETIRED_QUERIES,
        }
        if status == "ok" and args.strict_private and meta.get("is_private"):
            entry["status"] = "private"
        if status == "missing" and entry["retired"]:
            entry["status"] = "retired"
        results.append(entry)

    readable = [r for r in results if r["status"] == "ok"]
    retired = [r for r in results if r["status"] == "retired"]
    problems = [r for r in results if r["status"] not in ("ok", "retired")]

    if args.json:
        print(
            json.dumps(
                {
                    "key_ok": True,
                    "readable": len(readable),
                    "retired": len(retired),
                    "problems": len(problems),
                    "results": results,
                },
                ensure_ascii=False,
                indent=2,
            )
        )
    else:
        print(f"扫描 {root}")
        print(
            f"共 {len(results)} 个 query id：可读 {len(readable)}，"
            f"已知停用 {len(retired)}，有问题 {len(problems)}\n"
        )
        for row in results:
            if row["status"] == "ok":
                flag = "private" if row["is_private"] else "public"
                print(f"  OK      {row['query_id']:<9} [{flag:7}] {row['name']}")
                continue
            if row["status"] == "retired":
                print(f"  RETIRED {row['query_id']:<9} {RETIRED_QUERIES[row['query_id']]}")
                continue
            label = {
                "missing": "读不到",
                "credits": "额度耗尽",
                "private": "私有跨账号",
                "error": "请求失败",
            }.get(row["status"], row["status"])
            print(f"  FAIL    {row['query_id']:<9} [{label}] {row['detail'] or ''}")
            for where in row["referenced_in"]:
                print(f"            引用: {where}")
        if problems:
            print("\n提示：")
            print("  · 404 通常意味着该查询属于另一个 Dune 账号(私有)，或已被删除。")
            print("  · 私有查询绑账号不绑 key；换账号后需在原账号共享，或在新账号重建为 public。")
            print("  · 402 是计费周期额度用尽，与 key 是否有效无关。")
        elif retired:
            print("\n以上 RETIRED 是已确认删除的查询，不影响取数；如需彻底清理可移除对应引用。")

    return 0 if not problems else 1


if __name__ == "__main__":
    raise SystemExit(main())
