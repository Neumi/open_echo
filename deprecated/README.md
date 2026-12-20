# Deprecated hardware and software

Older Open Echo boards and programs. They are no longer developed, but kept here so the
information isn't lost and existing boards stay usable.

**For new projects, use the current v3.2 shield:** see the [main README](../README.md) and the
[getting started guide](../GETTING_STARTED.md).

| Folder | What it is |
|---|---|
| [`TUSS4470_shield_002/`](TUSS4470_shield_002/) | **Shield v2**: hardware, Arduino firmware (raw data, NMEA, UNO R4), PyQt and Python web interfaces. Documented in its [README](TUSS4470_shield_002/README.md). |
| [`TUSS4470_shield_02_prototype/`](TUSS4470_shield_02_prototype/) | KiCad design of an earlier shield prototype, before v2. |
| [`TUSS4470_PCB_ECHO/`](TUSS4470_PCB_ECHO/) | Early experiments: a shield KiCad design, an STM32F103 "all-in-one" sketch and a FreeCAD assembly. |
| [`PICOW2040_TUSS4470/`](PICOW2040_TUSS4470/) | Raspberry Pi Pico W firmware for the v2 shield, sending raw data over WiFi / UDP to the PyQt interface. Replaced by the UNO R4 WiFi support of firmware 3.2. |
