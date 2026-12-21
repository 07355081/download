#!/usr/bin/env bash
set -euo pipefail
KEY=/root/.ssh/data-dashboard-prod
HOST=root@47.74.6.207
TS=/mnt/d/Code/data-download/tradfi-spot

test -f "$KEY"
ssh -i "$KEY" -o IdentitiesOnly=yes -o ConnectTimeout=20 "$HOST" \
  'mkdir -p /root/data-download/tradfi-spot'
scp -i "$KEY" -o IdentitiesOnly=yes \
  "$TS/session_moves.py" "$TS/us_session_flash.py" \
  "$HOST:/root/data-download/tradfi-spot/"
ssh -i "$KEY" -o IdentitiesOnly=yes "$HOST" \
  "python3 -c \"from pathlib import Path
for name in ['session_moves.py','us_session_flash.py']:
 p=Path('/root/data-download/tradfi-spot')/name
 t=p.read_bytes().replace(bytes([13,10]), bytes([10])).replace(bytes([13]), bytes([10]))
 p.write_bytes(t)
 print('normalized', name)\""

echo "== refresh snapshot, no lark =="
ssh -i "$KEY" -o IdentitiesOnly=yes "$HOST" \
  'cd /root/data-download/tradfi-spot && /root/data-download/.venv/bin/python - <<"PY"
import json
import sys
sys.path.insert(0, "/root/data-download/tradfi")
from session_moves import write_session_moves, MOVES_PATH
from _common import Http
http = Http(min_interval_s=0.15, timeout=25, retries=2)
ok = write_session_moves(http)
doc = json.loads(MOVES_PATH.read_text(encoding="utf-8"))
print("complete", ok)
print("session", doc.get("session_date"))
print("indices", [(r.get("ticker"), r.get("change_pct")) for r in (doc.get("indices") or [])])
print("picks", [(r.get("ticker"), r.get("change_pct")) for r in (doc.get("rows") or [])])
heat = doc.get("contract_heat")
print("heat", None if not heat else (heat.get("rank"), heat.get("venues")))
PY'

echo "== dry-run flash =="
ssh -i "$KEY" -o IdentitiesOnly=yes "$HOST" \
  'cd /root/data-download && /root/data-download/.venv/bin/python tradfi-spot/us_session_flash.py'

echo DEPLOY_SESSION_NEWS_OK
