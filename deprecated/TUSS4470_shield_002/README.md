# Open Echo TUSS4470 Shield v2 (deprecated)

> [!WARNING]
> **This is the old shield version 002 and its software. It is no longer developed.**
> The current version is the **v3.2 shield** with firmware 3.2 and the web interface. It is in the
> [main folder of the repository](../../README.md); start with its
> [getting started guide](../../GETTING_STARTED.md).
>
> **v2 boards can use the new firmware 3.2 and the web interface** (recommended): the TUSS4470 is
> wired to the same Arduino pins. Set `VDRV_SENSE 0` and `NTC_SENSE 0` in `settings.h`, because v2
> has nothing on A1 and A2. The [getting started guide](../../GETTING_STARTED.md) has notes for v2
> boards wherever they differ (power supply, filter jumpers, transducer header).
>
> The old firmware and software below are kept so the information isn't lost.

## How v2 differs from v3.2

| | v2 (this folder) | v3.2 (current) |
|---|---|---|
| Drive voltage (VDRV) | External: Arduino VIN (≤ 12 V), XT30 (≤ 28 V), or an add-on MT3608 boost module | On-board boost converter, up to ≈ 34 V with jumper J2, switched by D7 |
| Filter capacitors (cINN / cFLT) | Pin-header jumpers: 40 / 200 kHz + CUSTOM | Solder bridges: 40 / 200 / 600 / 1000 kHz |
| Transducer connector | 2.54 mm pin header | Pluggable 3-pin terminal (SIG −, SIG +, SHIELD) |
| Measurements | Echo on A0 only | Echo on A0, VDRV on A1, NTC temperature on A2 |
| Arduino pins of the TUSS4470 | D2, D3, D8–D13, A0 | Same, plus D7 (boost), A1 (VDRV), A2 (NTC) |
| Firmware | The old sketches in [`arduino/`](arduino/), or **firmware 3.2** (with `VDRV_SENSE 0`, `NTC_SENSE 0`) | Firmware 3.2: Uno R3, UNO R4 WiFi, UNO R4 Minima (one sketch) |
| Software | [`echo_interface.py`](echo_interface.py) (PyQt) and the [`web/`](web/) FastAPI app, or the new web interface with firmware 3.2 | `web_interface/echo_interface.html` in the browser |

## What's in this folder

| Folder / file | What it is |
|---|---|
| [`TUSS4470_shield_hardware/TUSS4470_shield/`](TUSS4470_shield_hardware/TUSS4470_shield/) | KiCad project and production files of the v2 shield |
| [`arduino/TUSS4470_arduino/`](arduino/TUSS4470_arduino/) | RAW data firmware for the Uno ([guide](getting_started_TUSS4470_firmware.md)) |
| [`arduino/TUSS4470_arduino_r4/`](arduino/TUSS4470_arduino_r4/) | Same for the UNO R4 WiFi |
| [`arduino/NMEA_DBT_OUT/`](arduino/NMEA_DBT_OUT/) | Firmware that outputs depth as NMEA 0183 DBT instead of raw data |
| [`echo_interface.py`](echo_interface.py) | PyQt desktop interface ([guide](getting_started_interface.md)) |
| [`web/`](web/) | Browser interface served by Python ([guide](getting_started_web_interface.md)) |
| [`UART_UDP_relay.py`](UART_UDP_relay.py) | Relays the serial data to UDP |

## Capabilities and powering (from the former main README)

* **Capabilities:** drives transducers from 40–1000 kHz, filters the signal and sends raw echo
  data to the computer. It captures 1800 samples at 13.2 µs per sample (about 18 m range in water,
  8-bit resolution). Delays can be added in the code to reach further.
* **Firmware:** the RAW data firmware sends the echoes for processing on the computer; the NMEA
  firmware sends NMEA 0183 DBT depth directly (to a PC, a Pixhawk or marine electronics).
* **Interface:** the Python desktop software shows a live echogram and streams the depth over TCP.
* **Network:** a Pico W implementation (software only, in
  [`deprecated/PICOW2040_TUSS4470`](../PICOW2040_TUSS4470/)) sends the raw data over UDP to the
  Python interface.
* **Tested range:** more than 50 m in water, with a 150 kHz Seafarer transducer powered at 15–20 V
  from an MT3608 boost module on USB. The range values in the transducer table of the main README
  were measured this way.
* **Powering:** VDRV comes from the Arduino's VIN pin, the external XT30 connector, or an MT3608
  boost converter module that steps the USB 5 V up (soldered on by hand, see below).

---

# Getting started (v2)


The TUSS4470 is an ultrasonic driver and receiver IC designed for seamless interaction with ultrasonic transducers. The TUSS4470 Arduino Shield is a development board that enables quick evaluation of the TUSS4470's features using the Arduino UNO platform.

### Overview
This repository provides a quick-start guide and example Arduino sketches for experimenting with Time-of-Flight (ToF) applications using the TUSS4470. The shield is ideal for development, testing, and prototyping, but is not intended as a finished consumer product.

### Getting Started
Connect the shield to an Arduino UNO.

Upload one of the provided example sketches to explore different features of the TUSS4470.

Use the Python software to see the echoes.

### Ordering
The shield can be easily ordered via [JLCPCB](https://jlcpcb.com/?from=Neumi) or other PCB fabrication services.

<img alt="TUSS4470 schematic" src="/documentation/images/starter_kit.jpg">

> [!Note]
> I just got a few new boards, I sell as starter kits. Feel free to DM me on [Discord](https://discord.com/invite/rerCyqAcrw) if you're interested. Or send an email to: openechoes@gmail.com One assmebled board is 50€ + shipping. (10/2025)


<img alt="PCB overview TUSS4470" src="/documentation/images/shield_pinout.png">


## Electrical Connections
The TUSS4470 Shield is designed specifically for use with the Arduino UNO. It is not software- or pin-compatible with other Arduino boards at this time.

### Pin Connections
The shield interfaces with the Arduino UNO the following:
- SPI interface
- Four digital GPIOs
- Analog pin A0

### cINN and cFLT Filtering Capacitor Selection for Transducer Frequency
To support different ultrasonic transducers and their respective drive frequencies, the board provides preset capacitor options for <b/>40, 150, 200 (and 600) kHz</b>.

> [!Important]
> Use the onboard jumpers to select the appropriate cINN and cFLT values.

### Custom Capacitor Configuration
If you need to drive transducers at frequencies other than the provided presets and combinations (40 kHz, 150 kHz, 200 (and 600) kHz), you can customize the capacitor values:
- Desolder the default "CUSTOM" capacitors. (for cINN and cFLT)
- Solder your own calculated capacitor values onto the "CUSTOM" pads.

> [!TIP]
> Capacitors can be combined in parallel to achieve intermediate values.
> For example, to support 150 kHz, both the 200 kHz and CUSTOM capacitors are used in parallel to produce the required total capacitance.
> On board version 002, "Custom" is pre-selected to match the right capacitances <b/>together</b> with the 200kHz capacitors for 150kHz. 

Below is the electrical connection layout for the cINN and cFLT capacitors and jumpers:
<img alt="TUSS4470 schematic" src="/documentation/images/schematic_TUSS4470.png">

### Power Supply Options
The board supports two power input options:
- VIN (Arduino VIN pin):
Use this when the transducer operates at 12V max, as the Arduino cannot tolerate higher voltages.

- XT30 Connector:
Use this if you require higher voltage (up to 28V max) for more powerful transducers.

- MT3608 Boost Converter:
You can add an MT3608 boost converter to your board to generate a higher vDRV from the USB 5V supply. This solution is reliable and works well in many applications, such as powering marine transducers.
Simply take the MT3608 module (included in the starter kits), secure it to the shield with double-sided tape, and connect the three wires as shown:
<img alt="TUSS4470 schematic" src="/documentation/images/TUSS4470_MT3608.jpg">

> [!Tip]
> To get started, use a 12V power supply. Many ultrasonic transducers operate reliably at this voltage.
> 
> Lower voltages may not adequately excite the transducer, resulting in weak or no echo signals.
> 
> The MT3608 should not be turned much further than 22V, as it becomes unstable.

> [!Warning]
> Do not exceed 28V input. Higher voltages can damage the board or components. Ensure proper polarity!

### Transducer Connection
Connect your PZT crystal or preassembled ultrasonic transducer to the "Transducer" header:

- Top pin: Ground (GND) / Shield
- Bottom pin: Signal

> [!Important]
> Proper polarity is crucial to minimize electrical noise and ensure optimal performance.
> For transducer connections exceeding 10 cm in length, use coaxial cable. Connect the cable shield to the transducer ground (GND).

The recommended setup is illustrated below:
<img alt="TUSS4470 Board ready to use" src="/documentation/images/TUSS4470_shield002.jpg">

> [!Important]
> Always connect GND/Shield to the TOP pin on the transducer.
> Using the wrong pin increases powerline noise and significantly weakens the signal.

Below: Comparison of a transducer wired incorrectly (left half) vs. correctly (right half).
<img alt="Powerline noise on transducer cable shield" src="/documentation/images/powerline_noise.jpg">


<b/>Next Steps: Proceed to [Getting Started with Arduino TUSS4470 Firmware](getting_started_TUSS4470_firmware.md).</b>
