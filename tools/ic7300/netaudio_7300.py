#!/usr/bin/env python3
"""OrbitHub – Ton zwischen Q8B und der IC-7300-Brücke auf dem Mac.

Legt in PipeWire/PulseAudio zwei virtuelle Geräte an und verbindet sie
per TCP mit rig7300_bridge.py:

  ic7300_rx  (Null-Sink)  <- Empfangston vom Mac (:4540)
             Abgriff für Digimode/Audio-Stream: "ic7300_rx.monitor"
  ic7300_tx  (Null-Sink)  -> Sendeton zum Mac (:4541)
             Digimode spielt mit pacat auf "ic7300_tx"

Format überall: s16le, 12 kHz, mono. Nur Standardbibliothek + pactl/pacat/parec.
"""
from __future__ import annotations

import logging
import os
import socket
import subprocess
import threading
import time

MAC = os.environ.get("IC7300_HOST", "")
RX_PORT = int(os.environ.get("RX_AUDIO_PORT", "4540"))
TX_PORT = int(os.environ.get("TX_AUDIO_PORT", "4541"))
RATE = "12000"

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
log = logging.getLogger("netaudio-7300")


def ensure_sink(name: str, desc: str) -> None:
    out = subprocess.run(["pactl", "list", "short", "sinks"], capture_output=True, text=True).stdout
    if any(line.split("\t")[1:2] == [name] for line in out.splitlines()):
        return
    subprocess.run(["pactl", "load-module", "module-null-sink", f"sink_name={name}",
                    f"rate={RATE}", "channels=1", "format=s16le",
                    f"sink_properties=device.description={desc}"], check=True,
                   capture_output=True, text=True)
    log.info("PipeWire-Gerät %s angelegt", name)


def rx_loop() -> None:
    """Mac -> ic7300_rx"""
    while True:
        try:
            ensure_sink("ic7300_rx", "IC-7300-Empfang")
            with socket.create_connection((MAC, RX_PORT), timeout=5) as sock:
                sock.settimeout(10)
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                proc = subprocess.Popen(["pacat", "--playback", "--device=ic7300_rx", "--raw",
                                         "--format=s16le", f"--rate={RATE}", "--channels=1",
                                         "--latency-msec=40"], stdin=subprocess.PIPE)
                log.info("Empfangston vom Mac verbunden")
                try:
                    while True:
                        data = sock.recv(2400)
                        if not data:
                            break
                        proc.stdin.write(data)
                        proc.stdin.flush()
                finally:
                    proc.terminate()
        except (OSError, subprocess.CalledProcessError) as exc:
            log.warning("Empfangston: %s", exc)
        time.sleep(3)


def tx_loop() -> None:
    """ic7300_tx.monitor -> Mac"""
    while True:
        try:
            ensure_sink("ic7300_tx", "IC-7300-Senden")
            with socket.create_connection((MAC, TX_PORT), timeout=5) as sock:
                sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
                proc = subprocess.Popen(["parec", "--device=ic7300_tx.monitor", "--raw",
                                         "--format=s16le", f"--rate={RATE}", "--channels=1",
                                         "--latency-msec=20"], stdout=subprocess.PIPE)
                log.info("Sendeton zum Mac verbunden")
                try:
                    while True:
                        data = proc.stdout.read(480)  # 20 ms
                        if not data:
                            break
                        sock.sendall(data)
                finally:
                    proc.terminate()
        except (OSError, subprocess.CalledProcessError) as exc:
            log.warning("Sendeton: %s", exc)
        time.sleep(3)


def main() -> None:
    if not MAC:
        raise SystemExit("IC7300_HOST (IP des Macs) fehlt – siehe ~/.config/orbithub-ic7300.env")
    threading.Thread(target=rx_loop, daemon=True).start()
    tx_loop()


if __name__ == "__main__":
    main()
