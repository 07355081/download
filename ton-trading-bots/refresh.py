"""触发 Dune 查询 5350885 执行一次，让 download.py 能读到新缓存。

为什么需要：查询属于 xrocket_tg（别人账号），对方调度停了缓存就冻结在
2026-12-18。ton-trading-bots/download.py 只读缓存、从不 execute，所以停更后
只能干等。本脚本只负责「执行一次」，不写任何业务 JSON；执行完照常跑
download.py 读缓存，输出结构与原来完全一致。

成本：只扫最近数据，实测很低；执行前仍走 _dune 的额度窗口闸门。
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent
sys.path.insert(0, str(ROOT))

from _dune import DuneApi, add_common_args, resolve_api_key, wait_for_execution  # noqa: E402

Q_DAILY = 5350885


def main() -> int:
    parser = argparse.ArgumentParser(description="Force one Dune execution for ton-trading-bots")
    add_common_args(parser, default_max_age_hours=24.0)
    args = parser.parse_args()

    api = DuneApi(resolve_api_key(args.api_key, ROOT))
    print(f"[ton-bots] {api.format_credit_budget()}")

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
