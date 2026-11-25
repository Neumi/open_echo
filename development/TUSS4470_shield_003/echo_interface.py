#!/usr/bin/env python3
"""
Open Echo interface -- PC side for the Open Echo TUSS4470 firmware v2.

Talks the binary protocol described in open_echo_firmware/protocol.h over
  * USB serial (Arduino Uno),
  * UDP (e.g. an ESP bridge forwarding the serial stream), or
  * a recording made with this tool (replay).

Run:
    python open_echo_interface.py [--fullscreen]

Keys:  Q = quit   C = connect/disconnect serial   Space = start/stop pinging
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
MAX_PAYLOAD = MAX_SAMPLES + ECHO_TRAILER.size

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
    n = len(payload) - ECHO_TRAILER.size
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
    if len(payload) != SETTINGS_STRUCT.size:
        return None
    return dict(zip(SETTINGS_FIELDS, SETTINGS_STRUCT.unpack(payload)))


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
        self._ready_at = 0.0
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
        if now < self._ready_at:
            return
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
                elif s["proto"] != PROTO_VERSION:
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
            self._ser = serial.Serial(self.port, self.baud, timeout=0.02)
        except (serial.SerialException, OSError) as e:
            self.link_state.emit(False, f"Serial error: {e}")
            return
        self.link_state.emit(True, f"{self.port} @ {self.baud} baud")
        # Opening the port resets the Uno; hold commands until the bootloader is done.
        self._ready_at = time.monotonic() + 2.0
        ask_settings_at = self._ready_at
        try:
            while self._running:
                waiting = self._ser.in_waiting
                data = self._ser.read(waiting if waiting else 1)
                if data:
                    self._feed(data)
                if ask_settings_at and time.monotonic() >= ask_settings_at:
                    ask_settings_at = None
                    if not self.got_settings:
                        self.request_settings()
                self._service_commands()
        except (serial.SerialException, OSError) as e:
            self.message.emit(f"Serial error: {e}")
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
# Device settings form
# =============================================================================
BPF_PRESETS = [(0x00, "40 kHz"), (0x09, "68 kHz"), (0x10, "100 kHz"), (0x18, "151 kHz"), (0x1E, "200 kHz")]

# name, label, kind, range/options, tooltip
PARAM_SPECS = [
    ("num_samples", "Samples per ping", "int", (100, MAX_SAMPLES),
     "Number of samples per ping. More samples = more range (and a lower ping rate)."),
    ("blindzone", "Blind zone (samples)", "int", (0, MAX_SAMPLES - 1),
     "Bottom detection ignores everything before this sample (transducer ringing)."),
    ("adc_prescaler", "Sample period", "choice",
     [(16, "13 µs (finest)"), (32, "26 µs"), (64, "52 µs"), (128, "104 µs (longest range)")],
     "Time between samples. Longer = more range for the same number of samples."),
    ("ping_interval", "Pause between pings (ms)", "int", (0, 5000), "Idle time after each ping."),
    ("drive_freq", "Drive frequency (Hz)", "int", (20000, MAX_DRIVE_FREQ),
     "Transducer burst frequency. The timer rounds to the nearest achievable value "
     "(shown below the form). Above 100 kHz the burst is sent with sampling paused for its duration."),
    ("burst_pulses", "Burst pulses", "int", (1, 63), "Pulses per burst. More = stronger echo, longer ringing."),
    ("bpf_reg", "Band-pass filter", "choice", BPF_PRESETS,
     "TUSS4470 band-pass centre frequency (register 0x10). Should match the drive frequency."),
    ("lna_gain", "LNA gain", "choice", [(0, "15 V/V"), (1, "10 V/V"), (2, "20 V/V"), (3, "12.5 V/V")],
     "TUSS4470 low-noise amplifier gain (register 0x13)."),
    ("vdrv_reg", "VDRV_CTRL (0x16)", "hex", (0, 255), "Raw TUSS4470 VDRV_CTRL register, see datasheet."),
    ("depth_mode", "Bottom detection", "choice", DEPTH_MODES,
     "TUSS threshold: first OUT4 comparator edge after the blind zone.\n"
     "Strongest echo: largest sample after the blind zone.\n"
     "Software threshold: first sample >= software threshold after the blind zone."),
    ("tuss_threshold", "TUSS threshold (0x17)", "hex", (0, 255),
     "ECHO_INT_CONFIG register: bit 4 = comparator enable, bits 3..0 = threshold level."),
    ("sw_threshold", "Software threshold", "int", (0, 255), "Used by the 'Software threshold' mode."),
]


def make_param_widget(kind, opts):
    if kind in ("int", "hex"):
        w = QtWidgets.QSpinBox()
        w.setRange(*opts)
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


COLORMAPS = ["viridis", "plasma", "inferno", "magma", "thermal", "flame", "yellowy",
             "bipolar", "spectrum", "cyclic", "greyclip", "grey"]
SOUND_PRESETS = [("Fresh water", 1481), ("Sea water", 1500), ("Air (20 °C)", 343)]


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
        self.recorder: Optional[Recorder] = None
        self.nmea: Optional[NmeaServer] = None

        self.n_samples = 0
        self.sample_time = sample_period(16)
        self.history: Optional[np.ndarray] = None
        self.filled = 0
        self.latest: Optional[EchoFrame] = None
        self.depth_m: Optional[float] = None
        self.depth_window = deque(maxlen=1)
        self.dirty = False
        self.paused = False
        self.frames = 0
        self.dropped = 0
        self.last_seq = None
        self.last_nmea = 0.0

        tabs = QtWidgets.QTabWidget()
        tabs.addTab(self._build_sonar_tab(), "Sonar")
        tabs.addTab(self._build_device_tab(), "Device")
        tabs.addTab(self._build_display_tab(), "Display")
        self.setCentralWidget(tabs)

        self.status = QtWidgets.QLabel("Not connected")
        self.statusBar().addWidget(self.status, 1)

        self._load_ui_settings()
        self._refresh_ports()
        self._update_link_buttons()

        self.redraw_timer = QtCore.QTimer(self, timeout=self._redraw)
        self.redraw_timer.start(33)  # ~30 fps max, independent of ping rate
        self.stats_timer = QtCore.QTimer(self, timeout=self._update_stats)
        self.stats_timer.start(1000)

    # ------------------------------------------------------------------ UI
    def _build_sonar_tab(self):
        w = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(w)
        v.setContentsMargins(4, 4, 4, 4)

        top = QtWidgets.QHBoxLayout()
        self.depth_label = QtWidgets.QLabel("--- m")
        self.depth_label.setStyleSheet("color: #00ffcc; font-size: 48px; font-weight: bold;")
        top.addWidget(self.depth_label, 1)
        self.info_label = QtWidgets.QLabel("")
        self.info_label.setAlignment(Qt.AlignRight | Qt.AlignVCenter)
        top.addWidget(self.info_label)
        v.addLayout(top)

        split = QtWidgets.QSplitter(Qt.Vertical)

        self.waterfall = pg.PlotWidget()
        self.waterfall.setMouseEnabled(x=False, y=False)
        self.waterfall.invertY(True)
        self.waterfall.setLabel("left", "Depth", "m")
        self.waterfall.setLabel("bottom", "Pings")
        self.waterfall.showGrid(x=False, y=True, alpha=0.3)
        self.img = pg.ImageItem(axisOrder="row-major")
        self.waterfall.addItem(self.img)
        self.wf_depth_line = pg.InfiniteLine(angle=0, pen=pg.mkPen("r", width=2))
        self.waterfall.addItem(self.wf_depth_line)
        split.addWidget(self.waterfall)

        self.ascan = pg.PlotWidget()
        self.ascan.setMouseEnabled(x=False, y=False)
        self.ascan.setLabel("bottom", "Depth", "m")
        self.ascan.setLabel("left", "Amplitude")
        self.ascan.setYRange(0, 255, padding=0.02)
        self.ascan_blind = pg.LinearRegionItem(movable=False, brush=pg.mkBrush(255, 255, 255, 25))
        self.ascan.addItem(self.ascan_blind)
        self.ascan_curve = self.ascan.plot(pen=pg.mkPen("c", width=1))
        self.ascan_depth = pg.InfiniteLine(angle=90, pen=pg.mkPen("r", width=2))
        self.ascan.addItem(self.ascan_depth)
        self.ascan_thr = pg.InfiniteLine(angle=0, pen=pg.mkPen("y", style=Qt.DashLine))
        self.ascan.addItem(self.ascan_thr)
        split.addWidget(self.ascan)
        split.setSizes([600, 180])
        v.addWidget(split, 1)

        row = QtWidgets.QHBoxLayout()
        self.start_btn = QtWidgets.QPushButton("Start / Stop", clicked=self.toggle_streaming)
        self.single_btn = QtWidgets.QPushButton("Single ping", clicked=lambda: self.link and self.link.ping_once())
        self.pause_btn = QtWidgets.QPushButton("Freeze", checkable=True, toggled=self._set_paused)
        clear_btn = QtWidgets.QPushButton("Clear", clicked=self._clear_history)
        for b in (self.start_btn, self.single_btn, self.pause_btn, clear_btn):
            row.addWidget(b)
        v.addLayout(row)
        return w

    def _build_device_tab(self):
        page = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(page)

        # --- connection
        conn = QtWidgets.QGroupBox("Connection")
        g = QtWidgets.QGridLayout(conn)
        self.port_combo = QtWidgets.QComboBox()
        self.port_combo.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.port_combo.setMinimumContentsLength(8)
        self.port_combo.setSizePolicy(QtWidgets.QSizePolicy.Expanding, QtWidgets.QSizePolicy.Fixed)
        g.addWidget(QtWidgets.QLabel("Serial"), 0, 0)
        g.addWidget(self.port_combo, 0, 1)
        g.addWidget(QtWidgets.QPushButton("↻", clicked=self._refresh_ports, maximumWidth=32), 0, 2)
        self.baud_combo = QtWidgets.QComboBox()
        self.baud_combo.addItems(["1000000", "2000000"])
        g.addWidget(self.baud_combo, 0, 3)
        self.serial_btn = QtWidgets.QPushButton("Connect", clicked=self.toggle_serial)
        g.addWidget(self.serial_btn, 0, 4)

        g.addWidget(QtWidgets.QLabel("UDP"), 1, 0)
        self.udp_port = QtWidgets.QSpinBox(minimum=1, maximum=65535, value=5005)
        g.addWidget(self.udp_port, 1, 1)
        self.udp_btn = QtWidgets.QPushButton("Listen", clicked=self.toggle_udp)
        g.addWidget(self.udp_btn, 1, 4)

        g.addWidget(QtWidgets.QLabel("File"), 2, 0)
        self.replay_btn = QtWidgets.QPushButton("Replay recording…", clicked=self.toggle_replay)
        g.addWidget(self.replay_btn, 2, 1, 1, 4)
        v.addWidget(conn)

        # --- device settings
        dev = QtWidgets.QGroupBox("Device settings")
        dv = QtWidgets.QVBoxLayout(dev)
        form = QtWidgets.QFormLayout()
        self.param_widgets = {}
        for name, label, kind, opts, tip in PARAM_SPECS:
            w = make_param_widget(kind, opts)
            w.setToolTip(tip)
            sig = w.valueChanged if isinstance(w, QtWidgets.QSpinBox) else w.currentIndexChanged
            sig.connect(self._on_param_edited)
            self.param_widgets[name] = w
            form.addRow(label, w)
        dv.addLayout(form)
        self.range_info = QtWidgets.QLabel("")
        self.range_info.setWordWrap(True)
        self.range_info.setStyleSheet("color: #aaaaaa;")
        dv.addWidget(self.range_info)

        btns = QtWidgets.QGridLayout()
        self.apply_btn = QtWidgets.QPushButton("Apply", clicked=self.apply_settings)
        self.read_btn = QtWidgets.QPushButton("Read from device", clicked=lambda: self.link and self.link.request_settings())
        self.save_btn = QtWidgets.QPushButton("Save to EEPROM", clicked=self.save_to_eeprom)
        self.defaults_btn = QtWidgets.QPushButton("Factory defaults", clicked=self.factory_defaults)
        btns.addWidget(self.apply_btn, 0, 0)
        btns.addWidget(self.read_btn, 0, 1)
        btns.addWidget(self.save_btn, 1, 0)
        btns.addWidget(self.defaults_btn, 1, 1)
        dv.addLayout(btns)
        v.addWidget(dev)

        # --- raw TUSS4470 register access
        reg = QtWidgets.QGroupBox("TUSS4470 register (advanced)")
        h = QtWidgets.QHBoxLayout(reg)
        self.reg_addr = QtWidgets.QSpinBox(minimum=0, maximum=0x3F, prefix="0x")
        self.reg_addr.setDisplayIntegerBase(16)
        self.reg_val = QtWidgets.QSpinBox(minimum=0, maximum=0xFF, prefix="0x")
        self.reg_val.setDisplayIntegerBase(16)
        h.addWidget(QtWidgets.QLabel("Addr"))
        h.addWidget(self.reg_addr)
        h.addWidget(QtWidgets.QLabel("Value"))
        h.addWidget(self.reg_val)
        self.reg_read_btn = QtWidgets.QPushButton("Read", clicked=lambda: self.link and self.link.tuss_read(self.reg_addr.value()))
        self.reg_write_btn = QtWidgets.QPushButton(
            "Write", clicked=lambda: self.link and self.link.tuss_write(self.reg_addr.value(), self.reg_val.value()))
        h.addWidget(self.reg_read_btn)
        h.addWidget(self.reg_write_btn)
        v.addWidget(reg)

        # --- log
        self.log_view = QtWidgets.QPlainTextEdit(readOnly=True)
        self.log_view.setMaximumBlockCount(500)
        self.log_view.setMinimumHeight(100)
        v.addWidget(self.log_view, 1)

        scroll = QtWidgets.QScrollArea(widgetResizable=True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setWidget(page)
        return scroll

    def _build_display_tab(self):
        page = QtWidgets.QWidget()
        v = QtWidgets.QVBoxLayout(page)

        disp = QtWidgets.QGroupBox("Display")
        f = QtWidgets.QFormLayout(disp)
        sos = QtWidgets.QHBoxLayout()
        self.sound_speed = QtWidgets.QSpinBox(minimum=200, maximum=2000, value=1440, suffix=" m/s")
        self.sound_speed.valueChanged.connect(self._geometry_changed)
        sos.addWidget(self.sound_speed)
        preset = QtWidgets.QComboBox()
        preset.addItem("Presets…")
        for text, val in SOUND_PRESETS:
            preset.addItem(f"{text} ({val})", val)
        preset.activated.connect(lambda i: i and self.sound_speed.setValue(preset.itemData(i)))
        sos.addWidget(preset)
        f.addRow("Speed of sound", sos)

        self.history_rows = QtWidgets.QSpinBox(minimum=50, maximum=3000, value=300, suffix=" pings")
        self.history_rows.valueChanged.connect(self._clear_history)
        f.addRow("Waterfall history", self.history_rows)

        self.cmap_combo = QtWidgets.QComboBox()
        self.cmap_combo.addItems(COLORMAPS)
        self.cmap_combo.currentTextChanged.connect(lambda n: self.img.setLookupTable(make_lut(n)))
        f.addRow("Color map", self.cmap_combo)

        self.levels_combo = QtWidgets.QComboBox()
        self.levels_combo.addItems(["Auto contrast (mean ± 2σ)", "Full range (0–255)"])
        f.addRow("Contrast", self.levels_combo)

        self.smoothing = QtWidgets.QSpinBox(minimum=1, maximum=25, value=1, suffix=" pings")
        self.smoothing.setSpecialValueText("off")
        self.smoothing.setToolTip("Median filter over the last N valid depth readings (1 = off)")
        self.smoothing.valueChanged.connect(lambda n: setattr(self, "depth_window", deque(self.depth_window, maxlen=n)))
        f.addRow("Depth smoothing", self.smoothing)

        self.show_ascan = QtWidgets.QCheckBox("Show A-scan (current ping)", checked=True)
        self.show_ascan.toggled.connect(self.ascan.setVisible)
        f.addRow(self.show_ascan)
        self.show_depth = QtWidgets.QCheckBox("Show large depth readout", checked=True)
        self.show_depth.toggled.connect(self.depth_label.setVisible)
        f.addRow(self.show_depth)
        v.addWidget(disp)

        nm = QtWidgets.QGroupBox("NMEA 0183 output (TCP)")
        f2 = QtWidgets.QFormLayout(nm)
        self.nmea_port = QtWidgets.QSpinBox(minimum=1, maximum=65535, value=10110)
        f2.addRow("Port", self.nmea_port)
        self.nmea_check = QtWidgets.QCheckBox("Enable (sends SDDBT + SDDPT once per second)")
        self.nmea_check.toggled.connect(self._toggle_nmea)
        f2.addRow(self.nmea_check)
        self.nmea_info = QtWidgets.QLabel(f"Connect your chart plotter to {get_local_ip()}:<port>")
        self.nmea_info.setTextInteractionFlags(Qt.TextSelectableByMouse)
        f2.addRow(self.nmea_info)
        v.addWidget(nm)

        rec = QtWidgets.QGroupBox("Recording")
        h = QtWidgets.QHBoxLayout(rec)
        self.rec_btn = QtWidgets.QPushButton("Start recording…", checkable=True, toggled=self._toggle_recording)
        h.addWidget(self.rec_btn)
        self.rec_info = QtWidgets.QLabel("")
        h.addWidget(self.rec_info, 1)
        v.addWidget(rec)

        v.addStretch(1)
        return page

    # ------------------------------------------------------------ settings persistence
    def _load_ui_settings(self):
        q = self.qs
        self.sound_speed.setValue(q.value("sound_speed", 1440, type=int))
        self.history_rows.setValue(q.value("history_rows", 300, type=int))
        self.cmap_combo.setCurrentText(q.value("cmap", "cyclic"))
        self.img.setLookupTable(make_lut(self.cmap_combo.currentText()))
        self.levels_combo.setCurrentIndex(q.value("levels", 0, type=int))
        self.smoothing.setValue(q.value("smoothing", 1, type=int))
        self.show_ascan.setChecked(q.value("show_ascan", True, type=bool))
        self.show_depth.setChecked(q.value("show_depth", True, type=bool))
        self.nmea_port.setValue(q.value("nmea_port", 10110, type=int))
        self.udp_port.setValue(q.value("udp_port", 5005, type=int))
        self.baud_combo.setCurrentText(q.value("baud", "1000000"))

    def _save_ui_settings(self):
        q = self.qs
        q.setValue("sound_speed", self.sound_speed.value())
        q.setValue("history_rows", self.history_rows.value())
        q.setValue("cmap", self.cmap_combo.currentText())
        q.setValue("levels", self.levels_combo.currentIndex())
        q.setValue("smoothing", self.smoothing.value())
        q.setValue("show_ascan", self.show_ascan.isChecked())
        q.setValue("show_depth", self.show_depth.isChecked())
        q.setValue("nmea_port", self.nmea_port.value())
        q.setValue("udp_port", self.udp_port.value())
        q.setValue("baud", self.baud_combo.currentText())
        q.setValue("serial_port", self.port_combo.currentText())

    # ------------------------------------------------------------ connection
    def _refresh_ports(self):
        current = self.port_combo.currentText() or self.qs.value("serial_port", "")
        self.port_combo.clear()
        ports = sorted(p.device for p in serial.tools.list_ports.comports())
        # prefer /dev/cu.* on macOS; tty.* blocks on open
        ports = [p for p in ports if not p.startswith("/dev/tty.")] or ports
        self.port_combo.addItems(ports)
        if current in ports:
            self.port_combo.setCurrentText(current)

    def _start_link(self, link: DeviceLink):
        self._stop_link()
        self.link = link
        link.echo_received.connect(self._on_echo)
        link.settings_received.connect(self._on_settings)
        link.register_received.connect(self._on_register)
        link.message.connect(self.log)
        link.link_state.connect(self._on_link_state)
        with_rec = self.recorder
        link.set_recorder(with_rec)
        self.device_settings = None
        self.last_seq = None
        self.dropped = 0
        link.start()
        self._update_link_buttons()

    def _stop_link(self):
        if self.link is not None:
            link, self.link = self.link, None
            link.set_recorder(None)
            link.stop()
        self._update_link_buttons()

    def toggle_serial(self):
        if isinstance(self.link, SerialLink):
            self._stop_link()
        elif self.port_combo.currentText():
            self._start_link(SerialLink(self.port_combo.currentText(), int(self.baud_combo.currentText())))
        else:
            self.log("No serial port selected")

    def toggle_udp(self):
        if isinstance(self.link, UdpLink):
            self._stop_link()
        else:
            self._start_link(UdpLink(self.udp_port.value()))

    def toggle_replay(self):
        if isinstance(self.link, ReplayLink):
            self._stop_link()
            return
        path, _ = QtWidgets.QFileDialog.getOpenFileName(self, "Open recording", "", "Open Echo recording (*.oerec);;All files (*)")
        if path:
            self._start_link(ReplayLink(path))

    def _on_link_state(self, connected: bool, desc: str):
        if self.sender() is not self.link:
            return
        self.log(desc)
        self.status.setText(desc if connected else f"Not connected ({desc})")
        if not connected:
            self.link = None
        self._update_link_buttons()

    def _update_link_buttons(self):
        link = self.link
        self.serial_btn.setText("Disconnect" if isinstance(link, SerialLink) else "Connect")
        self.udp_btn.setText("Stop" if isinstance(link, UdpLink) else "Listen")
        self.replay_btn.setText("Stop replay" if isinstance(link, ReplayLink) else "Replay recording…")
        can_cmd = link is not None and not isinstance(link, ReplayLink)
        for b in (self.apply_btn, self.read_btn, self.save_btn, self.defaults_btn,
                  self.reg_read_btn, self.reg_write_btn, self.start_btn, self.single_btn):
            b.setEnabled(can_cmd)

    # ------------------------------------------------------------ device settings
    def _on_settings(self, s: dict):
        self.device_settings = s
        for name, w in self.param_widgets.items():
            if name == "blindzone":
                continue
            set_widget_value(w, s[name])
        self.param_widgets["blindzone"].setMaximum(s["num_samples"] - 1)
        set_widget_value(self.param_widgets["blindzone"], s["blindzone"])
        self.start_btn.setText("Stop" if s["streaming"] else "Start")
        self._on_param_edited()

    def _on_param_edited(self, *_):
        n = widget_value(self.param_widgets["num_samples"])
        bz_w = self.param_widgets["blindzone"]
        bz_w.setMaximum(n - 1)
        t = sample_period(widget_value(self.param_widgets["adc_prescaler"]))
        mps = t * self.sound_speed.value() / 2
        bz = widget_value(bz_w)
        ping_ms = n * t * 1000
        interval = widget_value(self.param_widgets["ping_interval"])
        f_req = widget_value(self.param_widgets["drive_freq"])
        f_act = actual_drive_freq(f_req)
        pulses = widget_value(self.param_widgets["burst_pulses"])
        burst_us = pulses / f_act * 1e6
        mode = "sampling paused during burst" if f_req > ISR_BURST_MAX_FREQ else "sampling continues during burst"
        self.range_info.setText(
            f"Range 0 – {n * mps:.1f} m · blind zone {bz * mps:.2f} m · "
            f"{mps * 100:.2f} cm/sample · ping {ping_ms:.1f} ms (≈{1000 / (ping_ms + interval + 1):.0f} pings/s)\n"
            f"Drive {f_act / 1000:.3f} kHz actual · burst {burst_us:.0f} µs ({mode})")
        # highlight fields that differ from the device
        dev = self.device_settings
        for name, w in self.param_widgets.items():
            changed = dev is not None and widget_value(w) != dev.get(name)
            w.setStyleSheet("background-color: #5a4a00;" if changed else "")

    def apply_settings(self):
        if not self.link:
            return
        changes = [(name, widget_value(w)) for name, w in self.param_widgets.items()
                   if self.device_settings is None or widget_value(w) != self.device_settings[name]]
        if not changes:
            self.log("Nothing to apply")
            return
        for name, value in changes:  # order of PARAM_SPECS: num_samples before blindzone
            self.link.set_param(name, value)
        self.log("Applying: " + ", ".join(f"{n}={v}" for n, v in changes))

    def save_to_eeprom(self):
        if self.link:
            self.apply_settings()
            self.link.save_settings()

    def factory_defaults(self):
        if self.link and QtWidgets.QMessageBox.question(
                self, "Factory defaults",
                "Load the firmware's default settings?\n(EEPROM is only changed when you save.)") == QtWidgets.QMessageBox.Yes:
            self.link.load_defaults()

    def toggle_streaming(self):
        if self.link:
            on = not (self.device_settings and self.device_settings["streaming"])
            self.link.set_param("streaming", 1 if on else 0)

    def _on_register(self, addr: int, value: int):
        self.log(f"TUSS4470 reg 0x{addr:02X} = 0x{value:02X}")
        if addr == self.reg_addr.value():
            self.reg_val.setValue(value)

    # ------------------------------------------------------------ data
    def _clear_history(self, *_):
        self.history = None
        self.filled = 0
        self.img.clear()
        self.dirty = True

    def _set_paused(self, paused: bool):
        self.paused = paused
        self.pause_btn.setText("Frozen" if paused else "Freeze")

    def _geometry_changed(self, *_):
        self._apply_geometry()
        self._on_param_edited()

    def _apply_geometry(self):
        if not self.n_samples:
            return
        mps = self.sample_time * self.sound_speed.value() / 2
        rows = self.history.shape[0] if self.history is not None else self.history_rows.value()
        self.waterfall.setXRange(0, rows, padding=0)
        self.waterfall.setYRange(0, self.n_samples * mps, padding=0)
        self.ascan.setXRange(0, self.n_samples * mps, padding=0)
        self.ascan_x = np.arange(self.n_samples) * mps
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

        if not self.paused:
            self.history[:-1] = self.history[1:]
            self.history[-1] = f.samples
            self.filled = min(self.filled + 1, rows)
            self.latest = f
            self.dirty = True

        # depth (with optional median smoothing)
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
        if not self.dirty or self.history is None or not self.filled:
            return
        self.dirty = False
        # only draw the pings received so far, right-aligned (newest on the right)
        h = self.history[-self.filled:]
        tr = QtGui.QTransform()
        tr.translate(self.history.shape[0] - self.filled, 0)
        tr.scale(1.0, self.sample_time * self.sound_speed.value() / 2)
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
        if f is None:
            return
        mps = f.sample_time * self.sound_speed.value() / 2
        if self.ascan.isVisible():
            self.ascan_curve.setData(self.ascan_x, f.samples)
        dev = self.device_settings
        if dev:
            self.ascan_blind.setRegion((0, dev["blindzone"] * mps))
            self.ascan_thr.setVisible(dev["depth_mode"] == 2)
            self.ascan_thr.setValue(dev["sw_threshold"])

        if self.depth_m is not None:
            self.depth_label.setText(f"{self.depth_m:.2f} m")
            self.wf_depth_line.setVisible(True)
            self.ascan_depth.setVisible(True)
            self.wf_depth_line.setValue(f.depth_index * mps if f.depth_index is not None else self.depth_m)
            self.ascan_depth.setValue(self.depth_m)
        else:
            self.depth_label.setText("--- m")
            self.wf_depth_line.setVisible(False)
            self.ascan_depth.setVisible(False)

        parts = []
        if f.depth_index is not None:
            parts.append(f"index {f.depth_index}")
        if f.temperature is not None:
            parts.append(f"{f.temperature:.1f} °C")
        if f.drive_voltage is not None:
            parts.append(f"VDRV {f.drive_voltage:.1f} V")
        self.info_label.setText("\n".join(parts))

    def _update_stats(self):
        if self.link is None:
            return
        p = self.link.parser
        rec = f" · REC {self.recorder.packets}" if self.recorder else ""
        self.status.setText(f"{self.frames} pings/s · ok {p.ok} · bad {p.bad} · dropped {self.dropped}{rec}")
        self.frames = 0
        if self.recorder:
            self.rec_info.setText(f"{self.recorder.packets} packets → {os.path.basename(self.recorder.path)}")

    # ------------------------------------------------------------ NMEA / recording
    def _toggle_nmea(self, on: bool):
        if self.nmea:
            self.nmea.close()
            self.nmea = None
        if on:
            try:
                self.nmea = NmeaServer(self.nmea_port.value())
                self.log(f"NMEA server listening on {get_local_ip()}:{self.nmea_port.value()}")
            except OSError as e:
                self.log(f"NMEA server failed: {e}")
                self.nmea_check.setChecked(False)
        self.nmea_port.setEnabled(not on)

    def _toggle_recording(self, on: bool):
        if on:
            default = time.strftime("openecho_%Y%m%d_%H%M%S.oerec")
            path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Record to", default, "Open Echo recording (*.oerec)")
            if not path:
                self.rec_btn.setChecked(False)
                return
            self.recorder = Recorder(path)
            if self.link:
                self.link.set_recorder(self.recorder)
            self.rec_btn.setText("Stop recording")
            self.log(f"Recording to {path}")
        elif self.recorder:
            if self.link:
                self.link.set_recorder(None)
            self.recorder.close()
            self.log(f"Recording stopped: {self.recorder.packets} packets")
            self.recorder = None
            self.rec_btn.setText("Start recording…")
            self.rec_info.setText("")

    # ------------------------------------------------------------ misc
    def log(self, text: str):
        self.log_view.appendPlainText(time.strftime("%H:%M:%S ") + text)

    def keyPressEvent(self, e):
        if e.key() == Qt.Key_Q:
            self.close()
        elif e.key() == Qt.Key_C:
            self.toggle_serial()
        elif e.key() == Qt.Key_Space:
            self.toggle_streaming()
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
            qdarktheme.setup_theme("dark")               # pyqtdarktheme >= 2.0
            return
        except AttributeError:
            try:
                app.setStyleSheet(qdarktheme.load_stylesheet("dark"))  # pyqtdarktheme 1.x
                return
            except Exception:
                pass
    app.setStyle("Fusion")                               # built-in fallback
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
