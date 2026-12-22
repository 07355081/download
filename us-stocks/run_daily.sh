#!/bin/bash
# 美股观察池收盘，加上财报、内部人、卖空、估值、情绪、持仓，以及全标普 503 只的广度与板块。
# 不进 coinglass/misc/tradfi 的全局锁。失败留上一份 JSON。
# 建议 crontab（上海时间，早盘重活之后、美股前一交易日已收盘）：
#   40 8 * * 1-5 /usr/local/bin/safe-run /root/data-download/us-stocks/run_daily.sh
set -o pipefail
cd /root/data-download || exit 1

VENV=./.venv/bin/python
LOG=/root/data-download/us-stocks/daily.log
DEST=/root/dashboard/public/json/us-stocks
OUT=/root/data-download/us-stocks/output/json
ts() { date '+%Y-%m-%d %H:%M:%S'; }

exec 8>/root/data-download/.us_stocks.lock
flock -n 8 || { echo "[$(ts)] skip: previous us-stocks run still going" >> "$LOG"; exit 0; }

avail=$(df -Pk / | awk 'NR==2 { print int($4/1024/1024) }')
if [ "${avail:-0}" -lt 8 ]; then
  echo "[$(ts)] skip: free disk ${avail}G" >> "$LOG"
  exit 0
fi

{
  echo "==================== [$(ts)] us-stocks start free=${avail}G ===================="
  mkdir -p "$OUT" "$DEST"
  echo "[$(ts)] board"
  $VENV us-stocks/download.py --out "$OUT/board.json" || echo "[$(ts)]   [WARN] board failed"
  echo "[$(ts)] extra"
  $VENV us-stocks/fetch_extra.py --out "$OUT" || echo "[$(ts)]   [WARN] extra failed"
  echo "[$(ts)] sec frames"
  $VENV us-stocks/fetch_sec_frames.py --out "$OUT" || echo "[$(ts)]   [WARN] sec frames failed"
  echo "[$(ts)] macro"
  $VENV us-stocks/fetch_macro_us.py --out "$OUT" || echo "[$(ts)]   [WARN] macro failed"
  echo "[$(ts)] universe"
  $VENV us-stocks/fetch_universe.py --out "$OUT" --only universe || echo "[$(ts)]   [WARN] universe failed"
  echo "[$(ts)] breadth"
  $VENV us-stocks/fetch_universe.py --out "$OUT" --only breadth || echo "[$(ts)]   [WARN] breadth failed"
  cp -a "$OUT"/*.json "$DEST"/ || echo "[$(ts)]   [WARN] copy failed"
  echo "[$(ts)] parquet us-stocks only"
  $VENV to_parquet_misc.py --modules us-stocks || echo "[$(ts)]   [WARN] parquet failed"
  echo "[$(ts)] done"
} >> "$LOG" 2>&1
