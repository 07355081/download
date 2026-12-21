#!/bin/bash
# 融资明细（RootData）+ 月度统计 JSON 的每日增量。
# 只更新 fundraising_deals.json 与 monthly_stats.json；monthly_flashes.json 由月报稿人工生成，这里不动。
# crontab: 40 15 * * * /usr/local/bin/safe-run /root/data-download/run_financing_daily.sh
set -o pipefail
cd /root/data-download/financing-news || exit 1
VENV=/root/data-download/.venv/bin/python
LOG=/root/data-download/financing-news/_daily.log
DEST=/root/dashboard/public/json/financing-news

{
  echo "==================== [$(date '+%F %T')] financing daily start"
  if $VENV scrape_rootdata.py --max-pages 40; then
    if $VENV csv_to_json.py; then
      mkdir -p "$DEST"
      cp -a output/json/fundraising_deals.json "$DEST/" || echo "  [WARN] deals copy failed"
      cp -a output/json/monthly_stats.json "$DEST/" || echo "  [WARN] stats copy failed"
      echo "  [ok] json mirrored"
    else
      echo "  [WARN] csv_to_json failed"
    fi
  else
    echo "  [WARN] scrape failed (RootData 403 or network)"
  fi
  echo "[$(date '+%F %T')] financing daily done"
} >> "$LOG" 2>&1
