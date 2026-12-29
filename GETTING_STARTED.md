# Open Echo TUSS4470 shield v3.2 – Getting started

Open Echo is an open-source sonar (echo sounder). This shield sits on an Arduino, drives an
ultrasonic transducer with the TI TUSS4470 chip, and records the returning echoes. A web page
on your computer shows them as a live echogram, finds the bottom, and can record, map and
send the depth to a chart plotter.

This guide covers the **v3.2 hardware**, the **firmware 3.2** (one sketch for the Arduino Uno R3
and the UNO R4 WiFi / Minima) and the **web interface**.

> **Have a v2 board?** Most Open Echo shields in use are v2, and almost everything here applies to
> them too: the firmware 3.2 and the web interface work on v2 boards (the TUSS4470 is wired to the
> same Arduino pins). Look for the **v2 board** notes: they explain what's different, mainly the
> power supply, the filter jumpers and two settings in the firmware.

**Contents**

1. [What you need](#1-what-you-need)
2. [What's new in v3.2 (compared to v2)](#2-whats-new-in-v32-compared-to-v2)
3. [Setting up the board (jumpers and connectors)](#3-setting-up-the-board)
4. [Flashing the firmware](#4-flashing-the-firmware)
5. [Uno R3 or UNO R4 WiFi: what's different for you](#5-uno-r3-or-uno-r4-wifi-whats-different-for-you)
6. [Using the web interface](#6-using-the-web-interface)
7. [Connecting the UNO R4 WiFi over WiFi](#7-connecting-the-uno-r4-wifi-over-wifi)
8. [Firmware settings (settings.h)](#8-firmware-settings-settingsh)
9. [Troubleshooting](#9-troubleshooting)
10. [What's in this repository](#10-whats-in-this-repository)

---

## 1. What you need

- The **Open Echo shield v3.2**, or a **v2** shield.
- **v2 board only:** a supply for the transmitter, because v2 has no boost converter: 12–28 V on
  the XT30 connector, up to 12 V through the Arduino's VIN, or an MT3608 boost module (see the
  [v2 guide](deprecated/TUSS4470_shield_002/README.md#power-supply-options)). The v3.2 shield makes
  its transmit voltage from USB by itself.
- An **Arduino Uno R3** (or a compatible clone), an **Arduino UNO R4 WiFi**, or an **Arduino UNO R4 Minima**.
- A **transducer**. For a first test, a 40 kHz car parking sensor is the easiest: the firmware's
  defaults are set up for it. Real sonar transducers (e.g. 150 kHz, 200 kHz) work too; you set
  their frequency in the interface.
- A **USB cable** for the Arduino, and a computer with **Chrome, Edge or Opera** (they support
  Web Serial, which the page uses to talk to the Arduino over USB).
- The **Arduino IDE** (version 2) to upload the firmware.

---

## 2. What's new in v3.2 (compared to v2)

If you're new to Open Echo, you can skim this section. Most boards in use are **v2**, so this
section compares v3.2 with v2. In between there was **v3**, a small prototype run (August 2026)
that added the on-board boost converter; the full part-by-part list of changes from v3 to v3.2 is
in [CHANGELOG.md](CHANGELOG.md).

### Higher transmit voltage: up to about 34 V instead of 20 V

The TUSS4470 drives the transducer with a voltage called **VDRV**. A higher VDRV means a louder
ping, so you see weaker echoes and deeper bottoms.

- **v2 (and v3):** VDRV comes only from the TUSS4470's internal regulator, which tops out at
  about 20 V, and never above the supply you feed in.
- **v3.2:** with the jumper **J2 "high_vDRV"** fitted, VDRV is fed straight from the boost
  converter (through R5 and the diode D1). That gives about **34 V**. The 10 µF capacitor C21
  stores the energy for each ping (v2 and v3 had 2 µF).

Without J2, the board works like v2: the internal regulator sets VDRV (5–20 V, chosen in the
interface).

> **What this means for you:** fit J2 for maximum range. Pings get louder, but the transducer
> also rings longer after each ping, so the "blind zone" right below the transducer grows a bit.
> If you need to see very shallow depths, leave J2 off and use a lower drive voltage.

### On-board boost converter, switched by the Arduino (pin D7)

The boost converter turns the Arduino's 5 V into about 34.8 V (VPWR) for the transmitter, so the
shield runs from USB alone.

- **v2:** no boost converter. The transmitter supply comes from the Arduino's VIN pin (max. 12 V),
  the XT30 connector (max. 28 V), or an MT3608 boost module soldered on by hand.
- **v3:** added the boost converter, always on.
- **v3.2:** pin **D7** switches it. It is **off until the firmware turns it on**: a 100k
  resistor (R10) holds it off while the Arduino starts or is being programmed. The firmware 3.2
  turns it on at start-up. The **"BOOST" LED (D4)** shows when it is running.

> **What this means for you:** use firmware 3.2 (or newer). Older sketches don't switch D7, so
> the boost stays off and the shield doesn't transmit at full power.

### VDRV is measured and shown in the interface

New in v3.2 (v2 has nothing on A1). The Arduino measures VDRV on pin **A1** before every ping (divider R8/R9, 750k/62k), and the
interface shows it next to the depth, on the Sonar view, top right. That lets you see whether
the drive capacitor is full and whether your supply is OK.

The firmware also measures the Arduino's own 5 V and corrects the reading with it. That matters
because the 5 V differs from board to board: an UNO R4 on USB typically has about 4.7–4.8 V (its
USB input goes through a diode), an Uno R3 often 5.0–5.2 V. Without the correction, the shown
VDRV would be a few % off. The measured 5 V is shown in the interface's log at start-up.

### Water temperature input (NTC) on A2

New in v3.2 (v2 has nothing on A2). The connector **J4 "NTC"** takes a temperature sensor (an NTC thermistor). Many modern
transducers have one built in. The temperature is shown next to the depth in the interface.

- The firmware is set up for a **10k NTC** (B = 3950). For a **5k NTC**, change
  `NTC_R25_OHM` in `settings.h` (see [section 8](#8-firmware-settings-settingsh)).
- Without an NTC, the interface shows "not measured". That's normal.
- *Status: not yet tested with a real NTC.*

### Works with 3.3 V Arduinos and clones

On v2 the TUSS4470's logic runs on a fixed 5 V. On v3.2 it follows the Arduino's **IOREF** pin (solder jumper **JP1 "uREF"**,
bridged to IOREF by default). On 5 V boards like the Uno R3 and UNO R4 nothing changes. On 3.3 V
boards, the shield's logic then runs at 3.3 V, so its signals match the Arduino's.

### Smaller changes you'll notice

- **Filter capacitors:** solder bridges for 40, 200, 600 and 1000 kHz (v2: pin-header jumpers
  for 40 kHz, 200 kHz and a CUSTOM position). See [section 3](#3-setting-up-the-board).
- **Transducer connector J9:** a pluggable 3-pin terminal (DORABO DB2ERC, 3.81 mm) with SIG −,
  SIG + and SHIELD, instead of v2's 2-pin 2.54 mm header. You screw the transducer wires into the
  plug and plug it in.
- **Power input J1:** a 2-pin screw terminal (3.5 mm) instead of the XT30 connector, for up to 40 V.
- **Supply select J8:** chooses boost or external supply (v2's 3-pin selector chose XT30 or VIN).
  **It has no jumper from the factory: you must fit one.**
- **Mounting holes:** three 3 mm holes.
- The power LED is dimmer (less current).

---

## 3. Setting up the board

Before the first power-up, check these jumpers and connectors:

<img alt="Shield v3.2: jumpers, connectors and solder bridges" src="documentation/images/TUSS4470_shield003_overview.png">

| Part | What it does | What to do |
|---|---|---|
| **J8 "vINN_SELECT"** (3 pins) | Selects the transmitter supply (VPWR). Middle pin = VPWR (via diode D5). | **Jumper on pins 2–3: boost converter** (normal use, ≈ 34 V from the Arduino's 5 V). Jumper on pins 1–2: external supply from J1 instead. **No jumper = no VPWR, the shield can't transmit.** |
| **J2 "high_vDRV"** (2 pins) | Feeds VDRV straight from VPWR (≈ 34 V). | Fit it for maximum range. Leave it open to use the TUSS4470's internal regulator (5–20 V). |
| **J9 "TRANSDUCER"** | Transducer connection, labelled **SIG −**, **SIG +** and **SHIELD** (TUSS4470 OUTB, OUTA and signal ground SGND). | **SIG + always gets the wire that carries the signal.** Two-wire transducer (coax): core → SIG +, shield → SIG −. Three wires (signal, return, separate shield): signal → SIG +, return → SIG −, shield → SHIELD. See below. |
| **cFLT and cINN** (solder bridges, 4 each) | Filter capacitors of the TUSS4470's receiver, sized for 40, 200, 600 and 1000 kHz (printed next to them). Bridges can be combined. | **Close the bridge(s) for your transducer's frequency in both groups** with a blob of solder: the matching one for a listed frequency, or **several combined** for frequencies in between (their capacitors add up). See below. |
| **J1** | External supply input (only used with J8 on 1–2). | Leave it empty for normal use. |
| **J4 "NTC"** | Temperature sensor. | Connect the transducer's NTC wires, if it has one. |
| **JP1 "uREF"** (solder jumper) | Logic supply: IOREF (default) or fixed 5 V. | Leave as it is. |

> **Tip:** start with a 40 kHz parking sensor, J8 on 2–3 and J2 open. Once that works, fit J2
> and try your real transducer.

### Connecting the transducer (J9)

**SIG + always gets the wire that carries the signal.**

- **Two wires, coax cable** (most sonar transducers): the **core** goes to **SIG +**, the **shield**
  (the braid around it) to **SIG −**. Leave SHIELD empty.
- **Two plain wires** (e.g. a parking sensor or a bare piezo): one to SIG +, the other to SIG −. If one of
  them is connected to the transducer's metal case or outer face, put that one on SIG −.
- **Three wires** (signal, return and a separate cable shield): signal → **SIG +**, return → **SIG −**,
  shield → **SHIELD**.

> **Why it matters:** the coax shield is there to keep interference (mains hum, motors) off the signal
> wire. Connected the wrong way round, the shield carries the signal instead, and the echogram gets much
> noisier and weaker. [This v2 recording](documentation/images/powerline_noise.jpg) shows a transducer
> wired wrong (left half) and right (right half).

### Choosing the filter capacitors (cFLT and cINN)

The TUSS4470 needs two capacitors that match the transducer frequency: **cFLT** (on its FLT pin)
and **cINN** (on its INN pin). The shield has four of each, and each one is connected by its own
solder bridge. The frequencies are printed next to the bridges:

| Frequency | cFLT (top group) | cINN (bottom group) |
|---|---|---|
| 40 kHz | C12, 15 nF (JP6, 1st from top) | C15, 100 nF (JP3, 4th from top) |
| 200 kHz | C13, 3.2 nF (JP7, 2nd) | C16, 22 nF (JP4, 3rd) |
| 600 kHz | C11, 1 nF (JP5, 3rd) | C14, 6.8 nF (JP2, 2nd) |
| 1000 kHz | C17, 680 pF (JP8, 4th) | C18, 4.7 nF (JP9, 1st) |

Note that the cINN group is printed in the opposite order (1000 kHz at the top).

**Frequencies in between:** closed bridges add up (the capacitors are in parallel), and the values
needed scale roughly with 1/frequency. For a 150 kHz transducer, close 200 kHz + 600 kHz in the cFLT
group (4.2 nF) and 200 kHz + 600 kHz in the cINN group (28.8 nF). For a 50 kHz transducer, 40 kHz is
close enough.

> **Check your board:** a wrong or missing filter capacitor doesn't damage anything, but makes the
> echoes weak or noisy. If the echoes are much weaker than expected, check these bridges first.

### v2 board

The v2 shield is set up differently; the [v2 guide](deprecated/TUSS4470_shield_002/README.md) has
pictures of everything below.

| Part | What to do on v2 |
|---|---|
| **Supply selector** (3-pin header next to the XT30, printed "XT30 / VDRV / VIN") | Jumper on **XT30 + middle** for a supply on the XT30 connector (max. 28 V), or **VIN + middle** to use the Arduino's VIN (max. 12 V). With an MT3608 boost module, leave the jumper off: its output goes to the **middle pin**, its input to the Arduino's 5 V and GND. Without a supply, the shield can't transmit. |
| **cFLT and cINN jumpers** (pin headers) | Put the jumpers on **40 kHz** or **200 kHz** in both groups. **CUSTOM** holds extra capacitors: from the factory they're chosen so that CUSTOM + 200 kHz together give **150 kHz**. |
| **Transducer header** (2 pins) | Same rule as on v3.2: the signal wire (coax core) goes to the **bottom** pin (OUTA, like SIG + on v3.2), the coax shield to the **top** pin (OUTB, like SIG −). |
| **Firmware settings** | Set `VDRV_SENSE` and `NTC_SENSE` to `0`, see [section 8](#8-firmware-settings-settingsh). |

In the interface, leave **Transmit → Driver supply** on *TUSS4470 (regulated)* (the default) and choose
a drive voltage of up to 20 V, but not higher than your supply voltage.

---

## 4. Flashing the firmware

The firmware is in [`firmware/TUSS4470_arduino/`](firmware/TUSS4470_arduino/). The same sketch works
on all supported boards: the Arduino IDE picks the right code for the board you select.

1. Install the **Arduino IDE 2** from [arduino.cc](https://www.arduino.cc/en/software).
2. **Only for the UNO R4:** open **Tools → Board → Boards Manager**, search for
   **"Arduino UNO R4 Boards"** and install it. (The Uno R3 is supported out of the box.)
3. Open `firmware/TUSS4470_arduino/TUSS4470_arduino.ino`. Keep all files of the folder together:
   the sketch needs them.
4. Select your board under **Tools → Board**: *Arduino Uno*, *Arduino UNO R4 WiFi* or *Arduino
   UNO R4 Minima*.
5. Select the port under **Tools → Port** and press **Upload** (→).

You don't need to change anything in the code for a first test. All sonar settings (frequency,
range, gain, …) can be changed later in the interface.

> **v2 (or v3) board?** Change two or three lines in `settings.h` before uploading, see
> [section 8](#8-firmware-settings-settingsh). Everything else is the same.

> **Board not supported?** The firmware stops with an error message when compiled for a board it
> doesn't know. Supported: ATmega328P boards (Uno R3 and clones), UNO R4 WiFi, UNO R4 Minima.

---

## 5. Uno R3 or UNO R4 WiFi: what's different for you

The firmware detects the board **when you compile it**. You don't switch anything: select the
board in the Arduino IDE and upload.

| | **Uno R3** | **UNO R4 WiFi** | **UNO R4 Minima** |
|---|---|---|---|
| Connection | USB (serial) | USB (serial) **and WiFi at the same time** | USB (serial) |
| WiFi | – | Opens its **own WiFi network** (access point) at start-up, automatically | – |
| How the echo is sent | **Streamed while sampling:** each sample goes out the moment it's measured | **Recorded first, then sent:** the whole ping is stored in RAM, then sent | like the R4 WiFi |
| Max. samples per ping | 20000 (≈ 190 m at 13 µs per sample) | 12000 (≈ 115 m at 13 µs per sample) | 12000 (≈ 115 m at 13 µs per sample) |
| Pings per second (defaults, 1800 samples) | about 30 (calculated) | about 19–20 over USB (calculated), **about 5 over WiFi** (measured) | about 19–20 (calculated) |
| Interface | Web page over USB | Web page over WiFi (USB: see the known problem below) | Web page over USB |

The sonar settings, the protocol and the interface are the same on all boards. Settings you
save ("Save to sonar") are stored in the board's EEPROM on all of them.

### Uno R3: serial mode, streamed

The Uno R3 has only 2 KB of RAM, far too little to store a ping. So it sends every sample over
USB the moment it measures it (at 1 Mbaud). The advantage: a ping can be as long as you like,
and the R3 is the fastest board for long pings. The R3 has no WiFi.

### UNO R4 WiFi: serial and WiFi, buffered

When you compile for the UNO R4 WiFi, the firmware includes the WiFi part and **starts it
automatically**: at power-up the board opens its own WiFi network (`OpenEcho-xxxx`). USB keeps
working at the same time, so you can use either.

The R4 stores each ping in its RAM and sends it after the ping. That's why the maximum is 12000
samples (about 115 m at 13 µs per sample) instead of 20000. The interface lets you enter up to 20000 on
every board; above 12000 the R4 refuses the value and the log shows "ERR num_samples out of range for
this board". For more range on the R4, use a longer sample period instead (26 µs: 12000 samples ≈ 230 m).

**Why WiFi is slower:** inside the UNO R4 WiFi, the main chip talks to its WiFi chip (an ESP32)
over a serial link at only 115200 baud. That's about 10 KB per second, which at 1800 samples per
ping gives about 5 pings per second. While a computer is connected over WiFi, the board sends
every ping to both USB and WiFi, so USB slows down too.

> **What this means for you:** on the water, 5 pings per second is plenty for depth and
> mapping. If you want a faster echogram over WiFi, use fewer samples per ping (900 samples:
> about 10 pings per second) or a longer sample period. For the fastest display, use USB.
> Faster WiFi would need custom firmware on the R4's ESP32; that is possible but not officially
> supported by Arduino, so Open Echo doesn't use it.

> **Known problem: UNO R4 WiFi over USB.** At the moment the interface can't connect to the UNO
> R4 WiFi over USB: while its USB port is open, the board only gets through its main loop about
> once every 10 seconds. This is being investigated. Until it's fixed, use the R4 WiFi over WiFi.

### UNO R4 Minima

Like the UNO R4 WiFi, without WiFi: USB only, buffered pings.

---

## 6. Using the web interface

The interface is one HTML file: [`web_interface/echo_interface.html`](web_interface/echo_interface.html).
Nothing to install.

1. **Download and open it:** open the link above on GitHub and click **Download raw file** (the
   download icon at the top right of the file). If you downloaded the whole repository, you already
   have it. Then double-click the file on your computer to open it in your browser. Use **Chrome, Edge
   or Opera**: Firefox and Safari have no Web Serial. The same page is also hosted at
   <https://neumi.github.io/open_echo/app/>. The hosted page works over USB and with a bridge on
   the same computer, but not with the UNO R4 WiFi over WiFi (see [section 7](#7-connecting-the-uno-r4-wifi-over-wifi)).
2. **Connect:** plug in the Arduino, press **Connect** (top of the page) and choose the
   Arduino's port. Next time, the page reconnects to it by itself (Settings → Devices →
   *Connect automatically*). Over WiFi or through a bridge, see
   [Connecting over the network](#connecting-over-the-network-bridge-address) below.
3. **Check the log** (Settings tab → Advanced → Log). After connecting you should see (the Uno R3
   restarts when the page connects; an R4 shows these at power-up, or when connecting over WiFi):
   - `Open Echo firmware 3.2 (Uno R3)` (or `UNO R4 WiFi` / `UNO R4 Minima`),
   - `Arduino 5 V supply measured: …`,
   - the TUSS4470 chip check. A warning here usually means a wiring or jumper problem.
4. **Watch the echogram:** the Sonar tab shows every ping as a column. The bottom appears as a
   strong line; the detected depth is shown top right, with the **temperature** and **VDRV**.

### Connecting over the network (bridge address)

Besides USB, the page can reach a sonar over the network: an **UNO R4 WiFi** on its own WiFi, or an
Arduino on another computer that runs the [Python bridge](web_interface/README.md). Both are set in
one place: **Settings tab → Bridge → Bridge address**.

- **UNO R4 WiFi:** the address is preset to **`192.168.4.1`**, the board's address on its own WiFi.
  Connect your computer to the board's `OpenEcho-xxxx` WiFi, and within a few seconds the sonar
  appears in the Sonar port list as *Open Echo UNO R4 WiFi · bridge*. Details in
  [section 7](#7-connecting-the-uno-r4-wifi-over-wifi).
- **Python bridge on another computer:** replace the address with that computer's IP address and
  the bridge's port, e.g. **`192.168.1.50:8080`** (8080 is the bridge's default port; the bridge
  prints its address when it starts). On the same computer: `localhost:8080`.
- **Then:** pick the device in the Sonar port list (the ones from the network end in "· bridge")
  and press **Connect**. With *Connect automatically* on, the page does this by itself.

The line below the address shows the state: connected (with the number of devices), or not
reachable. The address is remembered. If you only use USB, the preset doesn't get in the way: the
page simply finds no sonar there. Clear the field to switch it off completely.

> **Hosted page:** <https://neumi.github.io/open_echo/app/> can only use a bridge on the same
> computer (`localhost`). For an UNO R4 WiFi or a bridge on another computer, download
> `echo_interface.html` and open it from your computer ([how to](#6-using-the-web-interface)).

### The settings you'll use first

On the Settings tab:

- **Transmit → Frequency:** your transducer's frequency (40 kHz for a parking sensor).
  The receive filter should match it (Receive → Filter).
- **Transmit → Pulses per burst:** more pulses = stronger echo, but a bigger blind zone.
- **Transmit → Driver supply:** with **J2 fitted**, VDRV comes from the boost, not from the
  TUSS4470's regulator. Choose *External on VDRV* so the drive-voltage settings (which only apply
  to the regulator) are hidden.
- **Transmit → Drive voltage:** without J2: 5–20 V from the internal regulator.
- **Range → Samples per ping / Sample period:** how deep you can see. Each sample is 13 µs at the
  finest setting, about 1 cm of water depth. 1800 samples ≈ 17 m.
- **Range → Blind zone:** the first samples after the ping, where the transducer still rings.
  Bottom detection ignores them.
- **Depth → Speed of sound:** 1481 m/s for fresh water, 1500 m/s for sea water.
- **Save to sonar** (Devices box): stores the settings in the Arduino, so they're still there
  after a power cycle.

### More features

- **Record** (button on the Sonar view) and **⋯ → Replay a recording** to look at a session again.
- **Depth mapping** (⋯ → Enable depth mapping): adds a Map tab. With a GPS (USB or network), the page
  draws a depth map of what you've surveyed.
- **Dual frequency:** alternates two frequencies (e.g. for two transducers).
- **⋯ → Resonance finder:** sweeps the drive frequency to find your transducer's best frequency.
- **Chart plotter output:** sends the depth as NMEA 0183 (`$SDDBT`, `$SDDPT`) to a serial port,
  or over the network through the Python bridge (e.g. to OpenCPN).
- **Simulation:** try the interface without any hardware.

For the optional Python bridge (hosting the page for other computers, recording on a Raspberry Pi,
NMEA over the network), see [web_interface/README.md](web_interface/README.md).

---

## 7. Connecting the UNO R4 WiFi over WiFi

Before you start, download
[`web_interface/echo_interface.html`](web_interface/echo_interface.html) to your computer
([how to](#6-using-the-web-interface)): there's no internet while you're on the board's WiFi.

1. Power the UNO R4 WiFi (USB or VIN). After a few seconds, a WiFi network named
   **`OpenEcho-xxxx`** appears (xxxx is different for every board).
2. Connect your computer to it. Password: **`openecho`**.
3. Double-click the **downloaded `echo_interface.html`** to open it in a modern browser (Chrome,
   Edge or Opera recommended).
   *The hosted version at neumi.github.io can't connect over WiFi: it's served over HTTPS, and
   browsers block connections from HTTPS pages to devices on the local network.*
4. Nothing to enter: **Settings → Bridge → Bridge address** is preset to **`192.168.4.1`**. (If
   you changed it earlier, enter `192.168.4.1` again.)
5. The sonar appears in the port list as *Open Echo UNO R4 WiFi · bridge*, and the page connects.

Everything works as over USB, including changing and saving settings.

Good to know:

- **One computer at a time.** If a second computer connects, it takes over and the first one is
  disconnected (its log says "another computer connected").
- **While on the board's WiFi, your computer has no internet** (unless it also has a cable
  connection). The interface doesn't need internet; only the map background tiles do.
- **No recording on the board itself.** Use the Record button in the page.
- If you open `http://192.168.4.1` in a browser, the board shows a short help page.
- WiFi name, password, channel and IP address can be changed in `settings.h`. Set
  `WIFI_ENABLE` to `0` to switch WiFi off.

---

## 8. Firmware settings (settings.h)

Most settings are changed in the interface. A few hardware-related ones are only in
[`firmware/TUSS4470_arduino/settings.h`](firmware/TUSS4470_arduino/settings.h); change them and
upload again.

| Setting | Default | When to change it |
|---|---|---|
| `BOOST_ENABLE` | `1` | Set to `0` if VPWR comes from an external supply (J8 on 1–2) and the boost should stay off. On v2 it doesn't matter (D7 isn't connected). |
| `VDRV_DIV_TOP_K`, `VDRV_DIV_BOTTOM_K` | `750`, `62` | Only for v3 boards: `75`, `10` (the v3 divider measures the supply input, not VDRV). |
| `VCC_AUTO` | `1` | Measures the Arduino's real 5 V to correct the VDRV reading. `0` = use the fixed `ADC_VREF_X100`. |
| `VCC_TRIM_X1000` | `1000` | Fine-tune the 5 V measurement to a multimeter: `1000 × meter / reported`. Example: meter 4.70 V, log says 4.62 V → `1017`. |
| `NTC_R25_OHM`, `NTC_BETA` | `10000`, `3950` | Your NTC's resistance at 25 °C and its B value (from its datasheet). For a 5k NTC: `5000`. |
| `NTC_SENSE`, `VDRV_SENSE` | `1` | `0` = don't measure, send "not measured". **v2 boards: set both to `0`** (A1 and A2 aren't connected, so the readings would be random). |
| `WIFI_ENABLE` | `1` | UNO R4 WiFi only. `0` = no WiFi. |
| `WIFI_AP_SSID`, `WIFI_AP_PASSWORD` | `"OpenEcho"`, `"openecho"` | Network name (4 characters from the board's ID are added) and password (8–63 characters). |
| `DEFAULT_…` | | Power-on defaults, used until you "Save to sonar" from the interface. |

> **Using a v2 board with firmware 3.2?** It works: the TUSS4470 uses the same Arduino pins. Set
> `VDRV_SENSE 0` and `NTC_SENSE 0` (v2 has nothing on A1 and A2). D7 isn't connected on v2, so
> `BOOST_ENABLE` does nothing. The interface then shows VDRV and temperature as "not measured".
>
> **Using a v3 board?** Also works: D7 isn't connected on v3 either. Change the two divider values
> above to `75` and `10`, otherwise VDRV is shown wrong, and set `NTC_SENSE 0` (v3 has no NTC input).

---

## 9. Troubleshooting

| Problem | Likely cause and fix |
|---|---|
| v2 board: no echoes at all | No transmit supply: check the jumper on the supply selector and the supply on XT30 / VIN (or the MT3608). Also check the transducer wiring and the cFLT/cINN jumpers. |
| v2 board: VDRV or temperature show random values | Set `VDRV_SENSE 0` and `NTC_SENSE 0` in `settings.h` and upload again. |
| No echoes at all, BOOST LED off | Old firmware (doesn't switch D7), or `BOOST_ENABLE` is 0. Flash firmware 3.2. |
| No echoes, BOOST LED on | No jumper on **J8**: VPWR has no supply. Fit it on pins 2–3. Also check the transducer wiring on J9 and the frequency setting. |
| VDRV much lower than expected (≈ 34 V with J2) | Pings too close together: the capacitor doesn't recharge. Use a longer pause between pings, or "Wait for full charge". On an UNO R4 on USB, the lower 5 V (≈ 4.75 V) may also limit the boost; powering the R4 through VIN (6–24 V) uses its own 5 V regulator instead of the USB diode, which usually gives a higher 5 V. |
| "WARN VDRV was not fully charged before the burst" | Same as above: longer pause, 20 mA recharge current, or "Wait for full charge". |
| Temperature "not measured" | No NTC connected, or it's open / shorted. Normal without an NTC. |
| **No echo, only the ping at the top** | Work through these in order: **(1)** *Transmit → Frequency* must match the transducer (check its datasheet, or use **⋯ → Resonance finder**). **(2)** The cFLT/cINN bridges (v2: jumpers) must match that frequency, see [section 3](#choosing-the-filter-capacitors-cflt-and-cinn). **(3)** Transducer wiring: signal to SIG +, shield to SIG −. **(4)** The transducer must touch the water: in air, a marine transducer barely works. An in-hull transducer needs to be bonded to the hull without air (oil, epoxy or a water-filled tube). **(5)** Enough range: *Samples per ping* × 13 µs must reach the bottom (1800 samples ≈ 17 m). |
| **Weak echo** (bottom only faintly visible) | Raise the drive voltage: fit J2 on v3.2, or a higher *Drive voltage* (up to 20 V; on v2 also a higher supply). Use more *Pulses per burst* (default 16, try 24–32, max. 63) and a higher *Amplifier gain*. Check that VDRV (top right) stays up; if it drops, use a longer pause between pings. In very shallow water, check that the bottom isn't hidden in the *Blind zone*. |
| **Bottom lost right below the transducer** | The transducer still rings after the ping. Make the *Blind zone* just long enough to cover the ringing, and use fewer pulses or a lower drive voltage (leave J2 off) for shallow water. |
| **Noisy echogram** (speckles, stripes, a grainy background) | Usually interference on the transducer cable. **(1)** Check the wiring first: a swapped coax (shield on SIG +) makes it much noisier. **(2)** Use coax cable for anything longer than about 10 cm, with the shield on SIG − (or SHIELD for 3-wire transducers). **(3)** Power: a laptop on its charger, cheap USB chargers or USB hubs can couple in noise. Try the laptop on battery, or another charger. **(4)** Keep the transducer cable away from motors, inverters, LED drivers and the boat's power cables. **(5)** Set *Band-pass filter* to your frequency and *Filter width* to narrower. **(6)** Lower the *Amplifier gain* if the whole picture is bright. |
| **Regular stripes or a hum pattern** | Mains hum (50/60 Hz) or a switching power supply. Same as above: coax shield on SIG −, laptop on battery, cable away from chargers and inverters. |
| **Short spikes that look like echoes** | Recharging the drive capacitor while echoes come in can add small spikes. Turn on *Quiet listening* (Transmit) and give it a long enough pause between pings. |
| **Several bottoms at 2×, 3× the depth** | Multiple reflections (bottom → surface → bottom), normal in shallow water with a hard bottom. The first one is the real depth; lower the drive voltage or gain to make the copies fainter. |
| **Echo jumps around or disappears while moving** | Air bubbles under the transducer (from the bow wave or propeller), or the transducer tilts too much. Mount it where the water flows smoothly, deep enough, and pointing straight down. |
| The page can't find the Arduino | Use Chrome, Edge or Opera. Close the Arduino IDE's Serial Monitor (only one program can use the port). |
| UNO R4 WiFi: no `OpenEcho-xxxx` network | Check that you compiled for *UNO R4 WiFi* (not Minima), and that `WIFI_ENABLE` is 1. The log shows "WiFi access point … is on" at start-up. |
| UNO R4 WiFi: page doesn't connect over USB | Known problem, see [section 5](#5-uno-r3-or-uno-r4-wifi-whats-different-for-you). Use WiFi for now. |
| UNO R4 WiFi: page doesn't connect over WiFi | Download `echo_interface.html` and open it from your computer ([how to](#6-using-the-web-interface)); the hosted page can't reach the board, because it's served over HTTPS. Check that the computer is on the `OpenEcho-xxxx` network and the bridge address is `192.168.4.1`. |
| "WARN could not measure the Arduino's 5 V supply" | The board's 5 V couldn't be measured; VDRV is then calculated with 5.00 V. The sonar works normally. |

---

## 10. What's in this repository

| Folder / file | What it is |
|---|---|
| [`hardware/`](hardware/) | KiCad 10 project (`TUSS4470_shield.kicad_pro`, schematic, PCB) |
| [`hardware/components/`](hardware/components/) | Project symbols, footprints and 3D models (TUSS4470, DORABO terminals) |
| [`hardware/production/`](hardware/production/) | Manufacturing files for PCB assembly services: Gerber zip, BOM, pick-and-place, netlist |
| [`firmware/TUSS4470_arduino/`](firmware/TUSS4470_arduino/) | Firmware 3.2 for Uno R3, UNO R4 WiFi and UNO R4 Minima ([how it works](firmware/TUSS4470_arduino/README.md)) |
| [`web_interface/`](web_interface/) | **The interface** (`echo_interface.html`) and the optional Python bridge ([details](web_interface/README.md)) |
| [`CHANGELOG.md`](CHANGELOG.md) | Every change from v3 to v3.2 (hardware, firmware, software) |
| [`documentation/images/`](documentation/images/) | Images used in the documentation |
| [`deprecated/`](deprecated/) | Previous boards and software, including the v2 shield and its PyQt interface ([overview](deprecated/README.md)) |
| [`development/`](development/) | Experiments in progress |
