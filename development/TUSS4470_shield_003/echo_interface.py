#!/usr/bin/env python3
"""
Open Echo interface -- PC side for the Open Echo TUSS4470 firmware v2.

Talks the binary protocol described in open_echo_firmware/protocol.h over
  * USB serial (Arduino Uno),
  * UDP (e.g. an ESP bridge forwarding the serial stream), or
  * a recording made with this tool (replay).

Run:
    python open_echo_interface.py [--fullscreen]

Keys:  Space = start/stop pinging   R = record   F11 = full screen   Q = quit
"""
import argparse
import os
import queue
import socket
import struct
import sys
import threading
import time
from collections import deque
from dataclasses import dataclass
from typing import Optional

import numpy as np
import pyqtgraph as pg
import serial
import serial.tools.list_ports
from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt, QThread, pyqtSignal

try:
    import qdarktheme
except ImportError:  # theme is optional
    qdarktheme = None


# =============================================================================
# Protocol -- mirror of open_echo_firmware/protocol.h
# =============================================================================
PROTO_VERSION = 2
SYNC = b"\xaa\x55"

PKT_ECHO, PKT_SETTINGS, PKT_TEXT, PKT_REG = 0x01, 0x02, 0x03, 0x04
CMD_GET_SETTINGS = 0x10
CMD_SET_PARAM = 0x11
CMD_SAVE = 0x12
CMD_DEFAULTS = 0x13
CMD_PING_ONCE = 0x14
CMD_TUSS_WRITE = 0x15
CMD_TUSS_READ = 0x16

DEVICE_PACKET_TYPES = {PKT_ECHO, PKT_SETTINGS, PKT_TEXT, PKT_REG}

PARAM_IDS = {
    "num_samples": 0,
    "blindzone": 1,
    "depth_mode": 2,
    "sw_threshold": 3,
    "tuss_threshold": 4,
    "bpf_reg": 5,
    "lna_gain": 6,
    "drive_freq": 7,
    "burst_pulses": 8,
    "adc_prescaler": 9,
    "ping_interval": 10,
    "streaming": 11,
    "vdrv_reg": 12,
}

# PKT_SETTINGS payload: proto_version + Settings struct (field order matters!)
SETTINGS_STRUCT = struct.Struct("<BHHIHBBBBBBBBB")
SETTINGS_FIELDS = (
    "proto", "num_samples", "blindzone", "drive_freq", "ping_interval",
    "burst_pulses", "depth_mode", "sw_threshold", "tuss_threshold", "bpf_reg",
    "lna_gain", "vdrv_reg", "adc_prescaler", "streaming",
)
assert SETTINGS_STRUCT.size == 20

# PKT_ECHO trailer after the samples: depth, temp, vdrv, sequence, adc prescaler
ECHO_TRAILER = struct.Struct("<HhHHB")
DEPTH_NONE, TEMP_NONE, VDRV_NONE = 0xFFFF, -32768, 0xFFFF

MAX_SAMPLES = 20000
MAX_PAYLOAD = MAX_SAMPLES + ECHO_TRAILER.size + 1  # + v3 status byte

F_CPU = 16_000_000
DEPTH_MODES = [(0, "TUSS threshold (OUT4)"), (1, "Strongest echo"), (2, "Software threshold")]


MAX_DRIVE_FREQ = 1_000_000
ISR_BURST_MAX_FREQ = 100_000  # above this the firmware sends the burst with interrupts off


def sample_period(prescaler: int) -> float:
    """Seconds per sample for a given ADC prescaler (13 ADC clocks per conversion)."""
    return 13 * prescaler / F_CPU


def actual_drive_freq(requested_hz: int) -> float:
    """Frequency Timer1 really produces (same rounding as applyDrive() in the firmware)."""
    period = (F_CPU // 2 + requested_hz // 2) // requested_hz
    return F_CPU / 2 / period


def xor8(data: bytes) -> int:
    return int(np.bitwise_xor.reduce(np.frombuffer(data, dtype=np.uint8))) if data else 0


def build_packet(ptype: int, payload: bytes = b"") -> bytes:
    body = bytes([ptype]) + struct.pack("<H", len(payload)) + payload
    return SYNC + body + bytes([xor8(body)])


class PacketParser:
    """Incremental parser. Feed any chunk of bytes, get complete valid packets back.

    On a bad header or checksum it drops one byte and searches for the next sync,
    so it recovers by itself from noise, partial frames or a device reset.
    """

    def __init__(self, accepted_types=DEVICE_PACKET_TYPES, max_payload=MAX_PAYLOAD):
        self.types = accepted_types
        self.max_payload = max_payload
        self.buf = bytearray()
        self.ok = 0
        self.bad = 0

    def feed(self, data: bytes):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(SYNC)
            if i < 0:
                # keep a trailing 0xAA: it may be the first half of the next sync
                if self.buf[-1:] == SYNC[:1]:
                    del self.buf[:-1]
                else:
                    self.buf.clear()
                break
            if i:
                del self.buf[:i]
            if len(self.buf) < 5:
                break
            ptype = self.buf[2]
            plen = self.buf[3] | (self.buf[4] << 8)
            if ptype not in self.types or plen > self.max_payload:
                del self.buf[:1]
                self.bad += 1
                continue
            total = 5 + plen + 1
            if len(self.buf) < total:
                break
            if xor8(bytes(self.buf[2:total - 1])) != self.buf[total - 1]:
                del self.buf[:1]
                self.bad += 1
                continue
            raw = bytes(self.buf[:total])
            del self.buf[:total]
            self.ok += 1
            out.append((ptype, raw[5:-1], raw))
        return out


@dataclass
class EchoFrame:
    samples: np.ndarray
    depth_index: Optional[int]
    temperature: Optional[float]
    drive_voltage: Optional[float]
    seq: int
    sample_time: float


def decode_echo(payload: bytes) -> Optional[EchoFrame]:
    # firmware 3.0 (protocol v3) appends a status byte with bits 6 and 5 always set;
    # the v2 trailer ends with the ADC prescaler (16/32/64/128), which never has both
    status = len(payload) and (payload[-1] & 0x60) == 0x60
    n = len(payload) - ECHO_TRAILER.size - (1 if status else 0)
    if n <= 0:
        return None
    depth, temp, vdrv, seq, presc = ECHO_TRAILER.unpack_from(payload, n)
    return EchoFrame(
        samples=np.frombuffer(payload, dtype=np.uint8, count=n),
        depth_index=None if depth == DEPTH_NONE or depth >= n else depth,
        temperature=None if temp == TEMP_NONE else temp / 100.0,
        drive_voltage=None if vdrv == VDRV_NONE else vdrv / 100.0,
        seq=seq,
        sample_time=sample_period(presc or 16),
    )


def decode_settings(payload: bytes) -> Optional[dict]:
    # protocol v3 (firmware 3.0) appends 4 TUSS4470 settings this app does not show; they are ignored
    if len(payload) not in (SETTINGS_STRUCT.size, SETTINGS_STRUCT.size + 4):
        return None
    return dict(zip(SETTINGS_FIELDS, SETTINGS_STRUCT.unpack_from(payload)))


# =============================================================================
# Recording / replay file format
#   magic, then per packet: timestamp f64 LE, length u32 LE, raw packet bytes
# =============================================================================
REC_MAGIC = b"OEREC2\n\x00"


class Recorder:
    def __init__(self, path: str):
        self.path = path
        self.f = open(path, "wb")
        self.f.write(REC_MAGIC)
        self.packets = 0

    def write(self, raw: bytes):
        self.f.write(struct.pack("<dI", time.time(), len(raw)))
        self.f.write(raw)
        self.packets += 1

    def close(self):
        self.f.close()


# =============================================================================
# Device links (run in their own thread)
# =============================================================================
class DeviceLink(QThread):
    """Base class: packet parsing, command queue with reply handshake, recording."""

    echo_received = pyqtSignal(object)
    settings_received = pyqtSignal(dict)
    register_received = pyqtSignal(int, int)
    message = pyqtSignal(str)
    link_state = pyqtSignal(bool, str)

    MAX_ATTEMPTS = 3  # a command can lose bytes if it arrives during an interrupts-off burst

    def __init__(self):
        super().__init__()
        self._running = True
        self._commands = queue.Queue()
        self._pending = None  # (packet, sent_at, attempts) of the command awaiting its reply
        self._device = None   # last settings seen, to size the reply timeout
        self._rec_lock = threading.Lock()
        self._recorder = None
        self.parser = PacketParser()
        self.got_settings = False

    # ---- public, thread-safe ----
    def send(self, ptype: int, payload: bytes = b"", expect_reply: bool = True):
        self._commands.put((build_packet(ptype, payload), expect_reply))

    def request_settings(self):
        self.send(CMD_GET_SETTINGS)

    def set_param(self, name: str, value: int):
        self.send(CMD_SET_PARAM, struct.pack("<BI", PARAM_IDS[name], int(value)))

    def save_settings(self):
        self.send(CMD_SAVE)

    def load_defaults(self):
        self.send(CMD_DEFAULTS)

    def ping_once(self):
        self.send(CMD_PING_ONCE, expect_reply=False)

    def tuss_write(self, addr: int, value: int):
        self.send(CMD_TUSS_WRITE, bytes([addr & 0x3F, value & 0xFF]))

    def tuss_read(self, addr: int):
        self.send(CMD_TUSS_READ, bytes([addr & 0x3F]))

    def set_recorder(self, recorder: Optional[Recorder]):
        with self._rec_lock:
            self._recorder = recorder

    def stop(self):
        self._running = False
        self.wait(3000)

    # ---- for subclasses ----
    def _write(self, data: bytes) -> bool:
        raise NotImplementedError

    def _reply_timeout(self) -> float:
        """The device answers after the ping in progress, so allow one full ping + margin."""
        s = self._device
        ping = s["num_samples"] * sample_period(s["adc_prescaler"]) if s else 2.1  # 2.1 s = longest ping
        return ping + 0.5

    def _service_commands(self):
        """Send queued commands one at a time and wait for the reply before the next one,
        so the device's small receive buffer can never overflow. Retries lost commands."""
        now = time.monotonic()
        if self._pending is not None:
            pkt, sent_at, attempts = self._pending
            if now - sent_at < self._reply_timeout():
                return
            if attempts < self.MAX_ATTEMPTS:
                self._write(pkt)
                self._pending = (pkt, now, attempts + 1)
                return
            self.message.emit("No reply from device (command dropped after retries)")
            self._pending = None
        try:
            pkt, expect_reply = self._commands.get_nowait()
        except queue.Empty:
            return
        if self._write(pkt) and expect_reply:
            self._pending = (pkt, now, 1)

    def _feed(self, data: bytes):
        for ptype, payload, raw in self.parser.feed(data):
            with self._rec_lock:
                if self._recorder is not None:
                    self._recorder.write(raw)
            if ptype == PKT_ECHO:
                frame = decode_echo(payload)
                if frame is not None:
                    self.echo_received.emit(frame)
                continue

            self._pending = None  # any non-echo packet answers the pending command
            if ptype == PKT_SETTINGS:
                s = decode_settings(payload)
                if s is None:
                    self.message.emit("Unexpected settings packet size -- firmware/interface mismatch?")
                elif s["proto"] not in (PROTO_VERSION, 3):
                    self.message.emit(f"Firmware speaks protocol v{s['proto']}, interface expects v{PROTO_VERSION}")
                else:
                    self.got_settings = True
                    self._device = s
                    self.settings_received.emit(s)
            elif ptype == PKT_TEXT:
                self.message.emit("Device: " + payload.decode("ascii", "replace"))
            elif ptype == PKT_REG and len(payload) == 2:
                self.register_received.emit(payload[0], payload[1])


class SerialLink(DeviceLink):
    def __init__(self, port: str, baud: int):
        super().__init__()
        self.port = port
        self.baud = baud
        self._ser = None

    def _write(self, data):
        try:
            self._ser.write(data)
            return True
        except (serial.SerialException, OSError) as e:
            self.message.emit(f"Serial write failed: {e}")
            return False

    def run(self):
        try:
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout = self.port, self.baud, 0.02
            # Keep DTR/RTS inactive: on most systems this stops the Uno from rebooting
            # when the port opens, so data starts immediately instead of after ~2 s.
            ser.dtr = False
            ser.rts = False
            ser.open()
            self._ser = ser
        except (serial.SerialException, OSError, ValueError) as e:
            self.link_state.emit(False, f"Could not open {self.port}: {e}")
            return
        self.link_state.emit(True, f"{os.path.basename(self.port)} @ {self.baud // 1000} kbaud")
        # Ask right away. If the board did reboot, its boot message answers instead,
        # and the reply-timeout retry covers the bootloader window.
        self.request_settings()
        try:
            while self._running:
                waiting = self._ser.in_waiting
                data = self._ser.read(waiting if waiting else 1)
                if data:
                    self._feed(data)
                self._service_commands()
        except (serial.SerialException, OSError):
            self.message.emit("Serial connection lost (unplugged?)")
        finally:
            self._ser.close()
            self.link_state.emit(False, "Disconnected")


class UdpLink(DeviceLink):
    """Receives the stream over UDP. Commands go back to whoever sent the last datagram."""

    def __init__(self, port: int):
        super().__init__()
        self.port = port
        self._sock = None
        self._peer = None

    def _write(self, data):
        if self._peer is None:
            self.message.emit("UDP: no data received yet, don't know where to send commands")
            return False
        try:
            self._sock.sendto(data, self._peer)
            return True
        except OSError as e:
            self.message.emit(f"UDP send failed: {e}")
            return False

    def run(self):
        try:
            self._sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self._sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
            self._sock.bind(("", self.port))
            self._sock.settimeout(0.05)
        except OSError as e:
            self.link_state.emit(False, f"UDP error: {e}")
            return
        self.link_state.emit(True, f"UDP port {self.port}")
        try:
            while self._running:
                try:
                    data, addr = self._sock.recvfrom(65535)
                    first = self._peer is None
                    self._peer = addr
                    self._feed(data)
                    if first and not self.got_settings:
                        self.request_settings()
                except socket.timeout:
                    pass
                self._service_commands()
        finally:
            self._sock.close()
            self.link_state.emit(False, "Disconnected")


class ReplayLink(DeviceLink):
    """Plays back a recording in real time. Commands are ignored."""

    def __init__(self, path: str):
        super().__init__()
        self.path = path

    def _write(self, data):
        self.message.emit("Replay: commands are ignored")
        return False

    def run(self):
        try:
            f = open(self.path, "rb")
        except OSError as e:
            self.link_state.emit(False, f"Replay error: {e}")
            return
        with f:
            if f.read(len(REC_MAGIC)) != REC_MAGIC:
                self.link_state.emit(False, "Not an Open Echo recording")
                return
            self.link_state.emit(True, f"Replay {os.path.basename(self.path)}")
            prev_ts = None
            while self._running:
                hdr = f.read(12)
                if len(hdr) < 12:
                    break
                ts, length = struct.unpack("<dI", hdr)
                raw = f.read(length)
                if prev_ts is not None:
                    time.sleep(min(max(ts - prev_ts, 0.0), 1.0))
                prev_ts = ts
                self._feed(raw)
                self._service_commands()
        self.link_state.emit(False, "Replay finished")


# =============================================================================
# NMEA 0183 output over TCP (non-blocking, any number of clients)
# =============================================================================
def nmea(body: str) -> bytes:
    chk = 0
    for c in body:
        chk ^= ord(c)
    return f"${body}*{chk:02X}\r\n".encode("ascii")


class NmeaServer:
    def __init__(self, port: int):
        self.port = port
        self.clients = []
        self.sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self.sock.bind(("0.0.0.0", port))
        self.sock.listen(5)
        self.sock.setblocking(False)

    def _accept(self):
        while True:
            try:
                c, _ = self.sock.accept()
                c.setblocking(False)
                self.clients.append(c)
            except (BlockingIOError, OSError):
                return

    def send_depth(self, depth_m: float):
        self._accept()
        ft, fa = depth_m * 3.28084, depth_m * 0.546807
        data = nmea(f"SDDBT,{ft:.1f},f,{depth_m:.2f},M,{fa:.1f},F") + nmea(f"SDDPT,{depth_m:.2f},0.0")
        for c in self.clients[:]:
            try:
                c.sendall(data)
            except OSError:
                self.clients.remove(c)
                c.close()

    def close(self):
        for c in self.clients:
            c.close()
        self.sock.close()


def get_local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))  # no packet is sent
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


# =============================================================================
# Serial port discovery
# =============================================================================
# USB vendor ids of Arduinos and common USB-serial chips (Arduino, CH340, FTDI, CP210x, Adafruit)
LIKELY_VIDS = {0x2341, 0x2A03, 0x1A86, 0x0403, 0x10C4, 0x239A}


def list_serial_ports():
    """[(device, label, likely_arduino)], likely Arduinos first."""
    out = []
    for p in serial.tools.list_ports.comports():
        dev = p.device
        low = dev.lower()
        if dev.startswith("/dev/tty.") or "bluetooth" in low or "debug-console" in low:
            continue  # macOS: use /dev/cu.*, skip built-in junk ports
        likely = p.vid in LIKELY_VIDS or any(k in low for k in ("usbserial", "usbmodem", "wchusbserial", "ttyusb", "ttyacm"))
        label = os.path.basename(dev) + ("  (USB serial)" if likely else "")
        out.append((dev, label, likely))
    out.sort(key=lambda t: (not t[2], t[0]))
    return out


# =============================================================================
# Settings definitions
# =============================================================================
BPF_PRESETS = [(0x00, "40 kHz"), (0x09, "68 kHz"), (0x10, "100 kHz"), (0x18, "151 kHz"), (0x1E, "200 kHz")]
BPF_FREQ = {0x00: 40000, 0x09: 68000, 0x10: 100000, 0x18: 151000, 0x1E: 200000}
# ECHO_INT_CONFIG (0x17): bit 4 = comparator on, bits 3..0 = level; 0.4 V + 0.04 V/step (VOUT_SCALE_SEL = 0)
TUSS_THRESHOLDS = [(0x10 | lvl, f"{0.4 + 0.04 * lvl:.2f} V") for lvl in range(16)] + [(0x00, "Off")]

# name: (label, kind, range/options, suffix, tooltip)
PARAMS = {
    "num_samples": ("Samples per ping", "int", (100, MAX_SAMPLES), "",
                    "More samples = more range, but fewer pings per second."),
    "adc_prescaler": ("Sample period", "choice",
                      [(16, "13 µs  (finest)"), (32, "26 µs"), (64, "52 µs"), (128, "104 µs  (longest range)")], "",
                      "Time between samples. Longer = more range for the same number of samples."),
    "blindzone": ("Blind zone", "int", (0, MAX_SAMPLES - 1), " samples",
                  "Bottom detection ignores echoes before this sample (transducer ringing)."),
    "ping_interval": ("Pause between pings", "int", (0, 5000), " ms", "Idle time after each ping."),
    "drive_freq": ("Frequency", "int", (20000, MAX_DRIVE_FREQ), " Hz",
                   "Transducer frequency. Rounded to the nearest value the timer can make (shown below)."),
    "burst_pulses": ("Pulses per burst", "int", (1, 63), "",
                     "More pulses = stronger echo, but longer ringing (bigger blind zone)."),
    "bpf_reg": ("Band-pass filter", "choice", BPF_PRESETS, "",
                "TUSS4470 receive filter (register 0x10). Should match the transducer frequency."),
    "lna_gain": ("Amplifier gain", "choice", [(1, "10 V/V"), (3, "12.5 V/V"), (0, "15 V/V"), (2, "20 V/V")], "",
                 "TUSS4470 low-noise amplifier gain (register 0x13)."),
    "depth_mode": ("Method", "choice", DEPTH_MODES, "",
                   "TUSS threshold: first comparator edge (OUT4) after the blind zone.\n"
                   "Strongest echo: largest sample after the blind zone.\n"
                   "Software threshold: first sample at or above the threshold after the blind zone."),
    "tuss_threshold": ("Threshold", "choice", TUSS_THRESHOLDS, "",
                       "TUSS4470 comparator level on the filtered signal (register 0x17)."),
    "sw_threshold": ("Threshold", "int", (0, 255), "", "Sample value (0-255) that counts as the bottom."),
    "vdrv_reg": ("VDRV_CTRL (0x16)", "hex", (0, 255), "", "Raw TUSS4470 register value, see datasheet."),
}
GROUPS = [
    ("Range", ["num_samples", "adc_prescaler", "blindzone", "ping_interval"]),
    ("Transmit", ["drive_freq", "burst_pulses"]),
    ("Receive", ["bpf_reg", "lna_gain"]),
    ("Bottom detection", ["depth_mode", "tuss_threshold", "sw_threshold"]),
]
APPLY_ORDER = [n for n in PARAM_IDS if n in PARAMS]  # num_samples before blindzone


def make_param_widget(kind, opts, suffix=""):
    if kind in ("int", "hex"):
        w = QtWidgets.QSpinBox()
        w.setRange(*opts)
        w.setKeyboardTracking(False)  # apply when typing is finished, not on every digit
        w.setSuffix(suffix)
        if kind == "hex":
            w.setDisplayIntegerBase(16)
            w.setPrefix("0x")
        return w
    w = QtWidgets.QComboBox()
    for value, text in opts:
        w.addItem(text, value)
    return w


def widget_value(w) -> int:
    return w.value() if isinstance(w, QtWidgets.QSpinBox) else w.currentData()


def set_widget_value(w, value: int):
    w.blockSignals(True)
    if isinstance(w, QtWidgets.QSpinBox):
        w.setValue(value)
    else:
        i = w.findData(value)
        if i < 0:
            w.addItem(f"0x{value:02X} (custom)", value)
            i = w.count() - 1
        w.setCurrentIndex(i)
    w.blockSignals(False)


def make_lut(name: str) -> np.ndarray:
    ge = pg.GradientEditorItem()
    try:
        ge.loadPreset(name)
    except KeyError:
        ge.loadPreset("grey")
    return ge.getLookupTable(256, alpha=False)


COLORMAPS = ["cyclic", "viridis", "plasma", "inferno", "magma", "thermal", "flame", "yellowy",
             "bipolar", "spectrum", "greyclip", "grey"]
SOUND_PRESETS = [("Fresh water", 1481), ("Sea water", 1500), ("Air (20 °C)", 343)]
M_TO_FT = 3.28084
RECORD_DIR = os.path.join(os.path.expanduser("~"), "Documents", "OpenEcho")


def group(title: str):
    box = QtWidgets.QGroupBox(title)
    form = QtWidgets.QFormLayout(box)
    form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
    return box, form


def hint_label():
    lbl = QtWidgets.QLabel()
    lbl.setWordWrap(True)
    lbl.setStyleSheet("color: #9a9a9a; font-size: 12px;")
    return lbl


# =============================================================================
# Main window
# =============================================================================
class MainWindow(QtWidgets.QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("Open Echo")
        self.resize(480, 800)
        self.qs = QtCore.QSettings("OpenEcho", "Interface")

        self.link: Optional[DeviceLink] = None
        self.device_settings: Optional[dict] = None
        self.saved_settings: Optional[dict] = None
        self.firmware = ""
        self.recorder: Optional[Recorder] = None
        self.rec_started = 0.0
        self.nmea: Optional[NmeaServer] = None

        self.n_samples = 0
        self.sample_time = sample_period(16)
        self.history: Optional[np.ndarray] = None
        self.filled = 0
        self.ascan_x = np.zeros(0)
        self.latest: Optional[EchoFrame] = None
        self.depth_m: Optional[float] = None
        self.depth_window = deque(maxlen=1)
        self.dirty = False
        self.frames = 0
        self.dropped = 0
        self.last_seq = None
        self.last_ok = self.last_bad = 0
        self.last_nmea = 0.0

        self._port_devices = None
        self.manual_disconnect = False
        self.autoconnect_pause_until = 0.0

        central = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(central)
        v.setContentsMargins(6, 6, 6, 0)
        v.setSpacing(6)
        v.addLayout(self._build_connection_bar())
        self.tabs = QtWidgets.QTabWidget()
        self.tabs.addTab(self._build_sonar_tab(), "Sonar")
        self.tabs.addTab(self._build_settings_tab(), "Settings")
        v.addWidget(self.tabs, 1)
        self.setCentralWidget(central)

        self.rate_label = QtWidgets.QLabel("")
        self.statusBar().addPermanentWidget(self.rate_label)

        self.apply_timer = QtCore.QTimer(self, singleShot=True, interval=300, timeout=self.apply_changes)

        self._load_ui_settings()
        self._update_controls()
        self._update_hints()

        QtCore.QTimer(self, timeout=self._redraw).start(33)         # max ~30 fps redraw
        QtCore.QTimer(self, timeout=self._update_stats).start(1000)
        QtCore.QTimer(self, timeout=self._poll_ports).start(1500)   # hot-plug + auto-connect
        QtCore.QTimer.singleShot(0, self._poll_ports)

    # ================================================================== UI build
    def _build_connection_bar(self):
        h = QtWidgets.QHBoxLayout()
        self.conn_dot = QtWidgets.QLabel("●")
        self.conn_dot.setStyleSheet("color: #666; font-size: 18px;")
        h.addWidget(self.conn_dot)
        self.port_combo = QtWidgets.QComboBox()
        self.port_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.port_combo.setMinimumContentsLength(10)
        self.port_combo.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        self.port_combo.setPlaceholderText("No device found")
        h.addWidget(self.port_combo, 1)
        self.connect_btn = QtWidgets.QPushButton("Connect", clicked=self.toggle_connection)
        self.connect_btn.setMinimumWidth(100)
        h.addWidget(self.connect_btn)
        more = QtWidgets.QToolButton(text="⋯")
        more.setPopupMode(QtWidgets.QToolButton.InstantPopup)
        menu = QtWidgets.QMenu(more)
        menu.addAction("Listen on UDP…", self.connect_udp)
        menu.addAction("Replay a recording…", self.connect_replay)
        menu.addSeparator()
        menu.addAction("Open recordings folder", self._open_record_dir)
        menu.addAction("Full screen  (F11)", self.toggle_fullscreen)
        more.setMenu(menu)
        h.addWidget(more)
        return h

    def _build_sonar_tab(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(0, 4, 0, 4)

        top = QtWidgets.QHBoxLayout()
        self.depth_label = QtWidgets.QLabel("---")
        self.depth_label.setStyleSheet("color: #00ffcc; font-size: 52px; font-weight: bold;")
        top.addWidget(self.depth_label, 1)
        self.info_label = QtWidgets.QLabel("")
        self.info_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        self.info_label.setStyleSheet("color: #9a9a9a;")
        top.addWidget(self.info_label)
        v.addLayout(top)

        # history (left) and latest ping (right) share one depth axis, surface on top
        split = QtWidgets.QSplitter(Qt.Horizontal)
        self.waterfall = pg.PlotWidget()
        self.waterfall.setMouseEnabled(x=False, y=False)
        self.waterfall.hideButtons()
        self.waterfall.invertY(True)
        self.waterfall.hideAxis("bottom")
        self.waterfall.showGrid(x=False, y=True, alpha=0.3)
        self.img = pg.ImageItem(axisOrder="row-major")
        self.waterfall.addItem(self.img)
        self.wf_depth_line = pg.InfiniteLine(angle=0, pen=pg.mkPen("r", width=2))
        self.waterfall.addItem(self.wf_depth_line)
        split.addWidget(self.waterfall)

        self.ascan = pg.PlotWidget()
        self.ascan.setMouseEnabled(x=False, y=False)
        self.ascan.hideButtons()
        self.ascan.setYLink(self.waterfall)
        self.ascan.invertY(True)
        self.ascan.hideAxis("left")
        self.ascan.hideAxis("bottom")
        self.ascan.setXRange(0, 255, padding=0.02)
        self.ascan.showGrid(x=False, y=True, alpha=0.3)
        self.ascan_blind = pg.LinearRegionItem(orientation="horizontal", movable=False,
                                               brush=pg.mkBrush(255, 255, 255, 25))
        self.ascan.addItem(self.ascan_blind)
        self.ascan_curve = self.ascan.plot(pen=pg.mkPen("c", width=1))
        self.ascan_depth = pg.InfiniteLine(angle=0, pen=pg.mkPen("r", width=2))
        self.ascan.addItem(self.ascan_depth)
        self.ascan_thr = pg.InfiniteLine(angle=90, pen=pg.mkPen("y", style=Qt.DashLine))
        self.ascan.addItem(self.ascan_thr)
        split.addWidget(self.ascan)
        split.setStretchFactor(0, 3)
        split.setStretchFactor(1, 1)
        split.setSizes([360, 120])
        v.addWidget(split, 1)

        row = QtWidgets.QHBoxLayout()
        self.start_btn = QtWidgets.QPushButton("▶  Start", clicked=self.toggle_streaming)
        self.rec_btn = QtWidgets.QPushButton("●  Record", clicked=self.toggle_recording)
        for b in (self.start_btn, self.rec_btn):
            b.setMinimumHeight(40)
            row.addWidget(b)
        v.addLayout(row)
        return w

    def _build_settings_tab(self):
        page = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(page)
        self.param_widgets = {}
        self.param_rows = {}

        def add_param(form, name):
            label, kind, opts, suffix, tip = PARAMS[name]
            w = make_param_widget(kind, opts, suffix)
            w.setToolTip(tip)
            (w.valueChanged if isinstance(w, QtWidgets.QSpinBox) else w.currentIndexChanged).connect(self._on_param_edited)
            lbl = QtWidgets.QLabel(label)
            lbl.setToolTip(tip)
            form.addRow(lbl, w)
            self.param_widgets[name] = w
            self.param_rows[name] = (lbl, w)

        self.hints = {}
        for title, names in GROUPS:
            box, form = group(title)
            for name in names:
                add_param(form, name)
            self.hints[title] = hint_label()
            form.addRow(self.hints[title])
            v.addWidget(box)

        # ---- display (PC side only)
        box, f = group("Display")
        sos = QtWidgets.QHBoxLayout()
        self.sound_speed = QtWidgets.QSpinBox(minimum=200, maximum=2000, value=1440, suffix=" m/s")
        self.sound_speed.valueChanged.connect(self._geometry_changed)
        sos.addWidget(self.sound_speed, 1)
        preset = QtWidgets.QComboBox()
        preset.addItem("Preset…")
        for text, val in SOUND_PRESETS:
            preset.addItem(f"{text} ({val})", val)
        preset.activated.connect(lambda i: (i and self.sound_speed.setValue(preset.itemData(i)), preset.setCurrentIndex(0)))
        sos.addWidget(preset)
        f.addRow("Speed of sound", sos)
        self.units = QtWidgets.QComboBox()
        self.units.addItems(["Meters", "Feet"])
        self.units.currentIndexChanged.connect(self._geometry_changed)
        f.addRow("Units", self.units)
        self.cmap_combo = QtWidgets.QComboBox()
        self.cmap_combo.addItems(COLORMAPS)
        self.cmap_combo.currentTextChanged.connect(lambda n: self.img.setLookupTable(make_lut(n)))
        f.addRow("Colors", self.cmap_combo)
        self.levels_combo = QtWidgets.QComboBox()
        self.levels_combo.addItems(["Auto", "Fixed (0–255)"])
        self.levels_combo.currentIndexChanged.connect(lambda *_: setattr(self, "dirty", True))
        f.addRow("Contrast", self.levels_combo)
        self.history_rows = QtWidgets.QSpinBox(minimum=50, maximum=3000, value=300, suffix=" pings")
        self.history_rows.setKeyboardTracking(False)
        self.history_rows.valueChanged.connect(self._reset_history)
        f.addRow("History", self.history_rows)
        self.smoothing = QtWidgets.QSpinBox(minimum=1, maximum=25, value=1, suffix=" pings")
        self.smoothing.setSpecialValueText("Off")
        self.smoothing.setToolTip("Median of the last N depth readings, for a calmer depth display")
        self.smoothing.valueChanged.connect(lambda n: setattr(self, "depth_window", deque(self.depth_window, maxlen=n)))
        f.addRow("Depth smoothing", self.smoothing)
        self.show_ascan = QtWidgets.QCheckBox("Show current ping next to the history", checked=True)
        self.show_ascan.toggled.connect(self.ascan.setVisible)
        f.addRow(self.show_ascan)
        v.addWidget(box)

        # ---- NMEA output
        box, f = group("Chart plotter output (NMEA over TCP)")
        self.nmea_check = QtWidgets.QCheckBox("Send depth (SDDBT + SDDPT, once per second)")
        self.nmea_check.toggled.connect(self._toggle_nmea)
        f.addRow(self.nmea_check)
        self.nmea_port = QtWidgets.QSpinBox(minimum=1, maximum=65535, value=10110)
        f.addRow("Port", self.nmea_port)
        self.nmea_hint = hint_label()
        f.addRow(self.nmea_hint)
        v.addWidget(box)

        # ---- device
        box, f = group("Device")
        self.autoconnect = QtWidgets.QCheckBox("Connect automatically when the sonar is plugged in", checked=True)
        f.addRow(self.autoconnect)
        self.baud_combo = QtWidgets.QComboBox()
        self.baud_combo.addItems(["1000000", "2000000"])
        self.baud_combo.setToolTip("Must match UART_BAUD in the firmware")
        f.addRow("Baud rate", self.baud_combo)
        btns = QtWidgets.QHBoxLayout()
        self.save_btn = QtWidgets.QPushButton("Save to device", clicked=self.save_to_device)
        self.save_btn.setToolTip("Store the current settings in the Arduino's EEPROM so they survive a power cycle")
        self.defaults_btn = QtWidgets.QPushButton("Restore defaults", clicked=self.restore_defaults)
        btns.addWidget(self.save_btn)
        btns.addWidget(self.defaults_btn)
        f.addRow(btns)
        self.device_hint = hint_label()
        f.addRow(self.device_hint)
        v.addWidget(box)

        # ---- advanced (collapsed)
        self.adv_toggle = QtWidgets.QToolButton(text="Advanced", checkable=True)
        self.adv_toggle.setToolButtonStyle(Qt.ToolButtonTextBesideIcon)
        self.adv_toggle.setArrowType(Qt.RightArrow)
        self.adv_toggle.setStyleSheet("QToolButton { border: none; font-weight: bold; }")
        v.addWidget(self.adv_toggle)
        self.adv_box = QtWidgets.QWidget()
        av = QtWidgets.QVBoxLayout(self.adv_box)
        av.setContentsMargins(0, 0, 0, 0)
        box, f = group("TUSS4470 registers")
        add_param(f, "vdrv_reg")
        reg = QtWidgets.QHBoxLayout()
        self.reg_addr = QtWidgets.QSpinBox(minimum=0, maximum=0x3F, prefix="0x")
        self.reg_addr.setDisplayIntegerBase(16)
        self.reg_val = QtWidgets.QSpinBox(minimum=0, maximum=0xFF, prefix="0x")
        self.reg_val.setDisplayIntegerBase(16)
        self.reg_read_btn = QtWidgets.QPushButton("Read", clicked=lambda: self.link and self.link.tuss_read(self.reg_addr.value()))
        self.reg_write_btn = QtWidgets.QPushButton(
            "Write", clicked=lambda: self.link and self.link.tuss_write(self.reg_addr.value(), self.reg_val.value()))
        for wdg in (QtWidgets.QLabel("Reg"), self.reg_addr, QtWidgets.QLabel("="), self.reg_val, self.reg_read_btn, self.reg_write_btn):
            reg.addWidget(wdg)
        f.addRow(reg)
        av.addWidget(box)
        box, f = group("Log")
        self.log_view = QtWidgets.QPlainTextEdit(readOnly=True)
        self.log_view.setMaximumBlockCount(500)
        self.log_view.setMinimumHeight(140)
        f.addRow(self.log_view)
        av.addWidget(box)
        self.adv_box.setVisible(False)
        self.adv_toggle.toggled.connect(lambda on: (self.adv_box.setVisible(on),
                                                    self.adv_toggle.setArrowType(Qt.DownArrow if on else Qt.RightArrow)))
        v.addWidget(self.adv_box)
        v.addStretch(1)

        scroll = QtWidgets.QScrollArea(widgetResizable=True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setFrameShape(QtWidgets.QFrame.NoFrame)
        scroll.setWidget(page)
        return scroll

    # ================================================================== persistence
    def _load_ui_settings(self):
        q = self.qs
        self.sound_speed.setValue(q.value("sound_speed", 1440, type=int))
        self.units.setCurrentIndex(q.value("units", 0, type=int))
        self.history_rows.setValue(q.value("history_rows", 300, type=int))
        self.cmap_combo.setCurrentText(q.value("cmap", "cyclic"))
        self.img.setLookupTable(make_lut(self.cmap_combo.currentText()))
        self.levels_combo.setCurrentIndex(q.value("levels", 0, type=int))
        self.smoothing.setValue(q.value("smoothing", 1, type=int))
        self.show_ascan.setChecked(q.value("show_ascan", True, type=bool))
        self.nmea_port.setValue(q.value("nmea_port", 10110, type=int))
        self.autoconnect.setChecked(q.value("autoconnect", True, type=bool))
        self.baud_combo.setCurrentText(q.value("baud", "1000000"))

    def _save_ui_settings(self):
        q = self.qs
        for key, val in [("sound_speed", self.sound_speed.value()), ("units", self.units.currentIndex()),
                         ("history_rows", self.history_rows.value()), ("cmap", self.cmap_combo.currentText()),
                         ("levels", self.levels_combo.currentIndex()), ("smoothing", self.smoothing.value()),
                         ("show_ascan", self.show_ascan.isChecked()), ("nmea_port", self.nmea_port.value()),
                         ("autoconnect", self.autoconnect.isChecked()), ("baud", self.baud_combo.currentText())]:
            q.setValue(key, val)
        if isinstance(self.link, SerialLink):
            q.setValue("serial_port", self.link.port)

    # ================================================================== connection
    def _poll_ports(self):
        """Keep the port list current (hot-plug) and auto-connect when the sonar appears."""
        if self.link is not None:
            return
        ports = list_serial_ports()
        devices = [d for d, _, _ in ports]
        if devices != self._port_devices:
            if self._port_devices is not None and set(devices) != set(self._port_devices):
                self.manual_disconnect = False  # something was (re)plugged
            self._port_devices = devices
            wanted = self.port_combo.currentData() or self.qs.value("serial_port", "")
            self.port_combo.blockSignals(True)
            self.port_combo.clear()
            for dev, label, _ in ports:
                self.port_combo.addItem(label, dev)
            i = self.port_combo.findData(wanted)
            self.port_combo.setCurrentIndex(i if i >= 0 else (0 if ports else -1))
            self.port_combo.blockSignals(False)
            self._update_controls()

        if (self.autoconnect.isChecked() and not self.manual_disconnect
                and time.monotonic() > self.autoconnect_pause_until):
            remembered = self.qs.value("serial_port", "")
            target = remembered if remembered in devices else next((d for d, _, likely in ports if likely), None)
            if target:
                self.port_combo.setCurrentIndex(self.port_combo.findData(target))
                self.connect_serial(target)

    def toggle_connection(self):
        if self.link is not None:
            self.manual_disconnect = True
            self._stop_link()
        elif self.port_combo.currentData():
            self.manual_disconnect = False
            self.connect_serial(self.port_combo.currentData())

    def connect_serial(self, port: str):
        self._start_link(SerialLink(port, int(self.baud_combo.currentText())))

    def connect_udp(self):
        port, ok = QtWidgets.QInputDialog.getInt(self, "Listen on UDP", "UDP port:",
                                                 self.qs.value("udp_port", 5005, type=int), 1, 65535)
        if ok:
            self.qs.setValue("udp_port", port)
            self.manual_disconnect = True  # don't let auto-connect take over
            self._start_link(UdpLink(port))

    def connect_replay(self):
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Replay recording", RECORD_DIR,
                                                        "Open Echo recording (*.oerec);;All files (*)")
        if path:
            self.manual_disconnect = True
            self._start_link(ReplayLink(path))

    def _start_link(self, link: DeviceLink):
        self._stop_link()
        self.link = link
        link.echo_received.connect(self._on_echo)
        link.settings_received.connect(self._on_settings)
        link.register_received.connect(self._on_register)
        link.message.connect(self._on_message)
        link.link_state.connect(self._on_link_state)
        link.set_recorder(self.recorder)
        self.device_settings = self.saved_settings = None
        self.last_seq = None
        self.dropped = 0
        self.last_ok = self.last_bad = 0
        self._set_conn_state("connecting", "Connecting…")
        link.start()
        self._update_controls()

    def _stop_link(self):
        if self.link is not None:
            link, self.link = self.link, None
            link.set_recorder(None)
            link.stop()
            self._set_conn_state("off", "Not connected")
        self.device_settings = None
        self._update_controls()

    def _on_link_state(self, connected: bool, desc: str):
        if self.sender() is not self.link:
            return
        self.log(desc)
        if connected:
            self._set_conn_state("on", desc)
        else:
            if not desc.startswith("Disconnected") and not desc.startswith("Replay finished"):
                self.autoconnect_pause_until = time.monotonic() + 5  # failed: don't hammer the port
            self.link = None
            self.device_settings = None
            self._set_conn_state("off", desc)
            self._port_devices = None  # force a fresh port scan
        self._update_controls()

    def _set_conn_state(self, state: str, text: str):
        color = {"on": "#00d084", "connecting": "#e0b000", "off": "#666"}[state]
        self.conn_dot.setStyleSheet(f"color: {color}; font-size: 18px;")
        self.conn_dot.setToolTip(text)
        self.statusBar().showMessage(text, 4000)

    def _update_controls(self):
        link = self.link
        connected = link is not None
        can_cmd = connected and not isinstance(link, ReplayLink)
        has_settings = can_cmd and self.device_settings is not None
        self.connect_btn.setText("Disconnect" if connected else "Connect")
        self.connect_btn.setEnabled(connected or self.port_combo.count() > 0)
        self.port_combo.setEnabled(not connected)
        self.start_btn.setEnabled(has_settings)
        streaming = bool(self.device_settings and self.device_settings["streaming"])
        self.start_btn.setText("■  Stop" if streaming else "▶  Start")
        for w in list(self.param_widgets.values()) + [self.save_btn, self.defaults_btn, self.reg_read_btn, self.reg_write_btn]:
            w.setEnabled(has_settings)
        if not connected:
            self.rate_label.setText("")

    # ================================================================== device settings
    def _on_settings(self, s: dict):
        first = self.device_settings is None
        self.device_settings = s
        if first or self.saved_settings is None:
            self.saved_settings = dict(s)  # what the device booted with = what is stored
        for name in APPLY_ORDER:
            if name == "blindzone":
                self.param_widgets["blindzone"].setMaximum(s["num_samples"] - 1)
            set_widget_value(self.param_widgets[name], s[name])
        self._update_controls()
        self._update_hints()

    def _on_param_edited(self, *_):
        self._update_hints()
        self.apply_timer.start()  # auto-apply shortly after the last change

    def apply_changes(self):
        if not self.link or self.device_settings is None:
            return
        for name in APPLY_ORDER:
            value = widget_value(self.param_widgets[name])
            if value != self.device_settings[name]:
                self.link.set_param(name, value)

    def save_to_device(self):
        if self.link:
            self.apply_timer.stop()
            self.apply_changes()
            self.link.save_settings()

    def restore_defaults(self):
        if self.link and QtWidgets.QMessageBox.question(
                self, "Restore defaults",
                "Load the firmware's default settings?\nThey are only stored permanently when you press 'Save to device'."
        ) == QtWidgets.QMessageBox.Yes:
            self.link.load_defaults()

    def toggle_streaming(self):
        if self.link and self.device_settings:
            self.link.set_param("streaming", 0 if self.device_settings["streaming"] else 1)

    def _update_hints(self):
        w = self.param_widgets
        n = widget_value(w["num_samples"])
        w["blindzone"].setMaximum(n - 1)
        t = sample_period(widget_value(w["adc_prescaler"]))
        mps = t * self.sound_speed.value() / 2
        ping_ms = n * t * 1000
        rate = 1000 / (ping_ms + widget_value(w["ping_interval"]) + 1)
        unit, k = ("ft", M_TO_FT) if self.units.currentIndex() else ("m", 1.0)
        self.hints["Range"].setText(
            f"Range {n * mps * k:.1f} {unit} · blind zone {widget_value(w['blindzone']) * mps * k:.2f} {unit} · "
            f"resolution {mps * 100:.2f} cm · ≈{rate:.0f} pings/s")

        f_req = widget_value(w["drive_freq"])
        f_act = actual_drive_freq(f_req)
        burst_us = widget_value(w["burst_pulses"]) / f_act * 1e6
        tx = f"Actual {f_act / 1000:.3f} kHz · burst {burst_us:.0f} µs"
        if f_req > ISR_BURST_MAX_FREQ:
            tx += " · sampling pauses during the burst"
        self.hints["Transmit"].setText(tx)

        bpf = BPF_FREQ.get(widget_value(w["bpf_reg"]))
        warn = ""
        if bpf and f_act <= 250_000 and abs(bpf - f_act) / f_act > 0.15:
            warn = f"⚠ Filter is set to {bpf // 1000} kHz but the transducer runs at {f_act / 1000:.0f} kHz."
        self.hints["Receive"].setText(warn)
        self.hints["Receive"].setVisible(bool(warn))

        mode = widget_value(w["depth_mode"])
        for name, visible in (("tuss_threshold", mode == 0), ("sw_threshold", mode == 2)):
            for wdg in self.param_rows[name]:
                wdg.setVisible(visible)
        self.hints["Bottom detection"].setText(
            ["Uses the TUSS4470 comparator output (OUT4).",
             "Picks the strongest echo after the blind zone.",
             "Picks the first sample above the threshold after the blind zone."][mode if mode in (0, 1, 2) else 0])

        dev, saved = self.device_settings, self.saved_settings
        unsaved = bool(dev and saved and any(dev[k] != saved[k] for k in APPLY_ORDER))
        self.save_btn.setText("Save to device  •" if unsaved else "Save to device")
        fw = f"Firmware: {self.firmware}. " if self.firmware else ""
        self.device_hint.setText(fw + ("Changes are active but not saved — they are lost on power-off."
                                       if unsaved else "Changes apply immediately."))
        self.nmea_hint.setText(f"Point your chart plotter at {get_local_ip()}:{self.nmea_port.value()}")

    def _on_register(self, addr: int, value: int):
        self.log(f"TUSS4470 reg 0x{addr:02X} = 0x{value:02X}")
        if addr == self.reg_addr.value():
            self.reg_val.setValue(value)

    def _on_message(self, text: str):
        self.log(text)
        if text.startswith("Device: Open Echo firmware"):
            self.firmware = text.split("firmware", 1)[1].strip()
        elif text.startswith("Device: Settings saved"):
            self.saved_settings = dict(self.device_settings) if self.device_settings else None
        short = text.replace("Device: ", "")
        self.statusBar().showMessage(short if len(short) <= 40 else short[:38] + "…", 5000)
        self._update_hints()

    # ================================================================== data
    def _units(self):
        return ("ft", M_TO_FT) if self.units.currentIndex() else ("m", 1.0)

    def _reset_history(self, *_):
        self.history = None
        self.filled = 0
        self.img.clear()

    def _geometry_changed(self, *_):
        self._apply_geometry()
        self._update_hints()

    def _apply_geometry(self):
        if not self.n_samples:
            return
        unit, k = self._units()
        step = self.sample_time * self.sound_speed.value() / 2 * k  # display units per sample
        rows = self.history.shape[0] if self.history is not None else self.history_rows.value()
        self.waterfall.setLabel("left", "Depth", unit)
        self.waterfall.getAxis("left").enableAutoSIPrefix(False)
        self.waterfall.setXRange(0, rows, padding=0)
        self.waterfall.setYRange(0, self.n_samples * step, padding=0)
        self.ascan_x = np.arange(self.n_samples) * step
        self.dirty = True

    def _on_echo(self, f: EchoFrame):
        self.frames += 1
        if self.last_seq is not None:
            gap = (f.seq - self.last_seq) & 0xFFFF
            if 1 < gap < 1000:
                self.dropped += gap - 1
        self.last_seq = f.seq

        n = len(f.samples)
        rows = self.history_rows.value()
        geometry = n != self.n_samples or f.sample_time != self.sample_time
        if self.history is None or self.history.shape != (rows, n):
            self.history = np.zeros((rows, n), dtype=np.uint8)
            self.filled = 0
            geometry = True
        self.n_samples, self.sample_time = n, f.sample_time
        if geometry:
            self._apply_geometry()

        self.history[:-1] = self.history[1:]
        self.history[-1] = f.samples
        self.filled = min(self.filled + 1, rows)
        self.latest = f
        self.dirty = True

        mps = f.sample_time * self.sound_speed.value() / 2
        if f.depth_index is not None:
            self.depth_window.append(f.depth_index * mps)
            self.depth_m = float(np.median(self.depth_window))
        else:
            self.depth_m = None

        if self.nmea and self.depth_m is not None and time.time() - self.last_nmea >= 1.0:
            self.last_nmea = time.time()
            self.nmea.send_depth(self.depth_m)

    def _redraw(self):
        if self.recorder:
            secs = int(time.time() - self.rec_started)
            self.rec_btn.setText(f"■  Stop recording  {secs // 60:02d}:{secs % 60:02d}")
        if not self.dirty or self.history is None or not self.filled:
            return
        self.dirty = False
        unit, k = self._units()
        step = self.sample_time * self.sound_speed.value() / 2 * k

        h = self.history[-self.filled:]  # only pings received so far, newest on the right
        tr = QtGui.QTransform()
        tr.translate(self.history.shape[0] - self.filled, 0)
        tr.scale(1.0, step)
        self.img.setTransform(tr)
        if self.levels_combo.currentIndex() == 0:
            sub = h[::4] if h.shape[0] > 40 else h
            m, s = float(sub.mean()), float(sub.std())
            lo, hi = max(0.0, m - 2 * s), min(255.0, m + 2 * s)
            if hi - lo < 4:
                lo, hi = 0.0, 255.0
        else:
            lo, hi = 0.0, 255.0
        self.img.setImage(h.T, autoLevels=False, levels=(lo, hi))

        f = self.latest
        if self.ascan.isVisible():
            self.ascan_curve.setData(f.samples, self.ascan_x)
        dev = self.device_settings
        self.ascan_blind.setVisible(dev is not None)
        if dev:
            self.ascan_blind.setRegion((0, dev["blindzone"] * step))
            self.ascan_thr.setVisible(dev["depth_mode"] == 2)
            self.ascan_thr.setValue(dev["sw_threshold"])
        else:
            self.ascan_thr.setVisible(False)

        has_depth = self.depth_m is not None
        for line in (self.wf_depth_line, self.ascan_depth):
            line.setVisible(has_depth)
            if has_depth:
                line.setValue(self.depth_m * k)
        self.depth_label.setText(f"{self.depth_m * k:.2f} {unit}" if has_depth else "---")

        extra = []
        if f.temperature is not None:
            extra.append(f"{f.temperature:.1f} °C")
        if f.drive_voltage is not None:
            extra.append(f"VDRV {f.drive_voltage:.1f} V")
        self.info_label.setText("\n".join(extra))

    def _update_stats(self):
        if self.link is None:
            return
        p = self.link.parser
        ok, bad = p.ok - self.last_ok, p.bad - self.last_bad
        self.last_ok, self.last_bad = p.ok, p.bad
        quality = f" · {100 * ok / (ok + bad):.0f}% ok" if bad else ""
        drop = f" · {self.dropped} dropped" if self.dropped else ""
        self.rate_label.setText(f"{self.frames} pings/s{quality}{drop}")
        self.frames = 0

    # ================================================================== NMEA / recording
    def _toggle_nmea(self, on: bool):
        if self.nmea:
            self.nmea.close()
            self.nmea = None
        if on:
            try:
                self.nmea = NmeaServer(self.nmea_port.value())
                self.log(f"NMEA output on {get_local_ip()}:{self.nmea_port.value()}")
            except OSError as e:
                self._on_message(f"NMEA output failed: {e}")
                self.nmea_check.setChecked(False)
        self.nmea_port.setEnabled(not on)
        self._update_hints()

    def toggle_recording(self):
        if self.recorder is None:
            os.makedirs(RECORD_DIR, exist_ok=True)
            path = os.path.join(RECORD_DIR, time.strftime("openecho_%Y-%m-%d_%H-%M-%S.oerec"))
            try:
                self.recorder = Recorder(path)
            except OSError as e:
                self._on_message(f"Cannot record: {e}")
                return
            self.rec_started = time.time()
            if self.link:
                self.link.set_recorder(self.recorder)
            self.rec_btn.setStyleSheet("background-color: #8b1e1e;")
            self.log(f"Recording to {path}")
            self.statusBar().showMessage("Recording…", 3000)
        else:
            if self.link:
                self.link.set_recorder(None)
            self.recorder.close()
            self.log(f"Saved {self.recorder.packets} packets to {self.recorder.path}")
            self.statusBar().showMessage(f"Recording saved ({self.recorder.packets} packets)", 5000)
            self.recorder = None
            self.rec_btn.setStyleSheet("")
            self.rec_btn.setText("●  Record")

    def _open_record_dir(self):
        os.makedirs(RECORD_DIR, exist_ok=True)
        QtGui.QDesktopServices.openUrl(QtCore.QUrl.fromLocalFile(RECORD_DIR))

    # ================================================================== misc
    def log(self, text: str):
        self.log_view.appendPlainText(time.strftime("%H:%M:%S  ") + text)

    def toggle_fullscreen(self):
        self.showNormal() if self.isFullScreen() else self.showFullScreen()

    def keyPressEvent(self, e):
        key = e.key()
        if key == Qt.Key_Space:
            self.toggle_streaming()
        elif key == Qt.Key_R:
            self.toggle_recording()
        elif key in (Qt.Key_F11, Qt.Key_F):
            self.toggle_fullscreen()
        elif key == Qt.Key_Escape and self.isFullScreen():
            self.showNormal()
        elif key == Qt.Key_Q:
            self.close()
        else:
            super().keyPressEvent(e)

    def closeEvent(self, e):
        self._save_ui_settings()
        self._stop_link()
        if self.recorder:
            self.recorder.close()
        if self.nmea:
            self.nmea.close()
        e.accept()


def apply_dark_theme(app: QtWidgets.QApplication):
    if qdarktheme is not None:
        try:
            qdarktheme.setup_theme("dark")                       # pyqtdarktheme >= 2.0
            return
        except AttributeError:
            try:
                app.setStyleSheet(qdarktheme.load_stylesheet("dark"))  # pyqtdarktheme 1.x
                return
            except Exception:
                pass
    app.setStyle("Fusion")                                       # built-in fallback
    pal = QtGui.QPalette()
    for role, color in [
        (QtGui.QPalette.Window, (43, 43, 43)), (QtGui.QPalette.Base, (30, 30, 30)),
        (QtGui.QPalette.AlternateBase, (43, 43, 43)), (QtGui.QPalette.Button, (60, 60, 60)),
        (QtGui.QPalette.Highlight, (0, 170, 140)),
    ]:
        pal.setColor(role, QtGui.QColor(*color))
    for role in (QtGui.QPalette.WindowText, QtGui.QPalette.Text, QtGui.QPalette.ButtonText):
        pal.setColor(role, Qt.white)
    pal.setColor(QtGui.QPalette.HighlightedText, Qt.black)
    app.setPalette(pal)


def main():
    ap = argparse.ArgumentParser(description="Open Echo sonar interface")
    ap.add_argument("--fullscreen", action="store_true", help="start full screen (e.g. Raspberry Pi display)")
    args = ap.parse_args()

    app = QtWidgets.QApplication(sys.argv)
    apply_dark_theme(app)
    win = MainWindow()
    if args.fullscreen:
        win.showFullScreen()
    else:
        win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
