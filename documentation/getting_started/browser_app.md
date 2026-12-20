---
layout: default
title: Browser App
parent: Getting Started
nav_order: 5
---

# Open Echo Browser App

**[Open the app →](https://neumi.github.io/open_echo/app/)**

The Open Echo browser app is the complete Open Echo interface in a single web page. There is nothing to
install: open the page, connect the Arduino with the TUSS4470 shield over USB and click **Connect**.

### Requirements
- A Chromium-based desktop browser (Chrome, Edge, Opera). The app talks to the Arduino through the
  Web Serial API, which Firefox and Safari don't support.
- Open Echo firmware with protocol v2 or v3 (`TUSS4470_arduino` firmware). Protocol v3 (firmware 3.x)
  unlocks all TUSS4470 settings and the status per echo.
- Replays and the built-in simulator work in every browser, without hardware.

### Features
- Live echogram and current ping, with all firmware settings adjustable at runtime
- Record and replay (`.oerec`, same format as the Python interface)
- Dual-frequency transducers (pings alternate between two settings sets, shown side by side)
- Depth output to a chart plotter as NMEA 0183 over a second serial port
- Resonance finder: sweeps the drive frequency to find the transducer's best frequency
- Depth mapping with a GPS on a second serial port: live depth grid and contours, exports as GeoTIFF,
  GeoJSON, KML, GPX, PNG and CSV
- Built-in sonar simulator

### Keyboard shortcuts
- `Space`: start/stop pinging
- `R`: record (sonar mode) / start-stop survey (mapping)
- `F`: full screen

### Offline use
The app is a single self-contained HTML file. To use it without internet access, save the page
(or download `echo_interface.html` from the repository) and open it directly in Chrome or Edge.
