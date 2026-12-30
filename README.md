<div align="center">
  <img align="right" style="width:300px" alt="Open Echo Cover" src="documentation/images/open_echo_logo.svg">
</div>

## Universal Open-Source SONAR Controller and Development Stack

An ongoing open-source hardware and software project for building sonar systems for testing, boating, bathymetry, and research.

[Getting Started Guide](GETTING_STARTED.md) | [Live App](https://neumi.github.io/open_echo/app/) | [Web Interface](web_interface/) | [Firmware](firmware/TUSS4470_arduino/) | [Hardware Files](hardware/) | [Changelog](CHANGELOG.md) | [Discord](https://discord.com/invite/rerCyqAcrw)

## Overview

Open Echo makes SONAR technology accessible for developers, researchers, and hobbyists. It supports a wide variety of commercial and DIY ultrasonic transducers in water, air, and other media and materials, covering frequencies from 40 kHz up to 1000 kHz.

Open Echo is built for research, for learning how sonar works, for giving old boat transducers a second life, and for developing custom ultrasound applications. Projects range from simple experiments with cheap car parking sensors to advanced multi-frequency marine transducers. People use it to log depth on a yacht, map lakes, explore side-scan technology, or add depth sensing to autonomous boats and other robotics projects.

<img alt="Open Echo shield v3.2 on an Arduino" src="documentation/images/TUSS4470_shield003.jpg" width="700">

### Key Features

* **Universal Transducer Support:** commercial and DIY transducers from 40 to 1000 kHz, in water, air, and other media and materials.
* **On-Board Boost Converter (new in v3.2):** the latest shield generates up to ≈ 34 V drive voltage directly from the Arduino's 5 V. No extra power supply needed, unlike the previous v2 shield.
* **Uno R3 and UNO R4 WiFi:** one firmware for both. The UNO R4 WiFi opens its own WiFi network, so a laptop or tablet can show the sonar without a cable.
* **Browser Interface:** a single HTML file, nothing to install. Live echogram, depth, water temperature and drive voltage, all sonar settings, recording and replay.
* **Depth Mapping and Chart Plotters (experimental):** survey with a GPS and export depth maps (GeoTIFF, KML, GeoJSON, …), or send the depth as NMEA 0183 to a chart plotter or Pixhawk.
* **Tested Range:** confirmed depth tracking of more than 50 m in the Baltic Sea, with a 150 kHz NASA transducer.

## The v3.2 Shield

The current board is the **TUSS4470 shield v3.2**. It stacks on an Arduino Uno R3, UNO R4 WiFi or UNO R4 Minima and drives the transducer with the TI TUSS4470 ultrasonic driver.

<img alt="Shield v3.2: jumpers, connectors and solder bridges" src="documentation/images/TUSS4470_shield003_overview.png">

| | |
|---|---|
| **Drive voltage** | Boost converter, ≈ 34 V with jumper J2 (5–20 V from the TUSS4470's regulator without it), or an external supply up to 40 V on J1 |
| **Frequency** | 40–1000 kHz; filter capacitors selected with solder bridges (40 / 200 / 600 / 1000 kHz) |
| **Recording window** | ≈ 190 m on the Uno R3 (20000 samples), ≈ 115 m on the UNO R4 (12000 samples) at the finest setting of 13 µs per sample; up to 8× longer with a coarser one ([why these limits?](#recording-window-and-real-range)) |
| **Measurements** | echo on A0, drive voltage (VDRV) on A1, water temperature (NTC) on A2, the Arduino's own 5 V |
| **Connection** | USB (all boards); WiFi access point on the UNO R4 WiFi |

On the [v3.2 layout](https://ecadforge.app/?url=https%3A%2F%2Fgithub.com%2FNeumi%2Fopen_echo%2Fblob%2Fmain%2Fhardware%2FTUSS4470_shield.kicad_pcb&view=pcb), the three analog measurements appear on `J6` pins 1–3. The [schematic](https://ecadforge.app/?url=https%3A%2F%2Fgithub.com%2FNeumi%2Fopen_echo%2Fblob%2Fmain%2Fhardware%2FTUSS4470_shield.kicad_sch&view=schematic) labels them `ADC` (A0, echo), `vDRV_ADC` (A1, drive voltage) and `NTC` (A2, water temperature).

**Have a v2 board?** Firmware 3.2 and the web interface work on v2 boards too (the TUSS4470 uses the same Arduino pins); the [getting started guide](GETTING_STARTED.md) has notes for v2 wherever it differs. What changed from v2 to v3.2 is explained [there](GETTING_STARTED.md#2-whats-new-in-v32-compared-to-v2). The full list of changes is in the [changelog](CHANGELOG.md).

### Recording Window and Real Range

The recording window is how long the board listens after each ping. It isn't the depth you can expect to measure.

* **Uno R3:** sends each sample to the computer while it takes the next one, so its small memory (2 KB) doesn't limit the ping length. The 20000 samples are a limit set in the software.
* **UNO R4:** stores the whole ping in its 32 KB of RAM and sends it afterwards. That's why it stops at 12000 samples.

In normal use, a longer window doesn't help:

* **The echo is the limit, not the recording.** On its way to the bottom and back, the sound spreads out and the water absorbs part of it, more so at higher frequencies. At some depth the echo disappears in the noise, and any samples after that only record noise. The confirmed range so far is more than 50 m, well inside the window of both boards.
* **Longer windows mean fewer pings.** Sound needs about 0.26 s for 190 m down and back, so at most 3 to 4 pings per second are possible.

If you do need a longer window, for example with a strong low-frequency transducer, choose a longer sample period: 26 µs doubles the window, 104 µs makes it 8× as long, with coarser depth steps (about 1 cm per sample at 13 µs, 8 cm at 104 µs).

## Getting Started

1. **Set the jumpers:** J8 on "boost", J2 fitted for maximum range, and close the cFLT/cINN solder bridges for your transducer's frequency.
2. **Connect the transducer** to J9: the wire carrying the signal (the core of a coax cable) to **SIG +**, the coax shield to **SIG −**.
3. **Flash the firmware:** open [`firmware/TUSS4470_arduino/TUSS4470_arduino.ino`](firmware/TUSS4470_arduino/) in the Arduino IDE, select your board and upload.
4. **Open the interface** in Chrome, Edge or Opera: the [live app](https://neumi.github.io/open_echo/app/) (USB), or [`echo_interface.html`](web_interface/echo_interface.html), downloaded to your computer and opened from there (USB and WiFi).
5. **Connect:** over USB (Connect button), or with the UNO R4 WiFi over its `OpenEcho-xxxx` WiFi network.

The [getting started guide](GETTING_STARTED.md) explains every step in detail, including the differences between the Uno R3 and the UNO R4 WiFi.

UNO R4 WiFi with a Raymarine CPT-S transducer:

<img alt="UNO R4 WiFi with the v3.2 shield and a CPT-S transducer" src="documentation/images/uno_R4_CPTS_wifisetup.jpg" width="700">

### Getting the Hardware

1. **Elecrow (Pre-Built):** Buy a fully assembled and tested board here: [Elecrow Open Echo TUSS4470](https://www.elecrow.com/open-echo-tuss4470-development-shield.html)
2. **Build Your Own:** Order the board, fully assembled if you like, from a PCB assembly service of your choice. Ready-made production files are in [`hardware/production/`](hardware/production/), the KiCad project is in [`hardware/`](hardware/).
3. **Directly from me (Germany/EU):** If Elecrow is out of stock or you want to reduce shipping costs within Germany, email me at: `openechoes@gmail.com`.

> **Note:** All profits go directly toward supporting the project. Please understand that I can only provide support if you order the boards directly from me or Elecrow.

## Repository Layout

| Folder | What it is |
|---|---|
| [`hardware/`](hardware/) | KiCad 10 project of the v3.2 shield, components and production files |
| [`firmware/`](firmware/TUSS4470_arduino/) | Firmware 3.2 for Uno R3, UNO R4 WiFi and UNO R4 Minima |
| [`web_interface/`](web_interface/) | The browser interface (`echo_interface.html`) and the optional Python bridge |
| [`documentation/`](documentation/) | Images for the documentation |
| [`deprecated/`](deprecated/) | Previous boards and software, including the **v2 shield** with its PyQt interface |
| [`development/`](development/) | Experiments in progress (phased array, Doppler, reverse engineering) |

## Open Echo Interface

The interface runs in the browser and talks to the Arduino over Web Serial (USB), or over the network to the UNO R4 WiFi or the optional [Python bridge](web_interface/README.md). It shows a live echogram with the detected depth, water temperature and drive voltage, lets you change all sonar settings at runtime, and can record, replay, map depths with a GPS and send NMEA depth to a chart plotter. More in the [web interface README](web_interface/README.md).

**Try it now:** the [live app](https://neumi.github.io/open_echo/app/) runs in your browser without installing anything. Without hardware, its simulation shows how it works. With a board, it connects over USB.

**Using the UNO R4 WiFi over WiFi?** The live app can't connect to it, because browsers don't let a page from the web reach devices on the local network. Use the downloaded file instead:

1. Open [`echo_interface.html`](web_interface/echo_interface.html) on GitHub and click **Download raw file** (the download icon at the top right of the file). Do this before you join the board's WiFi, which has no internet.
2. Connect your computer to the board's `OpenEcho-xxxx` WiFi network.
3. Double-click the downloaded file to open it in a modern browser. Chrome, Edge or Opera are recommended, as they also work over USB.

The interface with a dual-frequency Raymarine CPT-S transducer, tested in air (UNO R4 WiFi over WiFi, 4× speed). The first half runs at 80 kHz; halfway through, the frequency was switched to 200 kHz by hand:

<img alt="Open Echo interface with a Raymarine CPT-S in air, 80 kHz then 200 kHz" src="documentation/images/open_echo_CPTS_80_200kHz.gif" width="960">

## Test Results: Baltic Sea

Recorded with the previous **v2 shield** and a built-in 150 kHz SEAFARER transducer, powered at 15–20 V via an MT3608 boost converter from USB (the v3.2 shield drives up to ≈ 34 V). Data capture in the plots begins at the bottom.

<table>
  <tr>
    <td align="center">
      <img src="documentation/images/baltic_sea_tests/38m_range.png" alt="38m Range" width="250"/><br/>
      <sub><b>38 m range test</b></sub>
    </td>
    <td align="center">
      <img src="documentation/images/baltic_sea_tests/kiel_channel.png" alt="Kiel Channel" width="250"/><br/>
      <sub><b>Kiel Channel sand and mud</b></sub>
    </td>
    <td align="center">
      <img src="documentation/images/baltic_sea_tests/stollergrund.png" alt="Stollergrund" width="250"/><br/>
      <sub><b>Slope near Stollergrund</b></sub>
    </td>
  </tr>
  <tr>
    <td align="center">
      <img src="documentation/images/baltic_sea_tests/stones_sand.png" alt="Stones and Sand" width="250"/><br/>
      <sub><b>Stones and sandy seabed</b></sub>
    </td>
    <td align="center">
      <img src="documentation/images/baltic_sea_tests/fish.png" alt="Fish" width="250"/><br/>
      <sub><b>Fish detection</b></sub>
    </td>
    <td align="center">
      <img src="documentation/images/baltic_sea_tests/multi_reflections_seaweed.png" alt="Multiple Reflections" width="250"/><br/>
      <sub><b>Multiple reflections and seaweed</b></sub>
    </td>
  </tr>
</table>

## Transducers

Open Echo has been tested with multiple transducers. Here is a curated list of tested hardware:

| Transducer Name | Rating | Description | Freq. | Range Air/Water | Price | Link |
| --- | --- | --- | --- | --- | --- | --- |
| NASA / Seafarer 150kHz | ⭐⭐⭐ | NASA in-hull boat transducer for echo sounding / fish-finding | 150kHz | >2m / >50m | 50-100€ | [Link](https://www.nasamarine.com/product/depth-transducer-with-7-metre-cable/7) |
| Raymarine CPT-S | ⭐⭐⭐ | High-quality in-hull transducer with two frequencies | 50/200kHz | 2m / >50m | 200€ | [Link](https://www.raymarine.com/de-de/unsere-produkte/fischfinder-und-sonarmodule/fischfindergeber/cpt-s-durchbruchgeber) |
| Lowrance Tripleshot | ⭐⭐⭐ | Sidescan transducer (three FANS + temp + down-scan) | 200/455/600kHz | 0m / >20m | 200€ | [Link](https://www.echolotzentrum.de/shop/lowrance-tripleshot-heckgeber/) |
| Cheap Bathymetry | ⭐⭐⭐ | Good range and price/performance (can be hard to order) | 200kHz | 2m / >30m | 25€ | [Link](https://www.alibaba.com/product-detail/Range-customization-lakes-river-surveys-no_1600829423846.html) |
| Car Parking Sensor | ⭐⭐ | Great for air, works in water (not recommended for marine) | 40kHz | >7m / >30m | 5€ | [Link](https://de.aliexpress.com/item/1005006546490802.html) |
| Water Flow Sensor | ⭐⭐ | Cheap (Air & Water). Very narrow beam in water (~5°)! | 1000kHz | 0.25m / >10m | 16€ (5pcs) | [Link](https://de.aliexpress.com/item/32818381566.html) |
| Sinter Glass (Air Only) | ⭐ | Sinter glass matching layer, strictly for air use | 200kHz | 0.8m / (>8m) | 10€ | [Link](https://de.aliexpress.com/item/1005006007865920.html) |
| Encapsulated Transducers | ⭐ | Good for short-range testing at higher frequencies | 200-400kHz | ?m / ?m | 9-18€ | [Link](https://de.aliexpress.com/item/4000389134890.html) |
| Small PZT Only | ⭐ | Bare component, only for raw experimentation | 200kHz | 0.2m / ?m | 10€ | [Link](https://de.aliexpress.com/item/1005007032482539.html) |

> **Note:** The range values were measured with the v2 shield on an Arduino Uno, with an MT3608 boost converter set to 20 V for `vDRV`. The v3.2 shield drives up to ≈ 34 V, so expect at least these ranges. Consider them approximate.

> **Tip:** Lower frequencies propagate farther, while higher frequencies produce narrower beams and more detailed echoes. For bathymetry, the first four options work best. Most commercial marine-grade transducers are suitable as long as they operate between 40 and 1000 kHz.

## Media & Resources

### Videos

[![Latest Project Update](https://img.youtube.com/vi/XF7rNGt6UYA/maxresdefault.jpg)](https://www.youtube.com/watch?v=XF7rNGt6UYA)

https://www.youtube.com/watch?v=R3_NO2F7PsI  
https://www.youtube.com/watch?v=msbLVsY8xhQ  
https://www.youtube.com/watch?v=eJ8jVEQSx_Y  
https://www.youtube.com/watch?v=Bxh3rWd5RZk  
https://www.youtube.com/watch?v=UDYWQIizN7A  

### Links

* [Rapp Instruments: Side-Scan Sonar Info](https://www.rapp-instruments.de/RemoteSensing/Roves/sidescan/sidescan.htm)
* [Related Sonar Explanation Video](https://www.youtube.com/watch?v=ZtUkt8Q4EJE)

## Acknowledgments & Support

Thanks to our contributors:
* Check out the [Cheap Yellow Display Implementation](https://github.com/matztam/open_echo_cyd_display) by @matztam.
* Thanks to [@JohnCHarrington](https://github.com/JohnCHarrington/open_echo) for the firmware and software contributions.

### Star History
[![Star History Chart](https://api.star-history.com/svg?repos=Neumi/open_echo&type=date&legend=top-left)](https://www.star-history.com/#Neumi/open_echo&type=date&legend=top-left)

## Citation

If you use `open_echo` in your work or research, please cite the project:

* **ORCID:** [![ORCID](https://img.shields.io/badge/ORCID-0009--0003--9829--8959-green?logo=orcid&logoColor=white)](https://orcid.org/0009-0003-9829-8959) [0009-0003-9829-8959](https://orcid.org/0009-0003-9829-8959)

**BibTeX:**

```bibtex
@misc{open_echo,
  author       = {Jan Neumann},
  title        = {open\_echo},
  year         = {2026},
  publisher    = {GitHub},
  journal      = {GitHub Repository},
  howpublished = {\url{https://github.com/Neumi/open_echo}},
  note         = {ORCID: https://orcid.org/0009-0003-9829-8959}
}
```
