"""缓存过期时才执行 Dune 查询 5350885，让 download.py 能读到新数据。

为什么需要：查询属于 xrocket_tg（别人账号），对方调度停了缓存就冻结在
2026-12-18，而 ton-trading-bots/download.py 只读缓存、从不 execute，停更后只能
干等。本脚本补上「缓存过旧就自己触发一次」的能力，不写任何业务 JSON；
执行完照常跑 download.py，输出结构不变。

为什么不是无条件每天执行：
  单次约 6.9 credits，天天跑就是 207/月（30 天额度上限 4000 的 5.2%）。
  但上游一旦恢复调度，缓存本来就是新的，这笔钱纯浪费。所以先看缓存年龄：
  未超过阈值直接退出（0 credits），过期才执行。实测上游停更时约 3 天一次。

用法：
  python refresh.py                 # 缓存超过 72h 才执行
  python refresh.py --max-age-hours 24
  python refresh.py --force         # 无视缓存年龄强制执行一次
  python refresh.py --dry-run       # 只打印判断结果
"""
from __future__ import annotations

import argparse
import sys
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from _dune import (  # noqa: E402
    DuneApi,
    add_common_args,
    parse_dune_ts,
    resolve_api_key,
    wait_for_execution,
)

Q_DAILY = 5350885
# 与 download.py 的 MAX_CACHE_AGE_H 保持一致：那边用同一个阈值判断 stale。
DEFAULT_MAX_AGE_HOURS = 72.0


def main() -> int:
    parser = argparse.ArgumentParser(description="Refresh ton-trading-bots Dune cache only when stale")
    parser.add_argument("--force", action="store_true", help="无视缓存年龄，强制执行一次")
    add_common_args(parser, default_max_age_hours=DEFAULT_MAX_AGE_HOURS)
    args = parser.parse_args()

    api = DuneApi(resolve_api_key(args.api_key, ROOT))

    # 先看缓存年龄。latest_meta 只取 1 行，几乎不花额度。
    age_h: float | None = None
    if not args.force:
        try:
            meta = api.latest_meta(Q_DAILY)
            ended = parse_dune_ts(
                meta.get("execution_ended_at") if isinstance(meta.get("execution_ended_at"), str) else None
            )
            if ended is not None:
                age_h = (datetime.now(timezone.utc) - ended).total_seconds() / 3600.0
        except Exception as exc:  # noqa: BLE001
            # 拿不到缓存时间就当成过期，宁可多跑一次也不要静默停更。
            print(f"[ton-bots] 读缓存时间失败({str(exc)[:80]})，按过期处理")

        if age_h is not None and age_h <= args.max_age_hours:
            print(f"[ton-bots] 缓存 {age_h:.1f}h <= {args.max_age_hours:.0f}h，跳过执行（不花额度）")
            return 0

    if args.dry_run:
        age_txt = "?" if age_h is None else f"{age_h:.1f}h"
        print(f"[ton-bots] DRY-RUN: age={age_txt} > {args.max_age_hours:.0f}h，会执行一次")
        return 0

    print(f"[ton-bots] {api.format_credit_budget()}")
    age_txt = "强制" if args.force else ("?" if age_h is None else f"{age_h:.1f}h")
    print(f"[ton-bots] age={age_txt}，触发一次执行…")

    execution_id = api.execute(Q_DAILY, args.performance or None)
    print(f"[ton-bots] execution {execution_id} 已提交，等待完成…")
    status = wait_for_execution(api, execution_id, args.exec_timeout, args.poll_interval)
    api.record_execution_cost(Q_DAILY, execution_id, status)
    credits = status.get("execution_cost_credits")
    ended = status.get("execution_ended_at")
    print(f"[ton-bots] 完成 ended={ended} credits={credits}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
