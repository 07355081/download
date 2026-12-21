#!/bin/bash
# 上海时间 9:00 拉一次 GMGN 滚动 24h，并发送当天日常快讯。
# 不拿日更大锁，不看磁盘水位：只打 5 次榜单接口、写一份小 JSON。
# 9:00 失败时，每小时 :15 的轻量任务在 9 点后会补发同一条日常。
set -o pipefail
cd /root/data-download || exit 1

VENV=./.venv/bin/python
LOG=/root/data-download/_gmgn_morning.log
DEST=/root/dashboard/public/json
ts() { date '+%Y-%m-%d %H:%M:%S'; }

{
  echo "==================== [$(ts)] gmgn morning daily ===================="
  if $VENV gmgn/download.py; then
    $VENV gmgn/flash.py --push --daily-only \
      || echo "[$(ts)]   [WARN] gmgn 日常推送失败"
    $VENV copy_to_dashboard.py --dest "$DEST" --only gmgn \
      || echo "[$(ts)]   [WARN] gmgn copy 失败"
  else
    echo "[$(ts)]   [WARN] gmgn 拉取失败，留给 9:15 之后的整点任务补发"
  fi
} >> "$LOG" 2>&1
