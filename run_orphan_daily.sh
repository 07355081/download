#!/bin/bash
# 不走 Dune、之前又没进 run_misc_daily 的日更。
# 放在下午：早上的杂项管道会把 CoinGecko 打到 429，跟在它后面跑还会失败。
# crontab: 10 15 * * * /usr/local/bin/safe-run /root/data-download/run_orphan_daily.sh
set -o pipefail
cd /root/data-download || exit 1
VENV=./.venv/bin/python
LOG=/root/data-download/_orphan_daily.log
ts() { date '+%Y-%m-%d %H:%M:%S'; }

{
  echo "[$(ts)] orphan daily start"
  run_one() {
    local name="$1" src="$2" dest="$3" push="$4"
    echo "[$(ts)] $name"
    if $VENV "$src"; then
      mkdir -p "$(dirname "$dest")"
      cp -a "$name/output/json/$(basename "$dest")" "$dest" \
        || echo "[$(ts)]   [WARN] $name copy failed"
      if [ "$push" = "push" ] && [ -f "$name/flash.py" ]; then
        $VENV "$name/flash.py" --push \
          || echo "[$(ts)]   [WARN] $name flash failed"
      fi
    else
      echo "[$(ts)]   [WARN] $name failed"
    fi
  }
  # CoinGecko 先跑。后面的 DefiLlama 不占这份额度，但金价和上市所占的是同一把钥匙。
  run_one kr-cex-volume kr-cex-volume/download.py /root/dashboard/public/json/kr-cex-volume/kr_cex_volume.json nopush
  run_one strive-btc strive-btc/download.py /root/dashboard/public/json/strive-btc/strive_btc.json nopush
  run_one listed-cex-spot-share listed-cex-spot-share/download.py /root/dashboard/public/json/listed-cex-spot-share/listed_cex_spot_share.json push
  run_one tokenized-gold-vol tokenized-gold-vol/download.py /root/dashboard/public/json/tokenized-gold-vol/tokenized_gold_vol.json push
  run_one tokenized-stocks-mcap tokenized-stocks-mcap/download.py /root/dashboard/public/json/tokenized-stocks-mcap/tokenized_stocks_mcap.json push
  run_one aptos aptos/download.py /root/dashboard/public/json/aptos/aptos.json push
  run_one eth-staking eth-staking/download.py /root/dashboard/public/json/eth-staking/eth_staking.json push
  run_one non-usd-stables non-usd-stables/download.py /root/dashboard/public/json/non-usd-stables/non_usd_stables.json push
  run_one okx-events okx-events/download.py /root/dashboard/public/json/okx-events/okx_events.json push
  run_one paradex paradex/download.py /root/dashboard/public/json/paradex/paradex.json push
  run_one spacex-ir spacex-ir/download.py /root/dashboard/public/json/spacex-ir/spacex_ir.json push
  run_one x-layer x-layer/download.py /root/dashboard/public/json/x-layer/x_layer.json push
  echo "[$(ts)] parquet → outbox (changed JSON only)"
  $VENV to_parquet_misc.py || echo "[$(ts)]   [WARN] to_parquet_misc failed"
  echo "[$(ts)] orphan daily done"
} >> "$LOG" 2>&1
