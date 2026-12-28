#!/bin/bash
# OrbitHub – IC-7300-Dienste auf dem Q8B einrichten.
# Aufruf: bash ~/orbithub/tools/ic7300/setup_q8b.sh <IP-des-Macs>
set -e
MAC="${1:?IP-Adresse des Macs angeben}"
export XDG_RUNTIME_DIR=/run/user/$(id -u)
cd "$(dirname "$0")"
mkdir -p ~/.config/systemd/user ~/digimode-7300
printf 'IC7300_HOST=%s\n# Laufzeit Mac-Audio + Netz (Sekunden), bei Bedarf nachstellen\nDIGIMODE_EXTRA_DELAY=0.25\nTX_AUDIO_LEAD=0.35\n' "$MAC" > ~/.config/orbithub-ic7300.env
[ -e ~/digimode-7300/pkg ] || ln -s ~/digimode/pkg ~/digimode-7300/pkg
[ -e ~/digimode-7300/cty.dat ] || { [ -e ~/digimode/cty.dat ] && cp ~/digimode/cty.dat ~/digimode-7300/; } || true
cp ic7300-netaudio.service digimode-7300.service audio-stream-7300.service ~/.config/systemd/user/
systemctl --user daemon-reload
systemctl --user enable --now ic7300-netaudio.service digimode-7300.service audio-stream-7300.service
sleep 3
systemctl --user --no-pager --lines=3 status ic7300-netaudio digimode-7300 audio-stream-7300 | grep -E "●|Active|netaudio|Digimode|INFO|WARN" | head -20
