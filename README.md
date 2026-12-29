# OrbitHub

🇬🇧 English | [🇩🇪 Deutsch](README.de.md)

<p align="center">
  <img src="docs/orbithub-banner.png" alt="OrbitHub: satellite passes, live globe and radio control for amateur radio" width="100%">
</p>

Self-hosted web application for predicting satellite passes for amateur radio use. OrbitHub computes all orbital data locally on your own hardware (e.g. a Raspberry Pi) — your observation location and usage data never leave your own network.

At the heart of it is the question every satellite observer asks: when and where in the sky will a given satellite next be visible, and for how long? OrbitHub answers this with precise predictions tailored to your own location.

## Features

- **Dashboard** – live globe with all active amateur radio satellites, countdown to the next audible pass, last heard satellite, the whole catalog as an animated swarm, and orbital data freshness.
- **Satellite catalog** – searchable list of all available satellites with NORAD ID.
- **Passes** – rise, culmination, and set times for a chosen satellite over an adjustable time range, including maximum elevation and azimuth.
- **Map** – interactive world map with live position and ground track, your own location, and visibility radius.
- **Visual** – prediction of visible passes of bright objects (e.g. the ISS), including sun and observer position matching.
- **Downloads** – export orbital data as a TLE file (2-line or 3-line format), also available as a fixed link for automatic import into external satellite tracking software.
- **Statistics** – history of TLE updates and system load.
- **Settings** – your own location, callsign, Maidenhead locator, and two separate horizon masks: one for radio (passes, watchlist, polar plot, exports) and one for visual observation (Visual page) – because radio signals often still reach you where trees or rooftops block the view.
- **IC-705** – control of an ICOM IC-705 via the network (using [kappanhang](https://github.com/nonoo/kappanhang) as rigctld bridge): automatic Doppler correction, mode selection per transponder, manual frequency entry, live display of the radio, and receive audio streamed to the browser. Passes can be clicked to show a polar plot and an audibility rating.
- **AMSAT Live** – current reception reports from [status.amsat.org](https://status.amsat.org/): which satellites were actually heard recently and in which mode, with your next pass and a button that sets the IC-705 to the matching frequency and mode. **Live observation** lets the IC-705 run unattended: every reported satellite is tuned automatically as soon as it rises above 10° – the highest one wins. New satellites with temporary SatNOGS IDs are matched automatically.
- **Digital modes** – receive and transmit FT8, FT4 and WSPR with the IC-705, right in the browser. Decoding uses the WSJT-X decoders; QSOs work like in WSJT-X (double-click, auto sequence up to 73, ADIF log). Large display with frequency, Po/ALC/SWR, a QSO panel (call, country, distance, reports, current transmission), band activity with band-change markers and a waterfall. Automatic audio level from the ALC per band, SWR test button, STOP/Esc, dry run without PTT. Spots can be reported to PSK Reporter and WSPRnet.
- **Automatic tracking** – one button and the radio tunes every reported satellite in turn, with Doppler correction, automatic squelch, and switching between satellites and frequencies.
- **Repeaters** – repeater list (data: DL3EL) with radius, band filter, shift, tone and scan.
- **IC-7300** – second radio via a bridge on a Mac (USB), with tuner, power limit and digital modes. Set up with the scripts in `tools/ic7300/`.
- **History** – changelog of the application itself.

## Technology

- Backend: [FastAPI](https://fastapi.tiangolo.com/) with Jinja2 templates
- Orbit calculation: [Skyfield](https://rhodesmill.org/skyfield/)
- Orbital data sources: [CelesTrak](https://celestrak.org/) and [SatNOGS](https://db.satnogs.org/) (automatic fallback)
- Deployment: Docker / Docker Compose

## Requirements

- Docker and Docker Compose
- Tested on a Raspberry Pi 3B, but runs on any Docker host (including x86)

## Installation

```bash
git clone <repo-url> orbithub
cd orbithub
cp data/observer-settings.example.json data/observer-settings.json
```

Enter your own location in `data/observer-settings.json` (callsign, Maidenhead locator, or latitude/longitude). Alternatively, this can be done conveniently after startup via the **Settings** page in the web interface.

```bash
docker compose up -d --build
```

OrbitHub is then reachable at `http://<host>:8765`.

### Configuration

| Environment variable | Default | Meaning |
| --- | --- | --- |
| `ORBITHUB_REFRESH_HOURS` | `6` | Interval for automatically fetching fresh orbital data |

The port can be changed in `docker-compose.yml` via the `ports` entry. All runtime data (orbital data, settings, history) lives in the `data/` directory, which is mounted as a volume and survives restarts and updates.

### Installing on a Raspberry Pi

OrbitHub can be installed directly on a Raspberry Pi. You'll need a Raspberry Pi running a current Raspberry Pi OS and an existing internet connection.

1. **Update the system**

   ```bash
   sudo apt update
   sudo apt upgrade -y
   ```

2. **Install Git** (if not already installed)

   ```bash
   sudo apt install git -y
   ```

3. **Download OrbitHub**

   ```bash
   git clone https://github.com/OrbitHubApp/orbithub.git
   cd orbithub
   ```

4. **Install OrbitHub**

   Follow the installation steps above to install the required dependencies and configure OrbitHub. Once set up, OrbitHub can be started on the Raspberry Pi and accessed via a web browser on the local network.

Full installation guide, starting from a bare Raspberry Pi: https://orbithubapp.de/installation/

## Setting up digital modes (FT8 / FT4 / WSPR)

You need the IC-705 connection via kappanhang (see [tools/rig/README.md](tools/rig/README.md)), built with `tools/rig/kappanhang-fixes.patch` – among other things the patch adds the Po, ALC and SWR meters to rigctld.

1. **Install the digimode service on the host** (no sudo, only fetches the WSJT-X decoders into `~/digimode/pkg`):

   ```bash
   sh tools/digimode/install.sh
   ```

   `digimode.service` then runs as a user service on port 8767; OrbitHub in the container reaches it via `host.docker.internal`.

2. **Prepare the IC-705:** mode USB-D and in the menu **SET › Connectors › MOD Input › DATA MOD = WLAN** – otherwise the radio keys up but puts out no power. Set the output power on the radio.

3. Enter **callsign and locator** under **Settings**.

4. **Receive:** open **Digital modes** under *Radio* in the menu, pick mode and band, press **▶ Empfang**. OrbitHub tunes the IC-705 to the dial frequency in USB-D.

5. **Transmit:**
   - Under *Senden erlaubt auf* tick only the bands with a suitable antenna.
   - **TEST · SWR** sends a 5-second carrier and shows SWR/Po/ALC.
   - Untick **Probelauf** (dry run), then **CQ rufen** or **double-click** a station – the sequence runs automatically.
   - **STOP** or the **Esc** key ends any transmission immediately.
   - *Pegel automatisch (ALC)* calibrates the audio level per band during the first transmissions.

6. **Connection lost?** **⟳ Neu verbinden** (IC-705 and digital page) restarts kappanhang and resumes receiving.

## License

Released under the [MIT license](LICENSE).

## Acknowledgments

Developed by Christian Henkel (DL7AG) for amateur radio use. Contributions and pull requests are welcome.

