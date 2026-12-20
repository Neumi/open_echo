---
layout: default
title: Browser App
parent: Getting Started
nav_order: 2
---

# Open Echo Browser App

**[Open the app →](https://neumi.github.io/open_echo/app/)**

The Open Echo browser app is the complete Open Echo interface in a single web page. There is nothing to
install: open the page, connect the Arduino with the TUSS4470 shield over USB and click **Connect**.
It is the same file as [`web_interface/echo_interface.html`](https://github.com/Neumi/open_echo/blob/main/web_interface/echo_interface.html)
in the repository.

### Requirements
- A Chromium-based desktop browser (Chrome, Edge, Opera). The app talks to the Arduino through the
  Web Serial API, which Firefox and Safari don't support.
- Open Echo firmware 3.2 ([`firmware/TUSS4470_arduino`](https://github.com/Neumi/open_echo/tree/main/firmware/TUSS4470_arduino)),
  protocol v3. Older firmware with protocol v2 still connects, with fewer settings.
- Replays and the built-in simulator work in every browser, without hardware.

### Ways to connect
| Connection | Hosted app (this page) | App opened as a file |
|---|---|---|
| USB (Web Serial) | ✓ | ✓ |
| Python bridge on the same computer (`localhost`) | ✓ | ✓ |
| UNO R4 WiFi over WiFi, or a bridge on another computer | ✗ | ✓ |

The hosted app is served over HTTPS, and browsers block connections from HTTPS pages to plain-HTTP
devices on the local network. For the UNO R4 WiFi, download
[`echo_interface.html`](https://github.com/Neumi/open_echo/blob/main/web_interface/echo_interface.html), open it as a file, and
enter `192.168.4.1` under **Settings → Bridge**. Details are in the
[getting started guide](https://github.com/Neumi/open_echo/blob/main/GETTING_STARTED.md#7-connecting-the-uno-r4-wifi-over-wifi).

### Features
- Live echogram and current ping, with depth, water temperature and drive voltage (VDRV)
- All firmware settings adjustable at runtime, and saved on the sonar
- Record and replay (`.oerec`)
- Dual-frequency transducers (pings alternate between two settings sets, shown side by side)
- Depth output to a chart plotter as NMEA 0183 over a second serial port, or over the network via the bridge
- Resonance finder: sweeps the drive frequency to find the transducer's best frequency
- Depth mapping with a GPS: live depth grid and contours, exports as GeoTIFF, GeoJSON, KML, GPX, PNG and CSV
- Built-in sonar simulator

### Keyboard shortcuts
- `Space`: start/stop pinging
- `R`: record (sonar mode) / start-stop survey (mapping)
- `F`: full screen

### Offline use
The app is a single self-contained HTML file. To use it without internet access, save the page
(or download `echo_interface.html` from the repository) and open it directly in Chrome or Edge.
