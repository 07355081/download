#!/usr/bin/env bash
set -euo pipefail
KEY=/root/.ssh/data-dashboard-prod
HOST=root@47.74.6.207
SSH=(ssh -o ConnectTimeout=40 -o IdentitiesOnly=yes -i "$KEY")
SCP=(scp -o ConnectTimeout=40 -o IdentitiesOnly=yes -i "$KEY")
"${SSH[@]}" "$HOST" 'mkdir -p /root/dashboard/public/json/tokenized-treasuries'
"${SCP[@]}" \
  /mnt/d/Code/data-download/tokenized-treasuries/output/json/chart.html \
  "$HOST:/root/dashboard/public/json/tokenized-treasuries/chart.html"
"${SSH[@]}" "$HOST" 'ls -la /root/dashboard/public/json/tokenized-treasuries/'
echo UPLOAD_CHART_OK
