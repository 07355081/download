#!/bin/bash
# 标签分类月更：重建 CoinGecko 分类白名单 → 重新打标 → 生成 summary JSON → 拷到看板。
# 不做日更：一次要打约 1 万个标的、抓 20+ 页 CoinGecko，容易 429，月更足够。
# crontab: 30 16 5 * * /usr/local/bin/safe-run /root/data-download/run_tag_monthly.sh
set -o pipefail
cd /root/data-download/tag || exit 1
VENV=/root/data-download/.venv/bin/python
LOG=/root/data-download/tag/_monthly.log
DEST=/root/dashboard/public/json/tag

{
  echo "==================== [$(date '+%F %T')] tag monthly start"
  if $VENV build_whitelist.py; then
    if $VENV classify_coinglass_instruments.py; then
      mkdir -p "$DEST"
      if [ -f "$DEST/base_asset_categories_summary.json" ]; then
        cp -a "$DEST/base_asset_categories_summary.json" \
          "$DEST/base_asset_categories_summary.json.bak-$(date +%Y%m%d)"
      fi
      cp -a output/json/base_asset_categories_summary.json \
        "$DEST/base_asset_categories_summary.json" || echo "  [WARN] copy failed"
      echo "  [ok] tag summary mirrored"
    else
      echo "  [WARN] classify failed"
    fi
  else
    echo "  [WARN] whitelist rebuild failed"
  fi
  echo "[$(date '+%F %T')] tag monthly done"
} >> "$LOG" 2>&1
