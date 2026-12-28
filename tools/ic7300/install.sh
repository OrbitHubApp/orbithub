#!/bin/bash
# OrbitHub – IC-7300-Brücke auf dem Mac einrichten.
# Aufruf (im Terminal):  bash ~/OrbitHub-IC7300/install.sh
set -e
DIR="$(cd "$(dirname "$0")" && pwd)"
cd "$DIR"
echo "== OrbitHub IC-7300-Brücke in $DIR =="

if ! command -v brew >/dev/null 2>&1; then
  for b in /opt/homebrew/bin/brew /usr/local/bin/brew; do [ -x "$b" ] && eval "$("$b" shellenv)"; done
fi
if ! command -v brew >/dev/null 2>&1; then
  echo "Homebrew fehlt. Bitte zuerst installieren: https://brew.sh – danach dieses Skript erneut starten."
  exit 1
fi

command -v sox >/dev/null 2>&1 || brew install sox
command -v ffmpeg >/dev/null 2>&1 || brew install ffmpeg  # Empfangston (AVFoundation, Mikrofon-Freigabe)
PY="$(brew --prefix)/bin/python3"
if [ ! -x "$PY" ]; then
  if xcode-select -p >/dev/null 2>&1 && [ -x /usr/bin/python3 ]; then PY=/usr/bin/python3; else brew install python; PY="$(brew --prefix)/bin/python3"; fi
fi
"$PY" -c 'import termios, select, json; print("Python ok:", __import__("sys").version.split()[0])'

cat > "$DIR/OrbitHub-IC7300.command" <<EOF
#!/bin/bash
# Startet die OrbitHub-Brücke für den IC-7300 (Fenster offen lassen).
cd "$DIR"
printf '\033]0;OrbitHub IC-7300\007'
while true; do
  "$PY" "$DIR/rig7300_bridge.py"
  echo "Brücke beendet – Neustart in 5 s (Fenster schließen zum Beenden)"; sleep 5
done
EOF
chmod +x "$DIR/OrbitHub-IC7300.command"

echo
echo "USB-Seriell-Schnittstellen:"; ls /dev/cu.* 2>/dev/null | grep -iv bluetooth || true
echo "Audio-Geräte (sox/CoreAudio):"; system_profiler SPAudioDataType 2>/dev/null | grep -i "codec" || echo "  (kein USB Audio CODEC gefunden – IC-7300 eingeschaltet und per USB verbunden?)"
echo
IP="$(ipconfig getifaddr en0 2>/dev/null || ipconfig getifaddr en1 2>/dev/null || true)"
echo "IP-Adresse dieses Macs: ${IP:-unbekannt}"

if osascript -e "tell application \"System Events\" to get the name of every login item" 2>/dev/null | grep -q "OrbitHub-IC7300"; then
  echo "Anmeldeobjekt besteht bereits."
else
  osascript -e "tell application \"System Events\" to make login item at end with properties {path:\"$DIR/OrbitHub-IC7300.command\", hidden:false}" >/dev/null 2>&1 \
    && echo "Anmeldeobjekt angelegt: Die Brücke startet nach dem Anmelden automatisch." \
    || echo "Anmeldeobjekt nicht angelegt – bei Bedarf in Systemeinstellungen › Allgemein › Anmeldeobjekte hinzufügen: $DIR/OrbitHub-IC7300.command"
fi

echo
echo "Starte die Brücke in einem eigenen Terminal-Fenster …"
echo "Falls macOS fragt: Mikrofonzugriff für Terminal ERLAUBEN (= Empfangston vom IC-7300)"
echo "und eingehende Verbindungen für python3 ERLAUBEN."
open "$DIR/OrbitHub-IC7300.command"
