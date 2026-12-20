# Open Echo web interface + bridge

Two files that work together or alone:

| File | What it does |
|---|---|
| `echo_interface.html` | The complete Open Echo interface (sonar, settings, dual frequency, recording, depth mapping, resonance finder, simulator). One self-contained file. |
| `open_echo_bridge.py` | Optional Python bridge: serves the page, connects serial ports and UDP sources to it (also from other computers), outputs NMEA depth over the network and records on its side. |

The Open Echo protocol is unchanged. The bridge only moves bytes: the browser sends the same commands it would
send over a USB cable, so every setting can be changed through the bridge too.

## 1. Without the bridge (standalone)

Open `echo_interface.html` in Chrome, Edge or Opera (double-click, or https://neumi.github.io/open_echo/app/),
plug in the Arduino and press **Connect**. That uses Web Serial and needs nothing else.

## 2. With the bridge

```bash
pip install -r requirements.txt
python open_echo_bridge.py
```

Then open http://localhost:8080 on this computer, or `http://<this-computer's-ip>:8080` on any other computer,
tablet or phone in the network (the bridge prints the address). The bridge's serial ports appear in the sonar and
GPS port lists as `… · bridge`. Pick one and press Connect. Web Serial isn't needed on the viewing device, so this
also works in Firefox, Safari and on phones.

A page opened from a bridge uses that bridge automatically. A page opened as a file or from GitHub Pages can use a
bridge too: **Settings → Bridge → Bridge address**, e.g. `localhost:8080`.

> GitHub Pages is HTTPS, and browsers block unencrypted connections from HTTPS pages to other computers.
> From GitHub Pages you can only use a bridge on the same computer (`localhost`). For a bridge on another computer,
> open the page from the bridge itself (`http://<bridge-ip>:8080`) or use the HTML file.

### Typical setups

**Board on a Raspberry Pi / boat computer, view on a laptop or tablet**
```bash
python open_echo_bridge.py --sonar auto
```
`--sonar auto` keeps the first Arduino / USB-serial open and reconnects after unplugging or a reset. Every browser
connected to it sees the same data, and setting changes from one browser show up in the others.

**Headless logging (no browser needed)**
```bash
python open_echo_bridge.py --sonar auto --gps auto --record
```
Writes `recordings/open_echo_<date>_<time>.oerec` (sonar, opens with *⋯ → Replay a recording*) and, with a GPS,
`.oemap` (sonar + GPS, opens as a survey with *⋯ → Import survey file*). Recording can also be started and stopped
in **Settings → Bridge**, and the files can be downloaded there.

**GPS over the network** (phone GPS apps, boat networks): `--gps udp:10110`. A serial GPS on the bridge computer:
`--gps /dev/ttyACM0 --gps-baud 9600` or `--gps auto` (u-blox, Prolific, Garmin, Sierra).

**Depth to OpenCPN / a chart plotter**: the bridge runs an NMEA 0183 TCP server on port 10110. In the interface:
**Settings → Chart plotter output → Output: Network, via the bridge**, then tick *Send depth*. In OpenCPN, add a
connection: *Network, TCP, address = bridge computer, port 10110*. For UDP (unicast or broadcast) add
`--nmea-udp 255.255.255.255:10110`. `--nmea-tcp 0` switches the TCP server off.

**ESP / WiFi bridge that sends the serial stream over UDP** (same format as the PyQt interface): `--sonar udp:5005`.
Commands go back to whoever sent the last datagram.

**Bridge to bridge** (board at computer A, interface on network B, e.g. across a VPN):
```bash
# computer A (board)
python open_echo_bridge.py --sonar auto --forward-udp <ip-of-B>:5005
# computer B
python open_echo_bridge.py --sonar udp:5005
```
Commands from browsers on B go back to A over the same UDP path.

### Options

```
--host 0.0.0.0        listen address (127.0.0.1 = only this computer may connect)
--port 8080           HTTP / WebSocket port
--sonar SPEC          auto | serial port (/dev/ttyACM0, COM3) | udp:PORT    keep this device open
--baud 1000000        sonar baud rate (UART_BAUD in the firmware)
--gps SPEC            auto | serial port | udp:PORT
--gps-baud 9600
--udp PORT            extra UDP listener offered in the port lists (repeatable)
--forward-udp H:P     also send the sonar stream to another bridge; commands come back
--nmea-tcp 10110      NMEA depth TCP server, 0 = off
--nmea-udp H:P        NMEA depth via UDP (repeatable)
--record              start recording right away (needs --sonar)
--record-dir DIR      default: ./recordings
--sound-speed, --draft   stored in .oemap recordings
```

Without `--sonar` / `--gps`, browsers open the bridge's USB serial ports on demand. A port stays open while a
browser uses it.

### Security

Anyone who can reach the bridge's port can see the data and change the sonar's settings. That's fine on a boat or
home network. Use `--host 127.0.0.1` to allow only this computer, or keep the bridge behind a VPN.

## How it fits together

```
 Arduino ─USB─┐                                  ┌─ browser (Web Serial, standalone)
              │                                  │
 Arduino ─USB─┤                                  │
 GPS ─────────┤  open_echo_bridge.py  ──WebSocket─┼─ browser on this computer
 ESP (UDP) ───┤   · serves the page               ├─ browser on another computer / tablet
 bridge (UDP)─┘   · recording                     │
                  · NMEA TCP/UDP ──► OpenCPN     └─ …
                  · UDP forward ──► another bridge
```

HTTP / WebSocket API (for other tools):

| | |
|---|---|
| `GET /` | the interface |
| `GET /api/info` | bridge version, NMEA outputs, recording state |
| `GET /api/devices` | devices: `id`, `label`, `kind`, `role`, `open`, … |
| `WS /ws?dev=<id>&baud=<n>&role=sonar\|gps` | binary frames = raw bytes in both directions; text frames from the bridge = JSON state |
| `WS /ws?dev=nmea` | NMEA sentences to the chart plotter outputs |
| `POST /api/record` | `{"on": true}` / `{"on": false}` |
| `GET /api/recordings`, `GET /recordings/<name>` | list / download recordings |

`echo_interface.html` in this folder is the bridge-capable version of `../echo_interface.html`. The PyQt
interface (`../echo_interface.py`) is unchanged.
