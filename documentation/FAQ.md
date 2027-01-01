# Frequently Asked Questions

Short answers to the questions we get most often. For setup, wiring and troubleshooting, see the
[getting started guide](../GETTING_STARTED.md).

**Contents:** [Buying a board](#buying-a-board) · [Transducers and range](#transducers-and-range) ·
[Side-scan](#side-scan) · [Software and integration](#software-and-integration) · [Other uses](#other-uses)

---

## Buying a board

### Where can I buy an assembled board?

From [Elecrow](https://www.elecrow.com/open-echo-tuss4470-development-shield.html). If it's out of stock there,
email `openechoes@gmail.com` to ask about availability. You can also have it made by a PCB assembly service: the
production files are in [`hardware/production/`](../hardware/production/).

### Do you ship to my country, and what does it cost?

For direct orders, email `openechoes@gmail.com` with your **country, postal code and the number of boards**, and
you'll get the total price, including shipping.

### Which version should I get?

**v3.2**, the current version. It makes its own transmit voltage (up to ≈ 34 V) from the Arduino's 5 V, so it needs no
extra power supply. Already have a v2 board? It works with the current firmware and interface too, see
[what's different](../GETTING_STARTED.md#2-whats-new-in-v32-compared-to-v2).

### What else do I need?

- an **Arduino Uno R3** (or compatible), **UNO R4 WiFi** or **UNO R4 Minima**
- a **transducer**
- a **USB cable** and a computer with Chrome, Edge or Opera

### Uno R3 or UNO R4 WiFi?

Use the **Uno R3** for a USB connection, for example to a Raspberry Pi. Use the **UNO R4 WiFi** if you want to connect
without a cable. The R4 WiFi doesn't work reliably over USB at the moment, and over WiFi it sends about 5 pings per
second ([details](../GETTING_STARTED.md#5-uno-r3-or-uno-r4-wifi-whats-different-for-you)).

---

## Transducers and range

### Which transducer should I use?

- **First test on the bench:** a 40 kHz car parking sensor.
- **Boats, lakes and rivers:** a 150 kHz or 200 kHz marine transducer.

The README has a [list of tested transducers](../README.md#transducers) with prices and links.

### Will my own transducer work?

Usually, yes. Normal passive marine transducers between **40 and 1000 kHz** generally work, including two-wire 200 kHz
types from fish finders and bait boats. Set the frequency in the interface and close the matching
[filter solder bridges](../GETTING_STARTED.md#choosing-the-filter-capacitors-cflt-and-cinn). If you don't know the
frequency, try the interface's **Resonance finder**.

### How do I connect it?

The signal wire (coax core) goes to **SIG +**, the coax shield to **SIG −**. See
[connecting the transducer](../GETTING_STARTED.md#connecting-the-transducer-j9).

### How deep can it measure?

**More than 50 m** is confirmed, in the Baltic Sea with a 150 kHz transducer on a v2 board. The v3.2 board drives the
transducer with a higher voltage, but 100 m or more has **not** been confirmed.

### What is the shortest distance it can measure?

It depends on the transducer, which keeps ringing for a moment after each ping and hides close echoes (the "blind
zone"). For shallow water, use fewer pulses and a lower drive voltage, and leave jumper J2 off.

### What drive voltage should I start with?

Start low, with J2 off, and raise it in the interface (5–20 V). Once that works, and if your transducer is rated for
it, fit J2 for ≈ 34 V.

---

## Side-scan

### Can Open Echo do side-scan?

Not out of the box. Individual elements of a Lowrance TripleShot have been tested, but there is no ready-made
side-scan view yet. You get the raw echoes and can build your own imaging from them.

### Do I need two boards for left and right?

Yes, plan one board per side, because each shield has one transducer channel. Let the boards ping alternately, so one
side doesn't pick up the other's echoes. Synchronizing two boards isn't built in.

### Can I switch between two frequencies, such as 455 and 800 kHz?

The drive frequency can be changed in the interface, which can also alternate between two frequencies. The filter
capacitors are set with solder bridges and can't be switched electronically, so one of the two frequencies may give
weaker echoes.

### Does it support CHIRP?

No, the firmware sends bursts at a single frequency.

### Do you have the pinout of the Lowrance TripleShot or Garmin transducers?

Not yet. Check the datasheet or wiring diagram first. Most marine transducers are passive, so a wrong connection
usually doesn't damage them. Extra contacts are often a temperature sensor (usually an NTC). If you have worked out a
pinout, please share it on [Discord](https://discord.com/invite/rerCyqAcrw) or in an issue.

---

## Software and integration

### Can I get the raw echo data?

Yes. Every ping is sent as raw samples, over USB or over WiFi with the UNO R4 WiFi. The interface can also
record and replay. The protocol is described in the [firmware README](../firmware/TUSS4470_arduino/README.md).

### Does it work with a Raspberry Pi?

Yes. Connect an Uno R3 to the Pi over USB and run the [Python bridge](../web_interface/README.md#3-through-the-python-bridge).
You can then open the interface on a laptop, tablet or phone in the same network.

### Does it work with an ESP32 or Raspberry Pi Pico?

The current firmware supports the Uno R3, UNO R4 WiFi and UNO R4 Minima. There is an older, no longer maintained
[Pico W firmware](../deprecated/PICOW2040_TUSS4470/) for the v2 shield, and a community project that uses an
ESP32 [Cheap Yellow Display](https://github.com/matztam/open_echo_cyd_display) as a screen for an RP2040-based Open Echo.

### Can it send depth to a chart plotter, Pixhawk, OpenCPN or Signal K?

It sends depth as standard **NMEA 0183** (`DBT` and `DPT`) over a serial port, or over the network through the
[Python bridge](../web_interface/README.md#typical-setups). This is experimental. Signal K can read NMEA 0183, but the
combination hasn't been tested yet.

---

## Other uses

### Can it tell mud, sand and gravel apart?

Not automatically. The strength and shape of the bottom echo do contain some information about hardness, so you can
record with a GPS and experiment. Keep all settings the same, or the recordings can't be compared.

### Can I use it for navigation, rescue or pool safety?

Only for experiments. Open Echo is a development board, **not a certified safety or navigation device**. Don't rely on
it where a wrong or missing reading could put someone in danger.

### Can you help with my project?

Questions are welcome on [Discord](https://discord.com/invite/rerCyqAcrw). For larger or commercial projects, email
`openechoes@gmail.com`.
