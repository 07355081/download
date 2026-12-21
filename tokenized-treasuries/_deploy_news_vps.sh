#!/usr/bin/env bash
# 部署并强制推送当日综合新闻（平台份额 + 专题旁证）。
set -euo pipefail
KEY=/root/.ssh/data-dashboard-prod
HOST=root@47.74.6.207
DD=/mnt/d/Code/data-download
SSH=(ssh -o ConnectTimeout=40 -o IdentitiesOnly=yes -o ServerAliveInterval=5 -i "$KEY")
SCP=(scp -o ConnectTimeout=40 -o IdentitiesOnly=yes -o ServerAliveInterval=5 -i "$KEY")

"${SSH[@]}" "$HOST" 'mkdir -p /root/data-download/tokenized-treasuries'
"${SCP[@]}" "$DD/tokenized-treasuries/flash.py" "$HOST:/root/data-download/tokenized-treasuries/"
"${SSH[@]}" "$HOST" 'bash -s' <<'EOF'
set -euo pipefail
sed -i 's/\r$//' /root/data-download/tokenized-treasuries/flash.py
cd /root/data-download
.venv/bin/python tokenized-treasuries/flash.py --push --force
EOF
echo DEPLOY_TREASURY_NEWS_OK
