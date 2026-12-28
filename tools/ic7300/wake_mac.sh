#!/bin/bash
# Startet die IC-7300-Brücke auf dem Mac per SSH (ausgelöst von ic7300-wake.path,
# wenn OrbitHub data/ic7300-start.request schreibt). Auf dem Mac ist der Schlüssel
# per authorized_keys auf ~/OrbitHub-IC7300/remote-start.sh beschränkt.
set -u
. "$HOME/.config/orbithub-ic7300.env" 2>/dev/null
HOST="${IC7300_HOST:-}"
MAC_USER="${IC7300_MAC_USER:-}"
OUT="$HOME/orbithub/data/ic7300-start.result"
if [ -z "$HOST" ] || [ -z "$MAC_USER" ]; then echo "IC7300_HOST oder IC7300_MAC_USER fehlt in ~/.config/orbithub-ic7300.env"; exit 1; fi
res=$(ssh -i "$HOME/.ssh/id_ed25519_ic7300" -o BatchMode=yes -o ConnectTimeout=5 \
      -o StrictHostKeyChecking=accept-new "$MAC_USER@$HOST" start 2>&1)
rc=$?
python3 - "$rc" "$res" "$OUT" <<'PY'
import json, sys, time
rc, res, out = int(sys.argv[1]), sys.argv[2].strip(), sys.argv[3]
open(out, "w", encoding="utf-8").write(json.dumps({"time": time.time(), "rc": rc, "output": res}, ensure_ascii=False) + "\n")
PY
echo "rc=$rc $res"
exit $rc
