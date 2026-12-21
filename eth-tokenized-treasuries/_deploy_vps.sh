#!/usr/bin/env bash
# 部署以太坊代币化美债采集：公开图表日序列回溯 + 当日联赛表截面。
set -euo pipefail
KEY=/root/.ssh/data-dashboard-prod
HOST=root@47.74.6.207
DD=/mnt/d/Code/data-download
SSH=(ssh -o ConnectTimeout=40 -o IdentitiesOnly=yes -o ServerAliveInterval=5 -i "$KEY")
SCP=(scp -o ConnectTimeout=40 -o IdentitiesOnly=yes -o ServerAliveInterval=5 -i "$KEY")

for i in 1 2 3; do
  if "${SSH[@]}" "$HOST" 'mkdir -p /root/data-download/eth-tokenized-treasuries/output/json /root/data-download/tokenized-treasuries'; then
    break
  fi
  echo "ssh mkdir retry $i"
  sleep 5
done

"${SCP[@]}" \
  "$DD/eth-tokenized-treasuries/download.py" \
  "$DD/eth-tokenized-treasuries/flash.py" \
  "$HOST:/root/data-download/eth-tokenized-treasuries/"
"${SCP[@]}" \
  "$DD/tokenized-treasuries/flash.py" \
  "$HOST:/root/data-download/tokenized-treasuries/"

"${SSH[@]}" "$HOST" 'bash -s' <<'EOF'
set -euo pipefail
sed -i 's/\r$//' \
  /root/data-download/eth-tokenized-treasuries/download.py \
  /root/data-download/eth-tokenized-treasuries/flash.py \
  /root/data-download/tokenized-treasuries/flash.py
cd /root/data-download
.venv/bin/python eth-tokenized-treasuries/download.py
mkdir -p /root/dashboard/public/json/eth-tokenized-treasuries
cp -a eth-tokenized-treasuries/output/json/eth_tokenized_treasuries.json \
  /root/dashboard/public/json/eth-tokenized-treasuries/eth_tokenized_treasuries.json
.venv/bin/python - <<'PY'
import json
from pathlib import Path
p = Path("/root/dashboard/public/json/eth-tokenized-treasuries/eth_tokenized_treasuries.json")
doc = json.loads(p.read_text(encoding="utf-8"))
rows = doc.get("data") or []
print(
    f"public n={len(rows)} from={rows[0].get('time') if rows else '-'} "
    f"to={rows[-1].get('time') if rows else '-'} "
    f"usd={float((doc.get('latest') or rows[-1])['usd'])/1e8:.2f}亿"
)
PY
# dry-run：确认回溯后不会误发「新高」；不 --push
.venv/bin/python eth-tokenized-treasuries/flash.py
EOF
echo DEPLOY_ETH_TOKENIZED_TREASURIES_OK
