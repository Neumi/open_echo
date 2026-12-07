#!/usr/bin/env python3
"""
Open Echo Doppler -- PC side for open_echo_doppler/open_echo_doppler.ino

The firmware timestamps every rising edge of the TUSS4470 zero-cross output
(OUT3) with a 16 MHz clock and sends the list after each ping. This program
turns those edges into echoes and measures how each echo's carrier differs
from the transmitted one:

  * Frequency Doppler (one ping): a straight-line fit of edge time vs. cycle
    number gives the received period. v = c * (f_rx - f_tx) / (f_rx + f_tx).
    Absolute, but noisy for slow targets.
  * Phase tracking (pulse-pair, ping to ping): the transmit phase is locked to
    the same clock, so the echo's carrier phase moves by 1 cycle for every
    half wavelength the target moves. Much finer; unwrapped with the previous
    estimate. Gives velocity and displacement.

Positive velocity = target coming closer (higher received frequency).

Run:   python open_echo_doppler.py
Keys:  Space = start/stop   T = tare (zero)   Q = quit
"""
import csv
import os
import queue
import struct
import sys
import time
from collections import deque
from dataclasses import dataclass, field
from typing import List, Optional

import numpy as np
import pyqtgraph as pg
import serial
import serial.tools.list_ports
from PyQt5 import QtCore, QtGui, QtWidgets
from PyQt5.QtCore import Qt, QThread, pyqtSignal

try:
    import qdarktheme
except ImportError:
    qdarktheme = None

# =============================================================================
# Protocol -- mirror of open_echo_doppler.ino
# =============================================================================
F_CPU = 16_000_000
SYNC = b"\xaa\x55"
PROTO_DOPPLER = 0xD2
PKT_SETTINGS, PKT_TEXT, PKT_REG, PKT_DOPPLER = 0x02, 0x03, 0x04, 0x05
CMD_GET_SETTINGS, CMD_SET_PARAM, CMD_SAVE, CMD_DEFAULTS = 0x10, 0x11, 0x12, 0x13
CMD_PING_ONCE, CMD_TUSS_WRITE, CMD_TUSS_READ = 0x14, 0x15, 0x16

PARAM_IDS = {
    "drive_freq": 0, "burst_cycles": 1, "listen_us": 2, "capture_us": 3, "interval_ms": 4,
    "echo_threshold": 5, "zc_config": 6, "bpf_reg": 7, "lna_gain": 8, "vdrv_reg": 9, "streaming": 10,
}
SETTINGS_STRUCT = struct.Struct("<BIHHHBBBBBBB")
SETTINGS_FIELDS = ("proto", "drive_freq", "listen_us", "capture_us", "interval_ms", "burst_cycles",
                   "echo_threshold", "zc_config", "bpf_reg", "lna_gain", "vdrv_reg", "streaming")
PING_HEADER = struct.Struct("<HIHBBH")       # seq, t_start, half_period, burst_cycles, flags, n_edges
EPOCH_MARKS = struct.Struct("<15H")   # first edge index of each later Timer1 epoch
EDGE_DTYPE = np.dtype([("lo", "<u2"), ("env", "u1")])
FLAG_FULL, FLAG_RESYNC = 0x01, 0x02
MAX_EDGES = 450
MAX_PAYLOAD = PING_HEADER.size + EPOCH_MARKS.size + 3 * MAX_EDGES


def xor8(data: bytes) -> int:
    return int(np.bitwise_xor.reduce(np.frombuffer(data, dtype=np.uint8))) if data else 0


def build_packet(ptype: int, payload: bytes = b"") -> bytes:
    body = bytes([ptype]) + struct.pack("<H", len(payload)) + payload
    return SYNC + body + bytes([xor8(body)])


class PacketParser:
    """Incremental parser; resyncs by itself after noise or a reset."""

    TYPES = {PKT_SETTINGS, PKT_TEXT, PKT_REG, PKT_DOPPLER}

    def __init__(self):
        self.buf = bytearray()
        self.ok = 0
        self.bad = 0

    def feed(self, data: bytes):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(SYNC)
            if i < 0:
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
            if ptype not in self.TYPES or plen > MAX_PAYLOAD:
                del self.buf[:1]
                self.bad += 1
                continue
            total = 6 + plen
            if len(self.buf) < total:
                break
            if xor8(bytes(self.buf[2:total - 1])) != self.buf[total - 1]:
                del self.buf[:1]
                self.bad += 1
                continue
            payload = bytes(self.buf[5:total - 1])
            del self.buf[:total]
            self.ok += 1
            out.append((ptype, payload))
        return out


def decode_settings(payload: bytes) -> Optional[dict]:
    if len(payload) != SETTINGS_STRUCT.size:
        return None
    return dict(zip(SETTINGS_FIELDS, SETTINGS_STRUCT.unpack(payload)))


@dataclass
class Ping:
    seq: int
    t_start: int          # device clock (ticks, 32 bit) of the first IO2 edge
    half: int             # ticks per IO2 half-wave
    cycles: int
    flags: int
    t: np.ndarray         # edge times, ticks after t_start (float)
    amp: np.ndarray       # envelope (A0, ADC counts 0..255) at each edge

    @property
    def f_tx(self) -> float:
        return F_CPU / (2 * self.half)

    @property
    def T_tx(self) -> float:
        return 2.0 * self.half


def decode_ping(payload: bytes) -> Optional[Ping]:
    if len(payload) < PING_HEADER.size + EPOCH_MARKS.size:
        return None
    seq, t_start, half, cycles, flags, n = PING_HEADER.unpack_from(payload)
    if len(payload) != PING_HEADER.size + EPOCH_MARKS.size + 3 * n or half == 0:
        return None
    marks = np.array(EPOCH_MARKS.unpack_from(payload, PING_HEADER.size))
    rec = np.frombuffer(payload, dtype=EDGE_DTYPE, count=n, offset=PING_HEADER.size + EPOCH_MARKS.size)
    epoch_rel = np.searchsorted(marks, np.arange(n), side="right")   # overflows since t_start's epoch
    hi = (t_start >> 16) + epoch_rel.astype(np.int64)
    t_abs = (hi << 16) + rec["lo"].astype(np.int64)
    return Ping(seq, t_start, half, cycles, flags, (t_abs - t_start).astype(np.float64),
                rec["env"].astype(np.float64))


# =============================================================================
# Analysis (pure numpy, no Qt)
# =============================================================================
MIN_FIT_EDGES = 6
NOISE_RMS_TICKS = 16      # > 1 us timing scatter: not a clean carrier, i.e. noise
ENV_VOLTS = 5.0 / 256     # ADC counts -> volts (AVcc reference)


@dataclass
class Fit:
    period: float         # ticks
    sigma: float          # ticks, standard error of the period
    tau: float            # fitted edge time near the middle of the echo (ticks after t_start)
    used: int
    rms: float            # timing residual, ticks


def fit_carrier(t: np.ndarray, T_nominal: float) -> Optional[Fit]:
    """Robust straight-line fit  t_i = a + T * n_i  (n_i = cycle number, gaps allowed)."""
    if len(t) < MIN_FIT_EDGES:
        return None
    d = np.diff(t)
    one = np.abs(d / T_nominal - 1) < 0.25
    T0 = float(np.median(d[one])) if one.sum() >= 3 else T_nominal
    n = np.concatenate(([0.0], np.cumsum(np.maximum(1.0, np.rint(d / T0)))))
    w = np.ones(len(t), bool)
    a = T = 0.0
    for _ in range(4):
        A = np.column_stack((np.ones(w.sum()), n[w]))
        (a, T), *_ = np.linalg.lstsq(A, t[w], rcond=None)
        r = t - (a + T * n)
        s = 1.4826 * float(np.median(np.abs(r[w])))
        new_w = np.abs(r) <= max(4.0 * s, 3.0)          # >= 3 ticks: don't over-trim
        if new_w.sum() < MIN_FIT_EDGES or (new_w == w).all():
            break
        w = new_w
    r = t[w] - (a + T * n[w])
    k = int(w.sum())
    if k < MIN_FIT_EDGES:
        return None
    rms = float(np.sqrt(np.sum(r * r) / max(1, k - 2)))
    spread = float(np.sum((n[w] - n[w].mean()) ** 2))
    sigma = max(rms, 0.5) / np.sqrt(spread) if spread > 0 else float("inf")
    nc = float(np.rint(n[w].mean()))
    return Fit(float(T), float(sigma), float(a + T * nc), k, rms)


@dataclass
class Echo:
    t0: float             # first edge (ticks after t_start)
    t1: float             # last edge
    edges: np.ndarray     # indices into the ping's edge arrays
    amp: float            # mean envelope, ADC counts 0..255
    ringdown: bool
    peak: float = 0.0     # highest envelope value (log-amp, so this is the echo level)
    noise: bool = False   # edges don't form a clean carrier
    fit: Optional[Fit] = None
    f_rx: Optional[float] = None
    v: Optional[float] = None       # m/s, + = approaching
    v_sigma: Optional[float] = None
    r0: float = 0.0                 # range of the leading edge, m
    r1: float = 0.0

    @property
    def strength(self) -> float:
        # VOUT is logarithmic: the peak is the echo level (about 0.6 dB per count in
        # practice); length only breaks ties
        return self.peak + 0.1 * len(self.edges)


@dataclass
class Analysis:
    ping: Ping
    echoes: List[Echo] = field(default_factory=list)
    target: Optional[Echo] = None
    ringdown: Optional[Echo] = None

    @property
    def noisy(self) -> bool:
        return any(e.noise for e in self.echoes) or bool(self.ping.flags & FLAG_FULL)


def analyze(ping: Ping, c: float, blind_m: float = 0.0, gate=None, min_cycles: int = 10,
            trim: int = 1, max_gap: float = 3.5, prefer_r: Optional[float] = None,
            plateau_v: float = 0.08) -> Analysis:
    """Split the edges into echoes, fit each echo's carrier and pick the target.

    The carrier is fitted only on the echo's plateau (envelope within plateau_v of
    its peak): in the weak rising and decaying parts the comparator fires later
    because of its hysteresis, which would bend the fit and fake a Doppler shift.

    prefer_r: range of the echo tracked so far. It stays the target unless another
    echo is clearly (about 6 dB) stronger, so the target doesn't hop between two
    similar echoes."""
    window = plateau_v / ENV_VOLTS
    res = Analysis(ping)
    t = ping.t
    if len(t) == 0:
        return res
    T = ping.T_tx
    # comparator chatter: ignore an edge less than half a period after the last one kept
    keep = np.zeros(len(t), bool)
    last = -1e18
    for i, ti in enumerate(t):
        if ti - last > 0.5 * T:
            keep[i] = True
            last = ti
    idx = np.nonzero(keep)[0]
    if len(idx) == 0:
        return res
    breaks = np.nonzero(np.diff(t[idx]) > max_gap * T)[0] + 1
    burst_end = 2 * ping.half * (ping.cycles + 1)
    to_m = c / (2.0 * F_CPU)
    max_len = 3 * ping.cycles + 40          # an echo can't be much longer than the burst + ringing
    for seg in np.split(idx, breaks):
        ts = t[seg]
        env = ping.amp[seg]
        e = Echo(float(ts[0]), float(ts[-1]), seg, float(env.mean()),
                 ringdown=ts[0] < burst_end + 3 * T, peak=float(env.max()))
        e.r0, e.r1 = e.t0 * to_m, e.t1 * to_m
        if e.ringdown:
            inner = ts
        else:
            top = np.nonzero(env >= e.peak - window)[0]          # plateau: first..last strong edge
            inner = ts[top[0]:top[-1] + 1] if len(top) else ts
            if len(inner) < 2 * MIN_FIT_EDGES:
                inner = ts
            if len(inner) > 2 * trim + MIN_FIT_EDGES:
                inner = inner[trim:len(inner) - trim]
        e.fit = fit_carrier(inner, T)
        if e.fit is not None:
            e.f_rx = F_CPU / e.fit.period
            f_tx = ping.f_tx
            e.v = c * (e.f_rx - f_tx) / (e.f_rx + f_tx)
            e.v_sigma = c / (2 * f_tx) * (F_CPU * e.fit.sigma / e.fit.period ** 2)
        if not e.ringdown and len(ts) >= MIN_FIT_EDGES:
            e.noise = e.fit is None or e.fit.rms > NOISE_RMS_TICKS or len(ts) > max_len
        res.echoes.append(e)
        if e.ringdown and res.ringdown is None:
            res.ringdown = e
    cands = [e for e in res.echoes
             if not e.ringdown and not e.noise and e.fit is not None and len(e.edges) >= min_cycles
             and e.r0 >= blind_m and (gate is None or gate[0] <= e.r0 <= gate[1])]
    if cands:
        best = max(cands, key=lambda e: e.strength)
        if prefer_r is not None:
            near = [e for e in cands if abs(e.r0 - prefer_r) < max(0.03, 6 * c / ping.f_tx)]
            if near:
                sticky = max(near, key=lambda e: e.strength)
                if sticky.strength >= best.strength - 10:
                    best = sticky
        res.target = best
    return res


def wrap(x: float, period: float) -> float:
    return (x + period / 2) % period - period / 2


def envelope_trace(ping: Ping, echo: Echo):
    """Echo envelope resampled to one value per carrier cycle on the ping's own grid.

    Returns (k0, trace): trace[i] is the envelope (ADC counts) at time (k0 + i) * T
    after t_start."""
    T = ping.T_tx
    t = ping.t[echo.edges]
    e = ping.amp[echo.edges]
    k0 = int(np.floor(t[0] / T))
    k1 = int(np.ceil(t[-1] / T))
    return k0, np.interp(np.arange(k0, k1 + 1) * T, t, e)


def _below_peak(x: np.ndarray, depth: float) -> np.ndarray:
    """Envelope relative to its own peak, clipped `depth` counts below it.

    VOUT is logarithmic, so fading shifts the whole trace up or down, and the echo
    threshold then cuts it at a different place. Measured from the peak and cut at
    a fixed depth, the shape no longer depends on the echo strength."""
    peak = float(np.median(np.sort(x)[-5:]))           # robust against one noisy sample
    return np.clip(x - peak + depth, 0.0, None)


def envelope_shift(prev, cur, max_lag: int):
    """Cross-correlate two envelope traces. Returns (delay change in cycles, match 0..1).

    A positive shift means the echo arrived later than in the previous ping."""
    (ka, a), (kb, b) = prev, cur
    if len(a) < 3 or len(b) < 3:
        return None, 0.0
    depth = 0.9 * min(np.ptp(a), np.ptp(b))
    if depth <= 2:
        return None, 0.0
    a, b = _below_peak(a, depth), _below_peak(b, depth)
    xc = np.correlate(b, a, mode="full")                  # xc[i]: b[n + lag] * a[n], lag = i - (len(a) - 1)
    lags = np.arange(-(len(a) - 1), len(b)) + (kb - ka)   # lag in absolute cycles
    ok = np.abs(lags) <= max_lag
    if not ok.any():
        return None, 0.0
    xc = np.where(ok, xc, -np.inf)
    i = int(np.argmax(xc))
    frac = 0.0
    if 0 < i < len(xc) - 1 and np.isfinite(xc[i - 1]) and np.isfinite(xc[i + 1]):
        y0, y1, y2 = xc[i - 1], xc[i], xc[i + 1]
        den = y0 - 2 * y1 + y2
        if den < 0:
            frac = float(np.clip(0.5 * (y0 - y2) / den, -0.5, 0.5))   # parabolic peak
    match = float(xc[i] / np.sqrt(np.dot(a, a) * np.dot(b, b)))
    return float(lags[i] + frac), match


class EchoTracker:
    """Follows the target from ping to ping and measures how far it moved.

    Per ping pair:
      1. the carrier phase gives the delay change to a few nanoseconds, but only
         modulo one carrier period;
      2. the change predicted from the previous velocity (very accurate while
         the motion is smooth) and the envelope cross-correlation (unambiguous,
         but only good to ~0.1-0.3 cycle depending on echo strength) are
         combined, weighted by how well each has matched recently;
      3. if they disagree by more than 1.5 cycles (and 5 sigma) and the envelope
         match is clean, the motion changed suddenly and the envelope wins;
      4. the phase is unwrapped around that reference.
    The accumulated delay gives a range that is as steady as the phase; it is
    pulled slowly towards the coarse envelope-centre range so it can't drift.
    """

    MIN_MATCH = 0.8       # envelope correlation needed to trust it for unwrapping
    ANCHOR = 0.005        # pull towards the coarse range per ping (~10 s at 20 pings/s)
    OVERRIDE_MIN = 1.5    # cycles: envelope overrides the prediction beyond this ...
    OVERRIDE_SIGMA = 5.0  # ... and beyond this many combined sigmas
    OVERRIDE_MATCH = 0.95 # ... but only with a clean envelope match (a fade can clip the echo's front)

    def __init__(self, use_envelope: bool = True):
        self.use_envelope = use_envelope
        self.reset()

    def reset(self):
        self.prev = None
        self.v = None          # last velocity (m/s, + = approaching)
        self.sigma = None      # its uncertainty (m/s)
        self.disp = 0.0        # m, + = moved closer since reset
        self.tau = None        # tracked echo delay, ticks
        self.match = None      # last envelope match 0..1
        self.locked_by = None  # what the phase was unwrapped with
        self.last_r0 = None
        self.var_p = 0.3 ** 2  # recent squared error of the velocity prediction, cycles^2
        self.var_e = 0.3 ** 2  # recent squared error of the envelope estimate, cycles^2

    def range_m(self, c: float) -> Optional[float]:
        return None if self.tau is None else c * self.tau / (2.0 * F_CPU)

    def update(self, ping: Ping, target: Optional[Echo], c: float) -> Optional[float]:
        if target is None or target.fit is None:
            self.prev = None
            self.v = None
            self.tau = None
            self.last_r0 = None
            return None
        T = ping.T_tx
        trace = envelope_trace(ping, target)
        w = _below_peak(trace[1], 0.7 * np.ptp(trace[1]))
        centre = (trace[0] + float(np.dot(np.arange(len(w)), w) / w.sum())) * T if w.sum() > 0 else target.t0
        tau_abs = centre - ping.cycles * T / 2          # ≈ start of the echo, from its centre
        sig_tau = max(target.fit.rms, 0.5) / np.sqrt(target.fit.used)
        cur = dict(t_start=ping.t_start, tau_fit=target.fit.tau, trace=trace, sig=sig_tau,
                   half=ping.half, tau_abs=tau_abs)
        prev, self.prev = self.prev, cur
        self.last_r0 = target.r0
        if prev is None or prev["half"] != ping.half:
            self.tau, self.v = tau_abs, None
            return None
        dt = ((ping.t_start - prev["t_start"]) % (1 << 32)) / F_CPU
        if not 0 < dt < 2.0:
            self.tau, self.v = tau_abs, None
            return None

        ref = None
        self.match = None
        env_ref = None
        if self.use_envelope:
            shift, self.match = envelope_shift(prev["trace"], trace, max_lag=max(6, len(trace) // 2))
            if shift is not None and self.match >= self.MIN_MATCH:
                env_ref = shift * T
        pred_ref = -2.0 * self.v * dt / c * F_CPU if self.v is not None else None
        if pred_ref is not None and env_ref is not None:
            d = (env_ref - pred_ref) / T
            if (abs(d) > max(self.OVERRIDE_MIN, self.OVERRIDE_SIGMA * np.sqrt(self.var_p + self.var_e))
                    and self.match >= self.OVERRIDE_MATCH):
                ref, self.locked_by = env_ref, "envelope"            # sudden change of motion
            else:
                wgt = self.var_p / (self.var_p + self.var_e)
                ref, self.locked_by = pred_ref + wgt * d * T, "velocity + envelope"
        elif pred_ref is not None:
            ref, self.locked_by = pred_ref, "velocity"
        elif env_ref is not None:
            ref, self.locked_by = env_ref, "envelope"
        if ref is None:
            if abs(tau_abs - prev["tau_abs"]) > 6 * T:
                self.tau, self.v = tau_abs, None             # jumped to another echo
                return None
            ref, self.locked_by = -2.0 * (target.v or 0.0) * dt / c * F_CPU, "frequency"
        dtau = ref + wrap((target.fit.tau - prev["tau_fit"]) - ref, T)
        if pred_ref is not None:
            self.var_p = float(np.clip(0.9 * self.var_p + 0.1 * ((dtau - pred_ref) / T) ** 2, 0.02 ** 2, 1.0))
        if env_ref is not None:
            self.var_e = float(np.clip(0.9 * self.var_e + 0.1 * ((dtau - env_ref) / T) ** 2, 0.05 ** 2, 1.0))
        v = -c * dtau / (2.0 * dt * F_CPU)
        self.v = v
        self.sigma = c * np.hypot(sig_tau, prev["sig"]) / (2.0 * dt * F_CPU)
        self.disp += v * dt
        self.tau = (self.tau if self.tau is not None else prev["tau_abs"]) + dtau
        self.tau += self.ANCHOR * (tau_abs - self.tau)
        return v


PhaseTracker = EchoTracker   # old name


# =============================================================================
# Device link
# =============================================================================
class SerialLink(QThread):
    ping_received = pyqtSignal(object)
    settings_received = pyqtSignal(dict)
    register_received = pyqtSignal(int, int)
    message = pyqtSignal(str)
    link_state = pyqtSignal(bool, str)

    MAX_ATTEMPTS = 3

    def __init__(self, port: str, baud: int):
        super().__init__()
        self.port, self.baud = port, baud
        self._running = True
        self._ser = None
        self._commands = queue.Queue()
        self._pending = None
        self._interval = 0.05
        self._last_ping = 0.0
        self.parser = PacketParser()

    # ---- public, thread-safe
    def send(self, ptype, payload=b"", expect_reply=True):
        self._commands.put((build_packet(ptype, payload), expect_reply))

    def request_settings(self): self.send(CMD_GET_SETTINGS)
    def set_param(self, name, value): self.send(CMD_SET_PARAM, struct.pack("<BI", PARAM_IDS[name], int(value)))
    def save_settings(self): self.send(CMD_SAVE)
    def load_defaults(self): self.send(CMD_DEFAULTS)
    def ping_once(self): self.send(CMD_PING_ONCE, expect_reply=False)
    def tuss_write(self, a, v): self.send(CMD_TUSS_WRITE, bytes([a & 0x3F, v & 0xFF]))
    def tuss_read(self, a): self.send(CMD_TUSS_READ, bytes([a & 0x3F]))

    def stop(self):
        self._running = False
        self.wait(3000)

    # ---- internals
    def _write(self, data):
        try:
            self._ser.write(data)
            return True
        except (serial.SerialException, OSError) as e:
            self.message.emit(f"Serial write failed: {e}")
            return False

    def _service_commands(self, just_pinged: bool):
        # Send right after a ping report: the device is then idle until the next
        # ping, so receiving the command can't disturb an edge timestamp.
        now = time.monotonic()
        if not just_pinged and now - self._last_ping < 0.3:
            return
        if self._pending is not None:
            pkt, sent_at, attempts = self._pending
            if now - sent_at < self._interval + 0.4:
                return
            if attempts < self.MAX_ATTEMPTS:
                self._write(pkt)
                self._pending = (pkt, now, attempts + 1)
                return
            self.message.emit("No reply from device (command dropped after retries)")
            self._pending = None
        try:
            pkt, expect = self._commands.get_nowait()
        except queue.Empty:
            return
        if self._write(pkt) and expect:
            self._pending = (pkt, now, 1)

    def _feed(self, data) -> bool:
        pinged = False
        for ptype, payload in self.parser.feed(data):
            if ptype == PKT_DOPPLER:
                p = decode_ping(payload)
                if p is not None:
                    self._last_ping = time.monotonic()
                    pinged = True
                    self.ping_received.emit(p)
                continue
            self._pending = None
            if ptype == PKT_SETTINGS:
                s = decode_settings(payload)
                if s is None or s["proto"] != PROTO_DOPPLER:
                    self.message.emit("This board doesn't run the Doppler firmware "
                                      "(flash open_echo_doppler.ino)")
                else:
                    self._interval = s["interval_ms"] / 1000
                    self.settings_received.emit(s)
            elif ptype == PKT_TEXT:
                self.message.emit("Device: " + payload.decode("ascii", "replace"))
            elif ptype == PKT_REG and len(payload) == 2:
                self.register_received.emit(payload[0], payload[1])
        return pinged

    def run(self):
        try:
            ser = serial.Serial()
            ser.port, ser.baudrate, ser.timeout = self.port, self.baud, 0.01
            ser.dtr = False            # avoid the Uno auto-reset where possible
            ser.rts = False
            ser.open()
            self._ser = ser
        except (serial.SerialException, OSError, ValueError) as e:
            self.link_state.emit(False, f"Could not open {self.port}: {e}")
            return
        self.link_state.emit(True, f"{os.path.basename(self.port)} @ {self.baud // 1000} kbaud")
        self.request_settings()
        try:
            while self._running:
                n = self._ser.in_waiting
                data = self._ser.read(n if n else 1)
                pinged = self._feed(data) if data else False
                self._service_commands(pinged)
        except (serial.SerialException, OSError):
            self.message.emit("Serial connection lost (unplugged?)")
        finally:
            self._ser.close()
            self.link_state.emit(False, "Disconnected")


LIKELY_VIDS = {0x2341, 0x2A03, 0x1A86, 0x0403, 0x10C4, 0x239A}


def list_serial_ports():
    """[(device, label, likely_arduino)], likely Arduinos first."""
    out = []
    for p in serial.tools.list_ports.comports():
        dev = p.device
        low = dev.lower()
        if dev.startswith("/dev/tty.") or "bluetooth" in low or "debug-console" in low:
            continue
        likely = p.vid in LIKELY_VIDS or any(k in low for k in ("usbserial", "usbmodem", "wchusbserial", "ttyusb", "ttyacm"))
        out.append((dev, os.path.basename(dev) + ("  (USB serial)" if likely else ""), likely))
    out.sort(key=lambda t: (not t[2], t[0]))
    return out


# =============================================================================
# UI helpers
# =============================================================================
SOUND_PRESETS = [("Fresh water", 1481.0), ("Sea water", 1500.0), ("Air (20 °C)", 343.0)]
BPF_PRESETS = [(0x00, "40 kHz"), (0x09, "68 kHz"), (0x10, "100 kHz")]
BPF_FREQ = {0x00: 40000, 0x09: 68000, 0x10: 100000}
LNA_GAINS = [(1, "10 V/V"), (3, "12.5 V/V"), (0, "15 V/V"), (2, "20 V/V")]
ECHO_THRESHOLDS = [(0x10 | lvl, f"{0.4 + 0.04 * lvl:.2f} V") for lvl in range(16)] + [(0x00, "Off")]
ZC_HYST = [(i, f"{30 + 50 * i} mV") for i in range(8)]
APPROACH = np.array([255, 90, 60], float)
RECEDE = np.array([60, 150, 255], float)
NEUTRAL = np.array([205, 205, 205], float)


def combo(options, data=None):
    w = QtWidgets.QComboBox()
    w.setSizeAdjustPolicy(QtWidgets.QComboBox.AdjustToMinimumContentsLengthWithIcon)
    w.setMinimumContentsLength(7)
    for v, label in options:
        w.addItem(label, v)
    if data is not None:
        w.setCurrentIndex(max(0, w.findData(data)))
    return w


def spin(lo, hi, value, step=1, suffix=""):
    w = QtWidgets.QSpinBox()
    w.setRange(lo, hi)
    w.setSingleStep(step)
    w.setValue(value)
    w.setSuffix(suffix)
    w.setKeyboardTracking(False)
    return w


def dspin(lo, hi, value, step, decimals, suffix=""):
    w = QtWidgets.QDoubleSpinBox()
    w.setRange(lo, hi)
    w.setDecimals(decimals)
    w.setSingleStep(step)
    w.setValue(value)
    w.setSuffix(suffix)
    w.setKeyboardTracking(False)
    return w


def hint_label():
    lab = QtWidgets.QLabel()
    lab.setWordWrap(True)
    lab.setStyleSheet("color: #9aa; font-size: 11px;")
    return lab


def fmt_v(v: Optional[float]) -> str:
    if v is None:
        return "—"
    if abs(v) < 0.1:
        return f"{v * 1000:+.1f} mm/s"
    return f"{v:+.3f} m/s"


# =============================================================================
# Main window
# =============================================================================
class MainWindow(QtWidgets.QMainWindow):
    HISTORY = 400          # pings in the range-Doppler waterfall
    RANGE_BINS = 300

    def __init__(self):
        super().__init__()
        self.setWindowTitle("Open Echo Doppler")
        self.resize(1280, 820)
        self.qs = QtCore.QSettings("OpenEcho", "Doppler")
        self.link: Optional[SerialLink] = None
        self.device: Optional[dict] = None
        self.manual_disconnect = False
        self.retry_after = 0.0
        self.tracker = EchoTracker()
        self.last: Optional[Analysis] = None
        self.dev_time = 0.0
        self.prev_t_start = None
        self.prev_seq = None
        self.dropped = 0
        self.v_offset = 0.0
        self.v_smooth = None
        self.log_rows = deque(maxlen=200_000)
        self.series = deque(maxlen=20_000)    # (time, v_freq, v_phase, disp, range)
        self.rate = deque(maxlen=30)
        self.wf = np.zeros((self.HISTORY, self.RANGE_BINS, 4), np.uint8)
        self.wf_max_range = None

        self._build_ui()
        self._load_prefs()
        self.apply_timer = QtCore.QTimer(self, singleShot=True, interval=300, timeout=self.apply_changes)
        self.port_timer = QtCore.QTimer(self, interval=1500, timeout=self._poll_ports)
        self.port_timer.start()
        self.plot_timer = QtCore.QTimer(self, interval=100, timeout=self._update_plots)
        self.plot_timer.start()
        self._poll_ports()
        self._update_hints()

    # ------------------------------------------------------------------ UI
    def _build_ui(self):
        central = QtWidgets.QWidget()
        self.setCentralWidget(central)
        root = QtWidgets.QVBoxLayout(central)
        root.setContentsMargins(8, 8, 8, 4)

        # connection bar
        bar = QtWidgets.QHBoxLayout()
        self.dot = QtWidgets.QLabel("●")
        self.port_combo = QtWidgets.QComboBox()
        self.port_combo.setMinimumWidth(200)
        self.connect_btn = QtWidgets.QPushButton("Connect")
        self.connect_btn.clicked.connect(self.toggle_connection)
        self.start_btn = QtWidgets.QPushButton("■ Stop")
        self.start_btn.clicked.connect(self.toggle_streaming)
        self.tare_btn = QtWidgets.QPushButton("Tare (zero)")
        self.tare_btn.setToolTip("Treat the current target as standing still: removes the frequency offset "
                                 "and resets the displacement (T)")
        self.tare_btn.clicked.connect(self.tare)
        self.csv_btn = QtWidgets.QPushButton("Save CSV…")
        self.csv_btn.clicked.connect(self.save_csv)
        for w in (self.dot, self.port_combo, self.connect_btn):
            bar.addWidget(w)
        bar.addStretch(1)
        for w in (self.start_btn, self.tare_btn, self.csv_btn):
            bar.addWidget(w)
        root.addLayout(bar)

        # readouts
        rd = QtWidgets.QHBoxLayout()
        self.v_label = QtWidgets.QLabel("—")
        self.v_label.setStyleSheet("font-size: 40px; font-weight: 600;")
        self.v_label.setMinimumWidth(330)
        self.dir_label = QtWidgets.QLabel("")
        self.dir_label.setStyleSheet("font-size: 15px;")
        left = QtWidgets.QVBoxLayout()
        left.addWidget(self.v_label)
        left.addWidget(self.dir_label)
        rd.addLayout(left)
        grid = QtWidgets.QGridLayout()
        grid.setHorizontalSpacing(18)
        self.ro = {}
        names = [("shift", "Doppler shift"), ("rx", "Received"), ("tx", "Transmitted"), ("range", "Range"),
                 ("vf", "Velocity (frequency)"), ("disp", "Displacement"), ("res", "Transducer rings at"),
                 ("echo", "Echo")]
        for i, (k, title) in enumerate(names):
            t = QtWidgets.QLabel(title)
            t.setStyleSheet("color: #9aa; font-size: 11px;")
            v = QtWidgets.QLabel("—")
            v.setStyleSheet("font-size: 15px;")
            grid.addWidget(t, 0 if i < 4 else 2, i % 4)
            grid.addWidget(v, 1 if i < 4 else 3, i % 4)
            self.ro[k] = v
        rd.addLayout(grid, 1)
        root.addLayout(rd)

        # plots + settings
        split = QtWidgets.QSplitter(Qt.Horizontal)
        root.addWidget(split, 1)
        plots = QtWidgets.QSplitter(Qt.Vertical)
        split.addWidget(plots)

        self.glw = pg.GraphicsLayoutWidget()
        self.vel_plot = self.glw.addPlot(row=0, col=0)
        self.vel_plot.setLabel("left", "Velocity", units="m/s")
        self.vel_plot.showGrid(x=True, y=True, alpha=0.25)
        self.vel_plot.addLegend(offset=(10, 5))
        self.vel_plot.addLine(y=0, pen=pg.mkPen("#666"))
        self.vf_curve = self.vel_plot.plot([], [], pen=None, symbol="o", symbolSize=4,
                                           symbolBrush=(150, 150, 150, 160), symbolPen=None, name="frequency")
        self.vp_curve = self.vel_plot.plot([], [], pen=pg.mkPen((0, 200, 160), width=2), name="phase")
        self.disp_plot = self.glw.addPlot(row=1, col=0)
        self.disp_plot.setLabel("left", "Displacement", units="m")
        self.disp_plot.setLabel("bottom", "Time", units="s")
        self.disp_plot.showGrid(x=True, y=True, alpha=0.25)
        self.disp_plot.setXLink(self.vel_plot)
        self.disp_curve = self.disp_plot.plot([], [], pen=pg.mkPen((240, 180, 60), width=2))
        plots.addWidget(self.glw)

        self.glw2 = pg.GraphicsLayoutWidget()
        self.wf_plot = self.glw2.addPlot(row=0, col=0)
        self.wf_plot.setLabel("left", "Range", units="m")
        self.wf_plot.setLabel("bottom", "Pings")
        self.wf_plot.invertY(True)
        self.wf_img = pg.ImageItem()
        self.wf_plot.addItem(self.wf_img)
        self.wf_plot.setTitle("Echoes: red = coming closer, blue = moving away, grey = still / ring-down",
                              size="9pt")
        self.prof_plot = self.glw2.addPlot(row=0, col=1)
        self.prof_plot.setLabel("bottom", "Envelope", units="V")
        self.prof_plot.setYLink(self.wf_plot)
        self.prof_plot.invertY(True)
        self.prof_plot.hideAxis("left")
        self.prof_plot.setXRange(0, 3)
        self.thr_line = pg.InfiniteLine(angle=90, pen=pg.mkPen((230, 160, 40), width=1, style=Qt.DashLine),
                                        label="threshold", labelOpts={"position": 0.95, "color": (230, 160, 40)})
        self.prof_plot.addItem(self.thr_line)
        self.prof_plot.setMouseEnabled(x=False)
        self.prof_scatter = pg.ScatterPlotItem(size=4, pen=None)
        self.prof_plot.addItem(self.prof_scatter)
        self.target_line = pg.InfiniteLine(angle=0, pen=pg.mkPen((0, 200, 160), width=1, style=Qt.DashLine))
        self.prof_plot.addItem(self.target_line)
        self.blind_line = pg.InfiniteLine(angle=0, pen=pg.mkPen("#888", style=Qt.DotLine))
        self.wf_plot.addItem(self.blind_line)
        self.glw2.ci.layout.setColumnStretchFactor(0, 4)
        self.glw2.ci.layout.setColumnStretchFactor(1, 1)
        plots.addWidget(self.glw2)
        plots.setSizes([420, 330])

        split.addWidget(self._build_settings())
        split.setStretchFactor(0, 1)
        split.setSizes([900, 360])

        self.status = QtWidgets.QLabel("")
        self.statusBar().addWidget(self.status, 1)
        self.warn_label = QtWidgets.QLabel("")
        self.warn_label.setStyleSheet("color: #ff9050;")
        self.statusBar().addPermanentWidget(self.warn_label)
        self.rate_label = QtWidgets.QLabel("")
        self.statusBar().addPermanentWidget(self.rate_label)

        for key, fn in (("Space", self.toggle_streaming), ("T", self.tare), ("Q", self.close)):
            QtWidgets.QShortcut(QtGui.QKeySequence(key), self, fn)
        self._set_dot("off")

    def _build_settings(self):
        scroll = QtWidgets.QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarAlwaysOff)
        scroll.setMinimumWidth(340)
        inner = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(inner)
        scroll.setWidget(inner)
        self.hints = {}
        self.dev_widgets = {}   # device params (sent to the firmware)

        def group(title):
            box = QtWidgets.QGroupBox(title)
            form = QtWidgets.QFormLayout(box)
            form.setFieldGrowthPolicy(QtWidgets.QFormLayout.AllNonFixedFieldsGrow)
            lay.addWidget(box)
            h = hint_label()
            self.hints[title] = h
            return form, h

        # medium
        f, h = group("Medium")
        self.sound = dspin(200, 2000, 1481, 1, 0, " m/s")
        self.sound_preset = combo([])
        self.sound_preset.addItem("Custom", None)
        for name, v in SOUND_PRESETS:
            self.sound_preset.addItem(name, v)
        self.sound_preset.activated.connect(
            lambda: self.sound_preset.currentData() and self.sound.setValue(self.sound_preset.currentData()))
        self.sound.valueChanged.connect(self._on_sound)
        f.addRow("Speed of sound", self.sound)
        f.addRow("Preset", self.sound_preset)
        f.addRow(h)

        # transmit
        f, h = group("Transmit")
        self.dev_widgets["drive_freq"] = spin(20000, 100000, 40000, 100, " Hz")
        self.dev_widgets["burst_cycles"] = spin(1, 63, 32)
        self.dev_widgets["interval_ms"] = spin(10, 5000, 50, 5, " ms")
        f.addRow("Frequency", self.dev_widgets["drive_freq"])
        f.addRow("Cycles per ping", self.dev_widgets["burst_cycles"])
        f.addRow("Ping interval", self.dev_widgets["interval_ms"])
        f.addRow(h)

        # listen
        f, h = group("Listen")
        self.dev_widgets["listen_us"] = spin(1000, 60000, 20000, 1000, " µs")
        self.dev_widgets["capture_us"] = spin(0, 59000, 0, 100, " µs")
        f.addRow("Listen time", self.dev_widgets["listen_us"])
        f.addRow("Ignore first", self.dev_widgets["capture_us"])
        f.addRow(h)

        # receiver
        f, h = group("Receiver (TUSS4470)")
        self.dev_widgets["echo_threshold"] = combo(ECHO_THRESHOLDS, 0x18)
        self.zc_hyst = combo(ZC_HYST, 1)
        self.zc_gate = QtWidgets.QCheckBox("Zero-cross only during echoes")
        self.zc_gate.setChecked(True)
        self.zc_in = combo([(0, "INP − VCM"), (1, "INP − INN")], 0)
        self.zc_stage = spin(0, 3, 2)
        self.zc_stage.setToolTip("ZC_CMP_STG_SEL: which amplifier stage the comparator listens to. "
                                 "2 is the power-on default; the datasheet does not describe the options.")
        self.dev_widgets["lna_gain"] = combo(LNA_GAINS, 2)
        self.dev_widgets["bpf_reg"] = combo(BPF_PRESETS, 0x00)
        self.dev_widgets["vdrv_reg"] = spin(0, 255, 0x0F)
        self.dev_widgets["vdrv_reg"].setDisplayIntegerBase(16)
        self.dev_widgets["vdrv_reg"].setPrefix("0x")
        f.addRow("Echo threshold", self.dev_widgets["echo_threshold"])
        f.addRow("ZC hysteresis", self.zc_hyst)
        f.addRow(self.zc_gate)
        f.addRow("ZC input", self.zc_in)
        f.addRow("ZC stage", self.zc_stage)
        f.addRow("LNA gain", self.dev_widgets["lna_gain"])
        f.addRow("Band-pass filter", self.dev_widgets["bpf_reg"])
        f.addRow("VDRV (raw)", self.dev_widgets["vdrv_reg"])
        f.addRow(h)

        # analysis
        f, h = group("Analysis")
        self.blind = dspin(0, 50, 0.3, 0.05, 2, " m")
        self.gate_on = QtWidgets.QCheckBox("Limit range to")
        self.gate_min = dspin(0, 50, 0.5, 0.05, 2, " m")
        self.gate_max = dspin(0, 50, 5.0, 0.05, 2, " m")
        gl = QtWidgets.QHBoxLayout()
        gl.addWidget(self.gate_min)
        gl.addWidget(QtWidgets.QLabel("and"))
        gl.addWidget(self.gate_max)
        self.min_cycles = spin(6, 63, 10)
        self.plateau = dspin(0.02, 2.0, 0.08, 0.01, 2, " V")
        self.plateau.setToolTip("Fit the carrier only where the envelope is within this much of its peak. "
                                "In the weaker parts the comparator fires later (hysteresis), which fakes "
                                "a Doppler shift.")
        self.trim = spin(0, 10, 1)
        self.trim.setToolTip("Additionally leave out this many cycles at both ends of the plateau.")
        self.smooth = combo([(1, "Off"), (3, "3 pings"), (5, "5 pings"), (10, "10 pings"), (25, "25 pings")], 5)
        self.vscale = combo([(0.02, "± 2 cm/s"), (0.1, "± 10 cm/s"), (0.5, "± 0.5 m/s"), (2.0, "± 2 m/s")], 0.1)
        self.window_s = combo([(10, "10 s"), (30, "30 s"), (120, "2 min")], 30)
        f.addRow("Blind zone", self.blind)
        f.addRow(self.gate_on)
        f.addRow(gl)
        f.addRow("Min. cycles", self.min_cycles)
        f.addRow("Fit plateau within", self.plateau)
        f.addRow("Skip edge cycles", self.trim)
        f.addRow("Smoothing", self.smooth)
        f.addRow("Echo colors", self.vscale)
        f.addRow("Plot length", self.window_s)
        f.addRow(h)

        # device
        f, h = group("Device")
        self.auto_connect = QtWidgets.QCheckBox("Connect automatically")
        self.auto_connect.setChecked(True)
        self.baud = combo([])
        self.baud.addItems(["1000000", "500000", "250000", "115200"])
        bl = QtWidgets.QHBoxLayout()
        self.save_btn = QtWidgets.QPushButton("Save to device")
        self.save_btn.clicked.connect(self.save_to_device)
        self.defaults_btn = QtWidgets.QPushButton("Restore defaults")
        self.defaults_btn.clicked.connect(self.restore_defaults)
        bl.addWidget(self.save_btn)
        bl.addWidget(self.defaults_btn)
        self.log_view = QtWidgets.QPlainTextEdit()
        self.log_view.setReadOnly(True)
        self.log_view.setMaximumBlockCount(500)
        self.log_view.setFixedHeight(110)
        f.addRow(self.auto_connect)
        f.addRow("Baud", self.baud)
        f.addRow(bl)
        f.addRow(self.log_view)
        f.addRow(h)
        lay.addStretch(1)

        for w in list(self.dev_widgets.values()) + [self.zc_hyst, self.zc_in, self.zc_stage]:
            sig = w.valueChanged if isinstance(w, QtWidgets.QSpinBox) else w.currentIndexChanged
            sig.connect(self._on_edit)
        self.zc_gate.toggled.connect(self._on_edit)
        for w in (self.blind, self.gate_min, self.gate_max, self.plateau):
            w.valueChanged.connect(self._update_hints)
        for w in (self.min_cycles, self.trim):
            w.valueChanged.connect(self._update_hints)
        self.gate_on.toggled.connect(self._update_hints)
        return scroll

    # ------------------------------------------------------------------ prefs
    def _load_prefs(self):
        qs = self.qs
        self.sound.setValue(float(qs.value("sound", 1481.0)))
        self.blind.setValue(float(qs.value("blind", 0.3)))
        self.gate_on.setChecked(qs.value("gate_on", "false") == "true")
        self.gate_min.setValue(float(qs.value("gate_min", 0.5)))
        self.gate_max.setValue(float(qs.value("gate_max", 5.0)))
        self.min_cycles.setValue(int(qs.value("min_cycles", 10)))
        self.trim.setValue(int(qs.value("trim", 1)))
        self.plateau.setValue(float(qs.value("plateau", 0.08)))
        for w, key in ((self.smooth, "smooth"), (self.vscale, "vscale"), (self.window_s, "window")):
            v = qs.value(key)
            if v is not None:
                i = w.findData(type(w.currentData())(v))
                if i >= 0:
                    w.setCurrentIndex(i)
        self.auto_connect.setChecked(qs.value("auto_connect", "true") == "true")
        self.baud.setCurrentText(str(qs.value("baud", "1000000")))
        self._sync_preset()

    def _save_prefs(self):
        qs = self.qs
        for key, val in (("sound", self.sound.value()), ("blind", self.blind.value()),
                         ("gate_on", "true" if self.gate_on.isChecked() else "false"),
                         ("gate_min", self.gate_min.value()), ("gate_max", self.gate_max.value()),
                         ("min_cycles", self.min_cycles.value()), ("trim", self.trim.value()), ("plateau", self.plateau.value()),
                         ("smooth", self.smooth.currentData()), ("vscale", self.vscale.currentData()),
                         ("window", self.window_s.currentData()),
                         ("auto_connect", "true" if self.auto_connect.isChecked() else "false"),
                         ("baud", self.baud.currentText())):
            qs.setValue(key, val)
        if self.link is not None:
            qs.setValue("port", self.link.port)

    # ------------------------------------------------------------------ connection
    def _set_dot(self, state):
        color = {"off": "#777", "busy": "#e0b020", "on": "#20c060"}[state]
        self.dot.setStyleSheet(f"color: {color}; font-size: 18px;")

    def _poll_ports(self):
        ports = list_serial_ports()
        current = self.port_combo.currentData()
        devs = [p[0] for p in ports]
        if devs != [self.port_combo.itemData(i) for i in range(self.port_combo.count())]:
            self.port_combo.blockSignals(True)
            self.port_combo.clear()
            for dev, label, _ in ports:
                self.port_combo.addItem(label, dev)
            pref = current if current in devs else self.qs.value("port")
            if pref in devs:
                self.port_combo.setCurrentIndex(devs.index(pref))
            self.port_combo.blockSignals(False)
        if self.link is None and self.manual_disconnect and not any(p[2] for p in ports):
            self.manual_disconnect = False          # unplugged: auto-connect again on replug
        if (self.link is None and not self.manual_disconnect and self.auto_connect.isChecked()
                and time.monotonic() > self.retry_after):
            likely = [p for p in ports if p[2]]
            if likely:
                saved = self.qs.value("port")
                dev = next((p[0] for p in likely if p[0] == saved), likely[0][0])
                self.port_combo.setCurrentIndex(devs.index(dev))
                self._connect(dev)

    def toggle_connection(self):
        if self.link is not None:
            self.manual_disconnect = True
            self._disconnect()
        else:
            self.manual_disconnect = False
            dev = self.port_combo.currentData()
            if dev:
                self._connect(dev)

    def _connect(self, dev):
        self._set_dot("busy")
        self.status.setText(f"Connecting to {os.path.basename(dev)}…")
        link = SerialLink(dev, int(self.baud.currentText()))
        link.ping_received.connect(self._on_ping)
        link.settings_received.connect(self._on_settings)
        link.register_received.connect(lambda a, v: self.log(f"TUSS reg 0x{a:02X} = 0x{v:02X}"))
        link.message.connect(self._on_message)
        link.link_state.connect(self._on_link_state)
        self.link = link
        self.connect_btn.setText("Disconnect")
        link.start()

    def _disconnect(self):
        link, self.link = self.link, None
        if link is not None:
            link.stop()
        self.device = None
        self.connect_btn.setText("Connect")
        self._set_dot("off")

    def _on_link_state(self, ok, text):
        if ok:
            self.status.setText(text)
            self.log(text)
            self.qs.setValue("port", self.link.port if self.link else "")
        else:
            self.log(text)
            self.status.setText(text)
            if self.link is not None and self.sender() is self.link:
                self.link = None
                self.device = None
                self.connect_btn.setText("Connect")
                self._set_dot("off")
                self.retry_after = time.monotonic() + 5

    def _on_message(self, text):
        self.log(text)
        self.status.setText(text if len(text) < 70 else text[:67] + "…")

    def log(self, text):
        self.log_view.appendPlainText(time.strftime("%H:%M:%S ") + text)

    # ------------------------------------------------------------------ device settings
    def _zc_value(self) -> int:
        return (0x80 | (0x40 if self.zc_gate.isChecked() else 0) | (self.zc_in.currentData() << 5)
                | (self.zc_stage.value() << 3) | self.zc_hyst.currentData())

    def _widget_values(self) -> dict:
        vals = {}
        for name, w in self.dev_widgets.items():
            vals[name] = w.value() if isinstance(w, QtWidgets.QSpinBox) else int(w.currentData())
        vals["zc_config"] = self._zc_value()
        return vals

    def _set_widgets(self, s: dict):
        for name, w in self.dev_widgets.items():
            w.blockSignals(True)
            if isinstance(w, QtWidgets.QSpinBox):
                w.setValue(s[name])
            else:
                i = w.findData(s[name])
                if i < 0:
                    w.addItem(f"0x{s[name]:02X}", s[name])
                    i = w.count() - 1
                w.setCurrentIndex(i)
            w.blockSignals(False)
        z = s["zc_config"]
        for w, val in ((self.zc_hyst, z & 7), (self.zc_in, (z >> 5) & 1)):
            w.blockSignals(True)
            w.setCurrentIndex(w.findData(val))
            w.blockSignals(False)
        self.zc_stage.blockSignals(True)
        self.zc_stage.setValue((z >> 3) & 3)
        self.zc_stage.blockSignals(False)
        self.zc_gate.blockSignals(True)
        self.zc_gate.setChecked(bool(z & 0x40))
        self.zc_gate.blockSignals(False)

    def _on_settings(self, s: dict):
        first = self.device is None
        self.device = s
        if not self.apply_timer.isActive():
            self._set_widgets(s)
        self.start_btn.setText("■ Stop" if s["streaming"] else "▶ Start")
        if first:
            self._set_dot("on")
            self.log("Doppler firmware connected")
            if not (s["zc_config"] & 0x80):
                self.log("Note: zero-cross comparator is off on the device")
        self._update_hints()

    def _on_edit(self, *_):
        self._update_hints()
        if self.link is not None and self.device is not None:
            self.apply_timer.start()

    def apply_changes(self):
        if self.link is None or self.device is None:
            return
        vals = self._widget_values()
        order = ["listen_us", "capture_us", "drive_freq", "burst_cycles", "interval_ms", "echo_threshold",
                 "zc_config", "bpf_reg", "lna_gain", "vdrv_reg"]
        for name in order:
            if vals[name] != self.device.get(name):
                self.link.set_param(name, vals[name])

    def toggle_streaming(self):
        if self.link is None or self.device is None:
            return
        on = 0 if self.device["streaming"] else 1
        self.link.set_param("streaming", on)
        self.start_btn.setText("■ Stop" if on else "▶ Start")

    def save_to_device(self):
        if self.link is not None:
            self.apply_changes()
            self.link.save_settings()

    def restore_defaults(self):
        if self.link is not None:
            self.link.load_defaults()

    # ------------------------------------------------------------------ hints
    def _on_sound(self):
        self._sync_preset()
        self._reset_waterfall()
        self.tracker.reset()
        self._update_hints()

    def _sync_preset(self):
        i = next((k + 1 for k, (_, v) in enumerate(SOUND_PRESETS) if abs(v - self.sound.value()) < 0.5), 0)
        self.sound_preset.setCurrentIndex(i)

    def _update_hints(self, *_):
        c = self.sound.value()
        v = self._widget_values()
        half = round(F_CPU / 2 / v["drive_freq"])
        f = F_CPU / (2 * half)
        lam = c / f
        burst_s = v["burst_cycles"] / f
        self.hints["Medium"].setText(f"Wavelength {lam * 1000:.1f} mm. Phase tracking resolves a fraction of "
                                     f"this; 1 cycle of phase = {lam / 2 * 1000:.1f} mm of movement.")
        self.hints["Transmit"].setText(
            f"Actual {f:,.2f} Hz.  1 m/s ≙ {2 * f / c:,.1f} Hz shift.  "
            f"Burst {burst_s * 1000:.2f} ms → minimum range ≈ {c * burst_s / 2:.2f} m. "
            f"More cycles = sharper frequency, longer blind zone.  "
            f"{1000 / v['interval_ms']:.0f} pings/s.")
        listen = v["listen_us"] / 1e6
        warn = ""
        if v["interval_ms"] / 1000 < listen + 0.003:
            warn = "  ⚠ ping interval shorter than listen time + transfer: pings will be skipped."
        if burst_s >= listen:
            warn += "  ⚠ burst is longer than the listen time."
        self.hints["Listen"].setText(
            f"Max range {c * listen / 2:.2f} m.  'Ignore first' saves edge memory "
            f"(the transducer ring-down is then not measured).{warn}")
        rx = []
        if v["echo_threshold"] == 0 and self.zc_gate.isChecked():
            rx.append("⚠ Threshold is off, so the gated zero-cross output never switches.")
        bpf = BPF_FREQ.get(v["bpf_reg"])
        if bpf and abs(bpf - f) > 0.15 * f:
            rx.append(f"⚠ Filter is set to {bpf // 1000} kHz but you transmit {f / 1000:.1f} kHz.")
        rx.append("Lower hysteresis + higher gain = less timing error from changing echo strength.")
        self.hints["Receiver (TUSS4470)"].setText(" ".join(rx))
        self.hints["Analysis"].setText(
            "The strongest echo beyond the blind zone (and inside the range limits, if set) is the target.")
        self.hints["Device"].setText("" if self.device else "Not connected.")
        self.blind_line.setValue(self.blind.value())
        thr = v["echo_threshold"]
        if thr & 0x10:
            self.thr_line.setValue(0.4 + 0.04 * (thr & 0x0F))
            self.thr_line.show()
        else:
            self.thr_line.hide()

    # ------------------------------------------------------------------ data
    def tare(self):
        recent = [r[1] for r in list(self.series)[-20:] if r[1] is not None]
        if recent:
            self.v_offset += float(np.median(recent))
        self.tracker.disp = 0.0
        self.v_smooth = None
        self.series.clear()
        self.status.setText("Tared: current target = standing still")

    def _on_ping(self, ping: Ping):
        c = self.sound.value()
        gate = (self.gate_min.value(), self.gate_max.value()) if self.gate_on.isChecked() else None
        a = analyze(ping, c, self.blind.value(), gate, self.min_cycles.value(), self.trim.value(),
                    prefer_r=self.tracker.last_r0, plateau_v=self.plateau.value())
        if self.prev_t_start is not None:
            self.dev_time += ((ping.t_start - self.prev_t_start) % (1 << 32)) / F_CPU
        self.prev_t_start = ping.t_start
        if self.prev_seq is not None:
            self.dropped += (ping.seq - self.prev_seq - 1) % 65536
        self.prev_seq = ping.seq
        self.rate.append(time.monotonic())
        if ping.flags & FLAG_RESYNC:
            self.tracker.reset()

        v_phase = self.tracker.update(ping, a.target, c)
        tg = a.target
        v_freq = None if tg is None or tg.v is None else tg.v - self.v_offset
        disp = self.tracker.disp if v_phase is not None else None
        r_track = self.tracker.range_m(c)
        self.series.append((self.dev_time, v_freq, v_phase, disp, r_track))
        if tg is not None and tg.f_rx is not None:
            self.log_rows.append((round(self.dev_time, 6), ping.seq, round(tg.r0, 4),
                                  "" if r_track is None else round(r_track, 5), round(tg.f_rx, 3),
                                  round(ping.f_tx, 3), round(v_freq, 5),
                                  "" if v_phase is None else round(v_phase, 6),
                                  "" if disp is None else round(disp, 6), len(tg.edges)))
        best = v_phase if v_phase is not None else v_freq
        n = self.smooth.currentData()
        if best is None:
            self.v_smooth = None
        else:
            k = 2.0 / (n + 1)
            self.v_smooth = best if self.v_smooth is None or n == 1 else self.v_smooth + k * (best - self.v_smooth)
        self.last = a
        self.warn_label.setText("⚠ Noise passes the echo threshold: raise it or lower the LNA gain"
                                if a.noisy else "")
        self._paint_waterfall(a, c)
        self._update_readouts(a, v_freq, v_phase)

    def _update_readouts(self, a: Analysis, v_freq, v_phase):
        tg, ping = a.target, a.ping
        self.ro["tx"].setText(f"{ping.f_tx:,.2f} Hz")
        rd = a.ringdown
        self.ro["res"].setText(f"{rd.f_rx / 1000:.2f} kHz" if rd and rd.f_rx else "—")
        if tg is None or tg.f_rx is None:
            self.v_label.setText("—")
            self.v_label.setStyleSheet("font-size: 40px; font-weight: 600; color: #888;")
            self.dir_label.setText("no echo" if not a.echoes else "no usable echo beyond the blind zone")
            for k in ("shift", "rx", "range", "vf", "echo", "disp"):
                self.ro[k].setText("—")
            return
        v = self.v_smooth
        self.v_label.setText(fmt_v(v))
        noise = self.tracker.sigma if v_phase is not None else tg.v_sigma
        n = self.smooth.currentData()
        noise = 2 * (noise or 0) / np.sqrt(n)
        col = "#ccc" if v is None or abs(v) < noise else ("#ff6a50" if v > 0 else "#4aa0ff")
        self.v_label.setStyleSheet(f"font-size: 40px; font-weight: 600; color: {col};")
        if v is None:
            self.dir_label.setText("")
        elif col == "#ccc":
            self.dir_label.setText("standing still (within noise)")
        else:
            self.dir_label.setText("▲ coming closer" if v > 0 else "▼ moving away")
        src = "phase" if v_phase is not None else "frequency"
        self.dir_label.setText(self.dir_label.text() + f"   · from {src}")
        shift = tg.f_rx - ping.f_tx
        self.ro["shift"].setText(f"{shift:+.1f} Hz")
        self.ro["rx"].setText(f"{tg.f_rx:,.2f} Hz")
        r_track = self.tracker.range_m(self.sound.value())
        self.ro["range"].setText(f"{r_track:.4f} m" if r_track is not None and v_phase is not None
                                 else f"{tg.r0:.3f} m")
        self.ro["vf"].setText(f"{fmt_v(v_freq)}  (±{fmt_v(tg.v_sigma)[1:]})")
        lock = ""
        if v_phase is not None and self.tracker.match is not None:
            lock = f", envelope match {self.tracker.match:.2f}"
        self.ro["echo"].setText(f"{len(tg.edges)} cycles, jitter {tg.fit.rms / 16 * 1000:.0f} ns{lock}")
        self.ro["disp"].setText(f"{self.tracker.disp * 1000:+.2f} mm" if v_phase is not None else "—")

    def _reset_waterfall(self):
        self.wf[:] = 0
        self.wf_max_range = None

    def _paint_waterfall(self, a: Analysis, c: float):
        if self.device is None:
            return
        max_r = c * self.device["listen_us"] / 1e6 / 2
        if self.wf_max_range != max_r:
            self.wf[:] = 0
            self.wf_max_range = max_r
        self.wf = np.roll(self.wf, -1, axis=0)
        col = self.wf[-1]
        col[:] = (18, 18, 22, 255)
        vmax = self.vscale.currentData()
        scale = self.RANGE_BINS / max_r
        for e in a.echoes:
            b0 = int(np.clip(e.r0 * scale, 0, self.RANGE_BINS - 1))
            b1 = int(np.clip(e.r1 * scale, b0, self.RANGE_BINS - 1)) + 1
            if e.noise:
                rgb = np.array([90.0, 70.0, 70.0])
            elif e.ringdown or e.v is None:
                rgb = NEUTRAL * 0.55
            else:
                v = e.v - self.v_offset
                if e is a.target and self.tracker.v is not None:
                    v = self.tracker.v
                x = float(np.clip(v / vmax, -1, 1))
                rgb = NEUTRAL + abs(x) * ((APPROACH if x > 0 else RECEDE) - NEUTRAL)
            rgb = rgb * (0.35 + 0.65 * min(1.0, e.amp / 160))
            col[b0:b1, :3] = rgb.astype(np.uint8)

    def _update_plots(self):
        rates = self.rate
        if len(rates) > 2:
            self.rate_label.setText(f"{(len(rates) - 1) / (rates[-1] - rates[0] + 1e-9):.1f} pings/s"
                                    + (f" · {self.dropped} lost" if self.dropped else "")
                                    + (" · edge memory full" if self.last and self.last.ping.flags & FLAG_FULL else ""))
        if self.series:
            win = self.window_s.currentData()
            data = [r for r in self.series if r[0] >= self.dev_time - win]
            t = np.array([r[0] for r in data]) - self.dev_time

            def col(i):
                return np.array([np.nan if r[i] is None else r[i] for r in data], float)

            self.vf_curve.setData(t, col(1))
            self.vp_curve.setData(t, col(2), connect="finite")
            self.disp_curve.setData(t, col(3), connect="finite")
            self.vel_plot.setXRange(-win, 0, padding=0)
        if self.wf_max_range:
            self.wf_img.setImage(self.wf, autoLevels=False)
            self.wf_img.setRect(QtCore.QRectF(0, 0, self.HISTORY, self.wf_max_range))
            if not getattr(self, "_wf_ranged", False):
                self.wf_plot.setYRange(0, self.wf_max_range, padding=0)
                self.wf_plot.setXRange(0, self.HISTORY, padding=0)
                self._wf_ranged = True
        a = self.last
        if a is not None:
            c = self.sound.value()
            r = a.ping.t * c / (2 * F_CPU)
            brushes = np.full(len(r), pg.mkBrush(150, 150, 150, 160))
            for e in a.echoes:
                if e.noise:
                    brushes[e.edges] = pg.mkBrush(200, 90, 70, 140)
            if a.target is not None:
                brushes[a.target.edges] = pg.mkBrush(0, 200, 160, 220)
                self.target_line.setValue(a.target.r0)
                self.target_line.show()
            else:
                self.target_line.hide()
            self.prof_scatter.setData(a.ping.amp * ENV_VOLTS, r, brush=list(brushes))

    def save_csv(self):
        if not self.log_rows:
            self.status.setText("Nothing measured yet")
            return
        default = os.path.join(os.path.expanduser("~"), time.strftime("doppler_%Y%m%d_%H%M%S.csv"))
        path, _ = QtWidgets.QFileDialog.getSaveFileName(self, "Save measurements", default, "CSV (*.csv)")
        if path:
            self.write_csv(path)

    def write_csv(self, path):
        with open(path, "w", newline="") as fh:
            w = csv.writer(fh)
            w.writerow(["time_s", "seq", "range_m", "range_tracked_m", "f_rx_hz", "f_tx_hz", "v_freq_mps", "v_phase_mps",
                        "displacement_m", "cycles"])
            w.writerows(self.log_rows)
        self.status.setText(f"Saved {len(self.log_rows)} rows to {os.path.basename(path)}")

    def closeEvent(self, ev):
        self._save_prefs()
        self._disconnect()
        super().closeEvent(ev)


def apply_dark_theme(app):
    if qdarktheme is not None:
        try:
            qdarktheme.setup_theme("dark")
            return
        except AttributeError:
            try:
                app.setStyleSheet(qdarktheme.load_stylesheet("dark"))
                return
            except Exception:
                pass
    app.setStyle("Fusion")
    pal = QtGui.QPalette()
    for role, color in [(QtGui.QPalette.Window, (43, 43, 43)), (QtGui.QPalette.Base, (30, 30, 30)),
                        (QtGui.QPalette.AlternateBase, (43, 43, 43)), (QtGui.QPalette.Button, (60, 60, 60)),
                        (QtGui.QPalette.Highlight, (0, 170, 140))]:
        pal.setColor(role, QtGui.QColor(*color))
    for role in (QtGui.QPalette.WindowText, QtGui.QPalette.Text, QtGui.QPalette.ButtonText):
        pal.setColor(role, Qt.white)
    app.setPalette(pal)


def main():
    app = QtWidgets.QApplication(sys.argv)
    apply_dark_theme(app)
    win = MainWindow()
    win.show()
    sys.exit(app.exec_())


if __name__ == "__main__":
    main()
