# TUSS4470 Arduino Shield – Changelog

## Coming from v2?

Most boards in use are **v2**. v3 (August 2026) was a small prototype run that added the on-board
boost converter; v3.2 is the first production version. Compared with v2, v3.2 has:

- an on-board **boost converter** (≈ 34.8 V from the Arduino's 5 V, switched by D7) instead of an
  external supply on VIN / XT30 or an MT3608 module,
- **VDRV up to ≈ 34 V** with jumper J2 (v2: TUSS4470 regulator only, max. 20 V),
- **VDRV measurement on A1** and an **NTC temperature input on A2** (v2: nothing on A1/A2),
- **filter capacitors on solder bridges** for 40 / 200 / 600 / 1000 kHz (v2: pin-header jumpers
  for 40 / 200 kHz + CUSTOM),
- a **pluggable 3-pin transducer terminal** (SIG −, SIG +, SHIELD) instead of a 2-pin header,
- the TUSS4470 logic supply on **IOREF** (v2: fixed 5 V), and mounting holes.

The TUSS4470 is wired to the same Arduino pins (D2, D3, D8–D13, A0), so firmware 3.2 also runs on
v2 boards (with `VDRV_SENSE 0` and `NTC_SENSE 0`).

## v3.2 (December 2026) – changes since v3 (August 2026 prototype run)

Board outline (69.0 × 53.8 mm), 2 layers, Arduino UNO R3 pinout, TUSS4470 front end
and filter jumpers JP2–JP9 are unchanged.

### Power: TUSS4470 logic supply (VDD)
- **VDD now follows the Arduino's IOREF** instead of fixed +5 V. New net `VDD_TUSS`, selected
  by the 3-pad solder jumper **JP1 "uREF"**: 1-2 = IOREF (default, bridged), 2-3 = +5 V.
  This makes the shield logic-level compatible with 3.3 V boards (Arduino R4, Due, Zero, …).
- VDD decoupling: C8 10 nF + **C10 100 nF** + **C19 1 µF** (new).
- **C20 100 nF** added on +5 V.

### Power: boost converter (LM2733X)
- **Boost can be switched by software:** U2 SHDN was tied to +5 V; it is now driven from
  **D7 (`boost_enable`)** with a 100k pull-down (**R10**). The boost is **off by default** until
  the firmware drives D7 high.
- Output caps C3/C4: 4.7 µF 1206 → **10 µF 50 V X7R 1210** (C49326815).
- **D1 SMAJ36A TVS on the boost output removed.**
- **D4 is now a "BOOST" LED** on the boost output (R13 15k 0805). It used to be a VPWR LED on R5 2.2k.
- Power LED D2: R3 330 Ω → **2.2k** (dimmer, less current).
- U2 now has an LCSC part number (**C80169**, LM2733XMFX/NOPB), so JLC can assemble it.
- Feedback divider R4 374k / R7 13.7k is unchanged (≈ 34.8 V).

### Power: VPWR / vINN selection
- vINN select header renamed **J4 → J8**: 1 = external input J1, 2 = to VPWR (via D5 and R1),
  3 = boost output. Jumper 2–3 = boost, 1–2 = external supply.
  It is a DNP 2.54 mm header with no default: a jumper must be fitted.
- VPWR decoupling: C7 100 nF + **C24 1 µF** (new).
- Input connector **J1: XT30 → 2-pin 3.5 mm terminal block** (4Ucon).

### TUSS4470 VDRV (transmit voltage)
- v3 used only the internal VDRV regulator (C6 2 µF, max ≈ 20 V).
- v3.2 adds a **high-voltage VDRV option**: jumper **J2 "high_vDRV"** feeds VPWR → **R5 200 Ω** →
  **D1 1N4148W** → VDRV, which allows ≈ 34 V drive from the boost. The internal regulator still
  works without J2.
- VDRV reservoir: C6 2 µF → **C21 10 µF 50 V X7R 1210**.

### Measurement inputs
- **VDRV monitor:** the A1 divider now measures **VDRV** (was vINN after D5).
  R8/R9 changed from 75k/10k to **750k/62k** (ratio 0.0764). This gives ≈ 2.6 V at 34 V and
  ≈ 3.1 V at 40 V, safe for 3.3 V boards. C9 100 nF is still the filter.
- **New NTC temperature input on A2:** connector **J4 "NTC"**, R11 10k 1 % pull-up to
  VDD_TUSS, R12 2.2k series resistor, and C22 100 nF + C23 10 nF filtering.

### Transducer connection
- The 3-pin 2.54 mm transducer header (old J2) has been removed.
- **J9 is now a DORABO DB2ERC 3.81 mm pluggable terminal** (header C395690, mating plug
  DB2EKN/DB2EK).
- **J10** is an alternative footprint for a 3.5 mm 4Ucon screw terminal (DNP).

### Analog front end
- **C5 (INP coupling):** 330 pF 40 V 0603 → **330 pF 100 V C0G 0805** (C54916693).
- **C14 (INN cap):** 8.2 nF → **6.8 nF** (C1631).

### Mechanical / board
- **Mounting holes H1–H3 (3 mm)** added.
- More 1.0 mm power traces (VDRV 1.0 mm, VPWR 0.5 mm), and the FB node is routed as a short
  0.2 mm trace.
- C1 footprint fixed: it was a resistor footprint, now C_0603.
- All through-hole parts (connectors, Arduino headers, jumper headers) are DNP and excluded
  from the JLC BOM and CPL files.
- Project footprint library `hardware/components/open_echo.pretty` added (DORABO 2P/3P).
- Production files regenerated with KiCad 10.0.1.

### Firmware (FW 3.2, protocol unchanged)
- **D7 turns on the boost at power-up** (`BOOST_ENABLE` in settings.h), with 20 ms to settle
  before the first burst.
- **VDRV is measured on A1 before every burst** and sent in the echo trailer
  (`VDRV = ADC / 1023 × Vref / 0.0764`). The divider values and Vref are set in settings.h;
  v3 boards use 75k/10k there.
- **The VDRV reading corrects for the Arduino's real 5 V** (`VCC_AUTO`): the ADC measures
  against it, and it differs from board to board (UNO R4 on USB ≈ 4.7–4.8 V behind its input
  diode, Uno R3 often 5.0–5.2 V), which made VDRV read up to ~5 % off. The firmware measures it every 16
  pings (Uno R3: internal 1.1 V bandgap; UNO R4: internal 1.43 V reference) and reports it
  at startup ("Arduino 5 V supply measured: …"). `VCC_TRIM_X1000` calibrates it to a meter.
- **NTC temperature on A2**, measured every 16 pings with the Beta equation (10k, B = 3950
  by default). An open or shorted NTC is reported as "not measured".
- On 3.3 V boards (IOREF = 3.3 V), TUSS4470 VOUT is limited to VDD.
- **One sketch for Uno R3, UNO R4 Minima and UNO R4 WiFi** (`firmware/TUSS4470_arduino`).
  The UNO R4 WiFi opens its own access point and serves the bridge API, so
  `web_interface/echo_interface.html` connects to it directly (Settings → Bridge, 192.168.4.1).
  Over WiFi the R4 sends about 5 pings per second at 1800 samples (115200 baud link to its
  ESP32); over USB about 19–20 (calculated).

### Software and folder layout
- **`web_interface/` is the main interface:** `echo_interface.html` (Web Serial, or through
  a bridge / the UNO R4 WiFi) and the optional `open_echo_bridge.py` (hosting, remote serial
  ports, recording, NMEA over TCP/UDP).
- **v3.2 is now the main version** and lives in the repository root, split into `hardware/`
  (KiCad project, components, production files), `firmware/` and `web_interface/`; the guide is
  `GETTING_STARTED.md`. All paths in the KiCad project are project-relative.
- The v2 shield and its software moved to `deprecated/TUSS4470_shield_002/`, together with
  older prototypes and the Pico W firmware.
- Removed:
  - the Uno-only `TUSS4470_arduino` sketch (now part of the shared sketch),
  - `NMEA_DBT_OUT` (standalone NMEA sketch, never updated for v3.2: it left the boost off;
    NMEA depth now comes from the interface or the bridge),
  - the older `echo_interface.html` without bridge support,
  - the PyQt desktop interface `echo_interface.py` (replaced by the web interface),
  - KiCad's `fp-info-cache` and a test recording (now in `.gitignore`).

### Open points for this revision
- **UNO R4 WiFi over USB:** while the USB port is open, the main loop stalls for 10 s per
  pass (WiFi library timeout), so the interface can't connect over USB. WiFi works.
- J8 has no default jumper, so a fresh board has no VPWR until a jumper is fitted.
- U1 thermal vias are 0.2 mm (outside JLC's standard drill range).
- Mounting holes H1/H2 overlap the J9/J4/J6 courtyards.
