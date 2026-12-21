#!/bin/bash
echo "==== log head ===="
head -n 8 /root/data-download/_misc_daily.log
echo "==== log files ===="
ls -lt /root/data-download/_misc_daily.log* /root/data-download/logs 2>/dev/null | head -n 20
echo "==== misc process ===="
ps -eo pid,etime,cmd | grep -E "run_misc_daily|copy_to_dashboard" | grep -v grep
echo "==== public vs src ===="
stat -c "%y %s %n" /root/dashboard/public/json/mining-shutdown-price/mining_shutdown_price.json /root/data-download/mining-shutdown-price/output/json/mining_shutdown_price.json
