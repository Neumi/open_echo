# Open Echo web interface

The interface for the Open Echo sonar: a live echogram, all sonar settings, recording, depth mapping and
NMEA output. It's one HTML file, with an optional Python bridge.

| File | What it is |
|---|---|
| `echo_interface.html` | **The interface.** One self-contained file: sonar view, settings, dual frequency, recording and replay, depth mapping with a GPS, resonance finder, simulator. |
| `open_echo_bridge.py` | **Optional** Python bridge: hosts the page for other computers, shares this computer's serial ports, records without a browser, sends NMEA depth over the network. |
| `requirements.txt` | Python packages for the bridge. |

For hardware setup and flashing the firmware, see the [getting started guide](../GETTING_STARTED.md).

---

## Three ways to connect

| | How | Needs |
|---|---|---|
| **USB, directly** | Open the downloaded `echo_interface.html` (or the hosted copy), press **Connect**, pick the Arduino's port. | Chrome, Edge or Opera on a desktop computer (Web Serial). |
| **UNO R4 WiFi, over its own WiFi** | Download `echo_interface.html`, join the board's `OpenEcho-xxxx` network, open the downloaded file. The bridge address `192.168.4.1` (**Settings → Bridge**) is preset. | Any modern browser. |
| **Through the Python bridge** | Run `open_echo_bridge.py` on the computer the board is plugged into, open `http://<that-computer>:8080`. | Python 3 on the bridge computer, any browser on the viewing device (also tablets and phones). |

**Downloading the interface:** open [`echo_interface.html`](echo_interface.html) on GitHub and click **Download raw
file** (the download icon at the top right of the file), then double-click the downloaded file to open it in your
browser. If you downloaded the whole repository, you already have it.

All three work the same way inside the page: the sonar appears in the port list, and every setting can be
changed and saved. The bridge and the UNO R4 WiFi only pass the bytes through; the protocol is the same as
over USB.

> **Hosted copy:** the same page is hosted at <https://neumi.github.io/open_echo/app/>. It works over USB and
> with a bridge on the same computer (`localhost`). It can't reach the UNO R4 WiFi or a bridge on another
> computer: the hosted page is served over HTTPS, and browsers block connections from HTTPS pages to
> plain-HTTP devices on the local network. For those, download `echo_interface.html` and open it
> from your computer.

---

## 1. USB, directly

1. Open the downloaded `echo_interface.html` (double-click it) in Chrome, Edge or Opera.
2. Plug in the Arduino and press **Connect**. Pick its port in the browser's list.
3. Next time the page reconnects by itself (**Settings → Devices → Connect automatically**).

The **log** (**Settings → Advanced → Log**) shows the firmware's messages: the version and board, the measured
5 V supply, the TUSS4470 chip check, and any warnings.

> **Known problem, UNO R4 WiFi over USB:** connecting over USB doesn't work reliably at the moment. While its
> USB port is open, the board only sends about one ping every 10 seconds. Use the board's WiFi instead.
> The Uno R3 is not affected. The UNO R4 Minima uses its own USB port and hasn't been tested yet.

## 2. UNO R4 WiFi, over its own WiFi

1. Download `echo_interface.html` first: there's no internet while you're on the board's WiFi.
2. Power the board. A WiFi network **`OpenEcho-xxxx`** appears (password **`openecho`**).
3. Connect the computer to it.
4. Double-click the downloaded `echo_interface.html` to open it in a modern browser.
5. **Settings → Bridge**: the address **`192.168.4.1`** is preset (enter it again if you changed it). The sonar appears as *Open Echo UNO R4 WiFi · bridge* and
   connects.

Over WiFi the board sends about 5 pings per second at 1800 samples, because of its internal 115200 baud link
to the WiFi chip. Fewer samples per ping give more pings per second. One computer can be connected at a time;
a second one takes over. Details: [firmware README](../firmware/TUSS4470_arduino/README.md).

## 3. Through the Python bridge

```bash
pip install -r requirements.txt
python open_echo_bridge.py
```

Then open <http://localhost:8080> on this computer, or `http://<this-computer's-ip>:8080` on any other device in
the network (the bridge prints the address). The bridge's serial ports appear in the sonar and GPS port lists as
`… · bridge`. Pick one and press **Connect**.

A page opened from a bridge uses that bridge automatically. A page opened as a file can use one too:
**Settings → Bridge → Bridge address**: replace the preset `192.168.4.1` (the UNO R4 WiFi) with the bridge's
address and port, e.g. `localhost:8080` on the same computer or `192.168.1.50:8080` on another one.

### Typical setups

**Board on a Raspberry Pi or boat computer, view on a laptop or tablet**
```bash
python open_echo_bridge.py --sonar auto
```
`--sonar auto` keeps the first Arduino open and reconnects after unplugging or a reset. Every browser connected to
it sees the same data, and setting changes from one browser show up in the others.

**Logging without a browser**
```bash
python open_echo_bridge.py --sonar auto --gps auto --record
```
Writes `recordings/open_echo_<date>_<time>.oerec` (sonar; open it in the page with **⋯ → Replay a recording**)
and, with a GPS, `.oemap` (sonar + GPS; open it with **⋯ → Import survey file**). Recording can also be started
and stopped in **Settings → Bridge**, and the files can be downloaded there.

**GPS over the network** (phone GPS apps, boat networks): `--gps udp:10110`. A serial GPS on the bridge computer:
`--gps /dev/ttyACM0 --gps-baud 9600`, or `--gps auto` (u-blox, Prolific, Garmin, Sierra).

**Depth to OpenCPN or a chart plotter**: the bridge runs an NMEA 0183 TCP server on port 10110. In the page:
**Settings → Chart plotter output → Output: Network, via the bridge (TCP / UDP)**, then tick *Send depth to a chart plotter*. In OpenCPN, add a
connection: *Network, TCP, address = bridge computer, port 10110*. For UDP (unicast or broadcast), add
`--nmea-udp 255.255.255.255:10110`. `--nmea-tcp 0` switches the TCP server off.

Without a bridge, the page can also send the depth (`$SDDBT` + `$SDDPT`, once per second) to a serial port:
**Settings → Chart plotter output → Output: Serial port of this computer** (4800–115200 baud).

**A device that sends the sonar stream over UDP** (e.g. an ESP serial-to-WiFi bridge): `--sonar udp:5005`.
Commands go back to whoever sent the last datagram.

**Bridge to bridge** (board at computer A, viewers on network B, e.g. across a VPN):
```bash
# computer A (board)
python open_echo_bridge.py --sonar auto --forward-udp <ip-of-B>:5005
# computer B
python open_echo_bridge.py --sonar udp:5005
```
Commands from browsers on B go back to A the same way.

### Options

```
--host 0.0.0.0        listen address (127.0.0.1 = only this computer may connect)
--port 8080           HTTP / WebSocket port
--html FILE           interface file to serve (default: echo_interface.html next to the bridge)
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
-v, --verbose
```

Without `--sonar` / `--gps`, browsers open the bridge's serial ports on demand. A port stays open while a browser
uses it.

### Security

Anyone who can reach the bridge's port can see the data and change the sonar's settings. That's fine on a boat or
home network. Use `--host 127.0.0.1` to allow only this computer, or keep the bridge behind a VPN.

### How it fits together

Three typical setups: USB directly, the UNO R4 WiFi over its own WiFi, and a boat setup where a small computer
runs the bridge, records, and shares the sonar with any number of browsers and a chart plotter.

<img alt="Open Echo setups: USB, UNO R4 WiFi, and the Python bridge on a boat" src="../documentation/images/open_echo_setups.png">

Two more variants the bridge supports: a device that sends the sonar stream over UDP (`--sonar udp:5005`), and
bridge to bridge across networks (`--forward-udp`), see [Typical setups](#typical-setups).

### HTTP / WebSocket API

The page uses this API; other tools can too. The UNO R4 WiFi firmware answers `/api/info`, `/api/devices`,
`/api/recordings` (always empty) and `/ws` the same way.

| | |
|---|---|
| `GET /` | the interface |
| `GET /api/info` | bridge version, NMEA outputs, recording state |
| `GET /api/devices` | devices: `id`, `label`, `kind`, `role`, `open`, … |
| `WS /ws?dev=<id>&baud=<n>&role=sonar\|gps` | binary frames = raw bytes in both directions; text frames from the bridge = JSON state |
| `WS /ws?dev=nmea` | NMEA sentences to the chart plotter outputs |
| `POST /api/record` | `{"on": true}` / `{"on": false}` |
| `GET /api/recordings`, `GET /recordings/<name>` | list / download recordings |
