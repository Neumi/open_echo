#!/usr/bin/env python3
"""
Open Echo bridge -- connects Open Echo devices to the browser interface.

The interface itself is echo_interface.html (next to this file). It also works on its own:
opened as a local file in Chrome/Edge or from GitHub Pages, talking to the board over
Web Serial. This bridge adds what a browser can't do by itself:

  * host the page, so any computer on the network can open it (http://<this-computer>:8080)
  * serial ports on THIS computer (sonar, GPS), usable from browsers on other computers
  * UDP sources: an ESP bridge, a network GPS, or another Open Echo bridge
  * forward the sonar to another computer over UDP (bridge -> bridge), commands go back the same way
  * record on this computer (.oerec, plus .oemap when a GPS is configured), also with no browser open
  * depth from the browser to chart plotters / OpenCPN as NMEA 0183 over TCP and UDP

Every device is a plain byte pipe in both directions. The bridge doesn't change the Open Echo
protocol: browsers send the same commands they would send over Web Serial, and every browser
connected to a device sees the same data (settings changes show up everywhere).

Examples
    python open_echo_bridge.py                              # host the page, pick ports in the browser
    python open_echo_bridge.py --sonar auto                 # keep the first Arduino open (auto reconnect)
    python open_echo_bridge.py --sonar auto --gps /dev/ttyACM0 --gps-baud 9600 --record
    python open_echo_bridge.py --sonar udp:5005             # ESP bridge / another bridge sends to UDP 5005
    python open_echo_bridge.py --sonar auto --forward-udp 192.168.1.20:5005   # send the sonar to another bridge

WebSocket / HTTP API (used by echo_interface.html)
    GET  /                       the interface
    GET  /api/info               bridge info: NMEA output, recording state
    GET  /api/devices            devices that can be opened
    WS   /ws?dev=<id>&baud=<n>&role=sonar|gps   binary frames = raw bytes both ways,
                                 text frames (bridge -> browser) = JSON state messages
    WS   /ws?dev=nmea            browser -> bridge: NMEA sentences for the chart plotter outputs
    POST /api/record             {"on": true|false}
    GET  /api/recordings         list of recordings; GET /recordings/<name> downloads one
"""
import argparse
import asyncio
import json
import logging
import os
import socket
import struct
import sys
import threading
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Optional

try:
    from aiohttp import WSMsgType, web
    import serial
    import serial.tools.list_ports
except ImportError as e:
    sys.exit(f"Missing package ({e.name}). Install with:  pip install -r requirements.txt")

VERSION = "1.0"
HERE = Path(__file__).resolve().parent
log = logging.getLogger("bridge")

# USB vendor ids, same lists as the interface (used for "auto" and for labels)
SONAR_VIDS = {0x2341: "Arduino", 0x2A03: "Arduino", 0x1A86: "CH340", 0x0403: "FTDI", 0x10C4: "CP210x", 0x239A: "Adafruit"}
GPS_VIDS = {0x1546: "u-blox GPS", 0x067B: "Prolific", 0x1199: "Sierra GPS", 0x091E: "Garmin"}

MAX_DATAGRAM = 1400           # stay below a typical MTU, so forwarded datagrams aren't fragmented
CLIENT_QUEUE = 1024           # chunks buffered per browser before the oldest data is dropped


# =============================================================================
# Open Echo protocol (only what recording needs) -- mirror of protocol.h
# =============================================================================
SYNC = b"\xaa\x55"
DEVICE_PACKET_TYPES = {0x01, 0x02, 0x03, 0x04}
MAX_PAYLOAD = 20000 + 10 + 1
REC_MAGIC = b"OEREC2\n\x00"      # .oerec: magic, then per packet: time f64, length u32, raw packet
MAP_MAGIC = b"OEMAP1\n\x00"      # .oemap: magic, then records: time f64, source u8, length u32, bytes
SRC_SONAR, SRC_GPS, SRC_META = 1, 2, 3


def xor8(data: bytes) -> int:
    c = 0
    for b in data:
        c ^= b
    return c


class PacketParser:
    """Incremental parser: feed byte chunks, get complete valid raw packets back (resyncs on errors)."""

    def __init__(self):
        self.buf = bytearray()

    def feed(self, data: bytes):
        self.buf += data
        out = []
        while True:
            i = self.buf.find(SYNC)
            if i < 0:
                del self.buf[:-1 if self.buf[-1:] == SYNC[:1] else len(self.buf)]
                return out
            del self.buf[:i]
            if len(self.buf) < 5:
                return out
            plen = self.buf[3] | (self.buf[4] << 8)
            if self.buf[2] not in DEVICE_PACKET_TYPES or plen > MAX_PAYLOAD:
                del self.buf[:1]
                continue
            total = 5 + plen + 1
            if len(self.buf) < total:
                return out
            if xor8(self.buf[2:total - 1]) != self.buf[total - 1]:
                del self.buf[:1]
                continue
            out.append(bytes(self.buf[:total]))
            del self.buf[:total]


# =============================================================================
# Devices
# =============================================================================
class Device:
    """A byte pipe in both directions. Opened while it has users (browsers, recorder, forwarder)
    or permanently when it was given on the command line ("pinned")."""

    kind = "device"

    def __init__(self, bridge: "Bridge", dev_id: str, label: str, role: Optional[str] = None, pinned=False):
        self.bridge = bridge
        self.id = dev_id
        self.label = label
        self.role = role            # "sonar" / "gps": fixed for pinned devices, else set by the browser
        self.pinned = pinned
        self.users = 0
        self.is_open = False
        self.desc = "Closed"
        self.data_listeners: set[Callable[[bytes], None]] = set()
        self.state_listeners: set[Callable[[bool, str], None]] = set()
        self.rx = self.tx = 0

    def info(self) -> dict:
        return {"id": self.id, "label": self.label, "kind": self.kind, "role": self.role,
                "pinned": self.pinned, "open": self.is_open, "desc": self.desc, "users": self.users}

    # ---- users ----
    async def acquire(self, **opts):
        self.users += 1
        if self.users == 1 or self.pinned:
            await self.start(**opts)

    async def release(self):
        self.users = max(0, self.users - 1)
        if not self.users and not self.pinned:
            await self.stop()

    # ---- for subclasses ----
    async def start(self, **opts):
        raise NotImplementedError

    async def stop(self):
        raise NotImplementedError

    def write(self, data: bytes) -> bool:
        raise NotImplementedError

    def _data(self, data: bytes):        # called in the event loop
        self.rx += len(data)
        self.bridge.tap(self, data)
        for cb in list(self.data_listeners):
            cb(data)

    def _state(self, is_open: bool, desc: str):
        if (is_open, desc) == (self.is_open, self.desc):
            return
        self.is_open, self.desc = is_open, desc
        log.info("%s: %s", self.label, desc)
        for cb in list(self.state_listeners):
            cb(is_open, desc)


class SerialDevice(Device):
    """A serial port, read in its own thread. Reconnects by itself while it is in use
    (unplugged Arduino, board reset). path "auto" = first port with a matching USB vendor."""

    kind = "serial"

    def __init__(self, bridge, dev_id, path: str, baud: int, role=None, pinned=False, label=None):
        super().__init__(bridge, dev_id, label or path, role, pinned)
        self.path = path
        self.baud = baud
        self._ser: Optional[serial.Serial] = None
        self._thread: Optional[threading.Thread] = None
        self._stop = threading.Event()
        self._loop: Optional[asyncio.AbstractEventLoop] = None

    def info(self):
        d = super().info()
        d["baud"] = self.baud
        d["path"] = self.path
        return d

    async def start(self, baud: Optional[int] = None, **_):
        if self._thread and self._thread.is_alive():
            if baud and baud != self.baud and self.is_open and not self.pinned:
                self._notify_msg(f"already open at {self.baud} baud (requested {baud})")
            return
        if baud and not self.pinned:
            self.baud = baud
        self._loop = asyncio.get_running_loop()
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name=f"serial {self.path}", daemon=True)
        self._thread.start()

    async def stop(self):
        self._stop.set()
        ser = self._ser
        if ser is not None:
            try:
                ser.cancel_read()
            except Exception:
                pass
        if self._thread:
            await asyncio.get_running_loop().run_in_executor(None, self._thread.join, 3)
        self._thread = None
        self._state(False, "Closed")

    def write(self, data):
        ser = self._ser
        if ser is None:
            return False
        try:
            ser.write(data)
            self.tx += len(data)
            return True
        except (serial.SerialException, OSError) as e:
            self._notify_msg(f"write failed: {e}")
            return False

    def _resolve(self) -> Optional[str]:
        if self.path != "auto":
            return self.path
        vids = GPS_VIDS if self.role == "gps" else SONAR_VIDS
        busy = self.bridge.busy_paths(exclude=self)
        for p in sorted(serial.tools.list_ports.comports(), key=lambda p: p.device):
            if p.vid in vids and p.device not in busy:
                return p.device
        return None

    def _post(self, fn, *args):
        if self._loop and not self._loop.is_closed():
            self._loop.call_soon_threadsafe(fn, *args)

    def _notify_msg(self, text):
        self._post(self.bridge.message, self, text)

    def _run(self):
        warned = False
        while not self._stop.is_set():
            path = self._resolve()
            if path is None:
                self._post(self._state, False, "Waiting for a matching USB device…")
                self._stop.wait(2)
                continue
            try:
                ser = serial.Serial()
                ser.port, ser.baudrate, ser.timeout = path, self.baud, 0.02
                # DTR/RTS inactive: on most systems the Uno then doesn't reboot when the port opens
                ser.dtr = False
                ser.rts = False
                ser.write_timeout = 1
                ser.open()
            except (serial.SerialException, OSError, ValueError) as e:
                if not warned:
                    self._post(self._state, False, f"Could not open {path}: {e} (retrying)")
                    warned = True
                self._stop.wait(2)
                continue
            warned = False
            self._ser = ser
            self._post(self._state, True, f"{path} @ {self.baud} baud")
            try:
                while not self._stop.is_set():
                    data = ser.read(max(1, ser.in_waiting))
                    if data:
                        self._post(self._data, data)
            except (serial.SerialException, OSError, TypeError):
                pass
            finally:
                self._ser = None
                try:
                    ser.close()
                except Exception:
                    pass
            if not self._stop.is_set():
                self._post(self._state, False, f"Connection to {path} lost (unplugged?), reconnecting…")
                self._stop.wait(1)


class UdpDevice(Device):
    """Listens on a UDP port. Commands go back to whoever sent the last datagram
    (same behaviour as the ESP bridges and the PyQt interface)."""

    kind = "udp"

    def __init__(self, bridge, dev_id, port: int, role=None, pinned=False):
        super().__init__(bridge, dev_id, f"UDP port {port}", role, pinned)
        self.port = port
        self.peer = None
        self._transport = None

    def info(self):
        d = super().info()
        d["port"] = self.port
        d["peer"] = f"{self.peer[0]}:{self.peer[1]}" if self.peer else None
        return d

    async def start(self, **_):
        if self._transport:
            return
        dev = self

        class Proto(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                if addr != dev.peer:
                    dev.peer = addr
                    dev._state(True, f"UDP port {dev.port}, data from {addr[0]}:{addr[1]}")
                dev._data(data)

        loop = asyncio.get_running_loop()
        try:
            self._transport, _ = await loop.create_datagram_endpoint(
                Proto, local_addr=("0.0.0.0", self.port), reuse_port=hasattr(socket, "SO_REUSEPORT"))
        except OSError as e:
            self._state(False, f"Can't listen on UDP port {self.port}: {e}")
            return
        self._state(True, f"Listening on UDP port {self.port}, no data yet")

    async def stop(self):
        if self._transport:
            self._transport.close()
            self._transport = None
        self._state(False, "Closed")

    def write(self, data):
        if not self._transport or not self.peer:
            self.bridge.message(self, "no data received yet, don't know where to send commands")
            return False
        for i in range(0, len(data), MAX_DATAGRAM):
            self._transport.sendto(data[i:i + MAX_DATAGRAM], self.peer)
        self.tx += len(data)
        return True


# =============================================================================
# Outputs: UDP forward, NMEA, recording
# =============================================================================
class UdpForward:
    """Sends a device's byte stream to host:port. Datagrams that come back from that host
    are written to the device, so another bridge (or the PyQt interface) can control the board."""

    def __init__(self, bridge: "Bridge", device: Device, target: tuple):
        self.bridge, self.device, self.target = bridge, device, target
        self.transport = None

    async def start(self):
        fwd = self

        class Proto(asyncio.DatagramProtocol):
            def datagram_received(self, data, addr):
                if addr[0] == fwd.target[0]:
                    fwd.device.write(data)

        self.transport, _ = await asyncio.get_running_loop().create_datagram_endpoint(
            Proto, local_addr=("0.0.0.0", 0))
        self.device.data_listeners.add(self.on_data)
        await self.device.acquire()
        log.info("Forwarding %s to UDP %s:%d", self.device.label, *self.target)

    def on_data(self, data):
        for i in range(0, len(data), MAX_DATAGRAM):
            try:
                self.transport.sendto(data[i:i + MAX_DATAGRAM], self.target)
            except OSError:
                pass


class NmeaOut:
    """Depth sentences from the browser to chart plotters: TCP server (OpenCPN: "TCP, client,
    <bridge-ip>, 10110") and/or UDP targets (unicast or broadcast)."""

    def __init__(self, tcp_port: int, udp_targets: list):
        self.tcp_port = tcp_port
        self.udp_targets = udp_targets
        self.clients: set[asyncio.StreamWriter] = set()
        self.server = None
        self.sock = None
        self.sent = 0

    def info(self):
        return {"tcp": self.tcp_port or None, "udp": [f"{h}:{p}" for h, p in self.udp_targets],
                "tcp_clients": len(self.clients)}

    async def start(self):
        if self.tcp_port:
            async def on_client(reader, writer):
                self.clients.add(writer)
                try:
                    await reader.read()          # chart plotters don't send anything; wait for close
                finally:
                    self.clients.discard(writer)
                    writer.close()
            try:
                self.server = await asyncio.start_server(on_client, "0.0.0.0", self.tcp_port)
                log.info("NMEA output: TCP port %d", self.tcp_port)
            except OSError as e:
                log.warning("NMEA TCP port %d not available: %s", self.tcp_port, e)
                self.tcp_port = 0
        if self.udp_targets:
            self.sock = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            self.sock.setsockopt(socket.SOL_SOCKET, socket.SO_BROADCAST, 1)
            self.sock.setblocking(False)
            log.info("NMEA output: UDP %s", ", ".join(f"{h}:{p}" for h, p in self.udp_targets))

    def send(self, data: bytes):
        self.sent += 1
        for w in list(self.clients):
            if w.is_closing():
                self.clients.discard(w)
            else:
                w.write(data)
        if self.sock:
            for t in self.udp_targets:
                try:
                    self.sock.sendto(data, t)
                except OSError:
                    pass


class BridgeRecorder:
    """Records on this computer: sonar packets as .oerec (replayable in the interface), and when a
    GPS is configured also a raw .oemap (sonar + GPS, opens as a survey via "Import survey file")."""

    def __init__(self, directory: Path, sound_speed: float, transducer_depth: float):
        self.dir = directory
        self.sound_speed = sound_speed
        self.transducer_depth = transducer_depth
        self.rec = None
        self.map = None
        self.parser = PacketParser()
        self.started = None
        self.packets = 0
        self.gps_bytes = 0
        self.with_map = False
        self._last_flush = 0.0

    @property
    def on(self):
        return self.rec is not None

    def info(self):
        return {"on": self.on, "dir": str(self.dir),
                "files": [Path(f.name).name for f in (self.rec, self.map) if f],
                "started": self.started, "packets": self.packets, "gps_bytes": self.gps_bytes}

    def start(self, with_map: bool):
        if self.on:
            return
        self.dir.mkdir(parents=True, exist_ok=True)
        now = datetime.now()
        base = self.dir / now.strftime("open_echo_%Y-%m-%d_%H-%M-%S")
        self.rec = open(base.with_suffix(".oerec"), "wb")
        self.rec.write(REC_MAGIC)
        self.with_map = with_map
        if with_map:
            self.map = open(base.with_suffix(".oemap"), "wb")
            self.map.write(MAP_MAGIC)
            self._map_record(SRC_META, json.dumps({
                "type": "start", "app": "Open Echo bridge", "format": 1,
                "created": now.astimezone(timezone.utc).isoformat(), "simulated": False,
                "sound_speed": self.sound_speed, "transducer_depth": self.transducer_depth, "dual": None,
            }).encode())
        self.parser = PacketParser()
        self.started = time.time()
        self.packets = self.gps_bytes = 0
        log.info("Recording to %s.*", base)

    def stop(self):
        if not self.on:
            return
        if self.map:
            self._map_record(SRC_META, b'{"type": "stop"}')
            self.map.close()
            self.map = None
        self.rec.close()
        self.rec = None
        log.info("Recording stopped (%d packets)", self.packets)

    def _map_record(self, src, data, t=None):
        self.map.write(struct.pack("<dBI", t or time.time(), src, len(data)))
        self.map.write(data)

    def feed(self, role: str, data: bytes):
        if not self.on:
            return
        t = time.time()
        if role == "sonar":
            for raw in self.parser.feed(data):
                self.rec.write(struct.pack("<dI", t, len(raw)))
                self.rec.write(raw)
                self.packets += 1
            if self.map:
                self._map_record(SRC_SONAR, data, t)
        elif role == "gps" and self.map:
            self._map_record(SRC_GPS, data, t)
            self.gps_bytes += len(data)
        if t - self._last_flush > 2:
            self._last_flush = t
            for f in (self.rec, self.map):
                if f:
                    f.flush()


# =============================================================================
# Bridge: device registry + web server
# =============================================================================
def parse_hostport(text: str) -> tuple:
    host, _, port = text.rpartition(":")
    if not host or not port.isdigit():
        raise argparse.ArgumentTypeError(f"expected HOST:PORT, got {text!r}")
    return host, int(port)


def port_label(p) -> str:
    name = SONAR_VIDS.get(p.vid) or GPS_VIDS.get(p.vid)
    if name:
        return f"{name} ({p.device})"
    return p.device if not p.description or p.description == "n/a" else f"{p.description} ({p.device})"


class Bridge:
    def __init__(self, args):
        self.args = args
        self.devices: dict[str, Device] = {}
        self.ws_clients = 0
        self.nmea = NmeaOut(args.nmea_tcp, args.nmea_udp) if (args.nmea_tcp or args.nmea_udp) else None
        self.recorder = BridgeRecorder(Path(args.record_dir).expanduser().resolve(), args.sound_speed, args.draft)
        self.forwards: list[UdpForward] = []
        self.html = Path(args.html).expanduser().resolve()

    # ---- devices ----
    def _make(self, spec: str, role: str, baud: int) -> Device:
        if spec.startswith("udp:"):
            return UdpDevice(self, role, int(spec[4:]), role=role, pinned=True)
        label = f"{role.capitalize()}: first {'GPS' if role == 'gps' else 'Arduino / USB-serial'} found" if spec == "auto" else None
        return SerialDevice(self, role, spec, baud, role=role, pinned=True, label=label or spec)

    async def setup(self):
        a = self.args
        if a.sonar:
            self.devices["sonar"] = self._make(a.sonar, "sonar", a.baud)
        if a.gps:
            self.devices["gps"] = self._make(a.gps, "gps", a.gps_baud)
        for port in a.udp:
            self.devices[f"udp:{port}"] = UdpDevice(self, f"udp:{port}", port, pinned=True)
        for d in self.devices.values():
            await d.acquire()
        if self.nmea:
            await self.nmea.start()
        if a.forward_udp:
            if "sonar" not in self.devices:
                sys.exit("--forward-udp needs --sonar (the device to forward)")
            fwd = UdpForward(self, self.devices["sonar"], a.forward_udp)
            await fwd.start()
            self.forwards.append(fwd)
        if a.record:
            self.start_recording()

    def busy_paths(self, exclude=None) -> set:
        return {d._ser.port for d in self.devices.values()
                if isinstance(d, SerialDevice) and d is not exclude and d._ser is not None}

    def list_devices(self) -> list:
        out = [d.info() for d in self.devices.values()]
        pinned_paths = {d.path for d in self.devices.values() if isinstance(d, SerialDevice)}
        pinned_paths |= self.busy_paths()
        for p in sorted(serial.tools.list_ports.comports(), key=lambda p: p.device):
            dev_id = f"serial:{p.device}"
            if dev_id in self.devices or p.device in pinned_paths:
                continue
            if p.vid is None:
                continue        # only USB serial (Bluetooth, built-in UARTs: give them with --sonar / --gps)
            if sys.platform == "darwin" and p.device.startswith("/dev/tty."):
                continue        # macOS: the /dev/cu.* twin is the one to use
            role = "sonar" if p.vid in SONAR_VIDS else "gps" if p.vid in GPS_VIDS else None
            out.append({"id": dev_id, "label": port_label(p), "kind": "serial", "role": None, "hint": role,
                        "pinned": False, "open": False, "desc": "Closed", "users": 0, "path": p.device})
        return out

    def get_device(self, dev_id: str) -> Optional[Device]:
        d = self.devices.get(dev_id)
        if d is None and dev_id.startswith("serial:"):
            path = dev_id[7:]
            known = {p.device: p for p in serial.tools.list_ports.comports()}
            if path in known or os.path.exists(path):
                label = port_label(known[path]) if path in known else path
                d = self.devices[dev_id] = SerialDevice(self, dev_id, path, self.args.baud, label=label)
        return d

    def role_device(self, role: str) -> Optional[Device]:
        for d in self.devices.values():
            if d.role == role and d.is_open:
                return d
        return None

    # ---- data taps ----
    def tap(self, device: Device, data: bytes):
        if device.role in ("sonar", "gps") and device is self.role_device(device.role):
            self.recorder.feed(device.role, data)

    def message(self, device: Device, text: str):
        log.info("%s: %s", device.label, text)
        for cb in list(device.state_listeners):
            cb(None, text)

    # ---- recording ----
    def start_recording(self):
        self.recorder.start(with_map="gps" in self.devices or self.role_device("gps") is not None)

    def info(self) -> dict:
        return {"app": "open_echo_bridge", "version": VERSION, "host": socket.gethostname(),
                "nmea": self.nmea.info() if self.nmea else None, "recording": self.recorder.info(),
                "forward": [f"{f.target[0]}:{f.target[1]}" for f in self.forwards], "clients": self.ws_clients}

    async def close(self):
        self.recorder.stop()
        for d in list(self.devices.values()):
            await d.stop()


# =============================================================================
# Web server
# =============================================================================
@web.middleware
async def cors(request, handler):
    # The interface may be opened from a file or from GitHub Pages and still use a bridge on this computer.
    if request.method == "OPTIONS":
        resp = web.Response()
    else:
        resp = await handler(request)
    resp.headers["Access-Control-Allow-Origin"] = "*"
    resp.headers["Access-Control-Allow-Methods"] = "GET, POST, OPTIONS"
    resp.headers["Access-Control-Allow-Headers"] = "Content-Type"
    resp.headers["Access-Control-Allow-Private-Network"] = "true"
    return resp


def make_app(bridge: Bridge) -> web.Application:
    app = web.Application(middlewares=[cors])

    async def index(_):
        if not bridge.html.exists():
            return web.Response(status=404, text=f"{bridge.html} not found")
        return web.FileResponse(bridge.html, headers={"Cache-Control": "no-cache"})

    async def api_info(_):
        return web.json_response(bridge.info())

    async def api_devices(_):
        return web.json_response(bridge.list_devices())

    async def api_record(request):
        try:
            body = await request.json()
        except Exception:
            body = {}
        if body.get("on"):
            bridge.start_recording()
        else:
            bridge.recorder.stop()
        return web.json_response(bridge.recorder.info())

    async def api_recordings(_):
        d = bridge.recorder.dir
        files = sorted(d.glob("*.oe*"), key=lambda p: p.stat().st_mtime, reverse=True) if d.exists() else []
        return web.json_response([{"name": p.name, "size": p.stat().st_size, "mtime": p.stat().st_mtime}
                                  for p in files if p.suffix in (".oerec", ".oemap")])

    async def recording_file(request):
        name = request.match_info["name"]
        p = bridge.recorder.dir / name
        if "/" in name or "\\" in name or name.startswith(".") or p.suffix not in (".oerec", ".oemap") or not p.is_file():
            raise web.HTTPNotFound()
        return web.FileResponse(p, headers={"Content-Disposition": f'attachment; filename="{name}"'})

    async def ws_handler(request):
        dev_id = request.query.get("dev", "")
        ws = web.WebSocketResponse(heartbeat=20, max_msg_size=1 << 20)
        await ws.prepare(request)
        bridge.ws_clients += 1
        try:
            if dev_id == "nmea":
                await ws_nmea(ws)
            else:
                await ws_device(ws, request, dev_id)
        finally:
            bridge.ws_clients -= 1
        return ws

    async def ws_nmea(ws):
        if not bridge.nmea:
            await ws.send_json({"type": "state", "open": False, "desc": "NMEA output is disabled on this bridge"})
            await ws.close()
            return
        await ws.send_json({"type": "state", "open": True, "desc": "NMEA output " + json.dumps(bridge.nmea.info())})
        async for msg in ws:
            if msg.type == WSMsgType.BINARY:
                bridge.nmea.send(msg.data)
            elif msg.type == WSMsgType.TEXT:
                bridge.nmea.send(msg.data.encode())

    async def ws_device(ws, request, dev_id):
        dev = bridge.get_device(dev_id)
        if dev is None:
            await ws.send_json({"type": "state", "open": False, "desc": f"Unknown device {dev_id!r}", "fatal": True})
            await ws.close()
            return
        q: asyncio.Queue = asyncio.Queue(maxsize=CLIENT_QUEUE)
        dropped = 0

        def put(item):
            nonlocal dropped
            try:
                q.put_nowait(item)
            except asyncio.QueueFull:
                dropped += 1          # a slow browser loses data; the protocol parser resyncs

        def on_state(is_open, desc):
            put({"type": "state" if is_open is not None else "message", "open": is_open, "desc": desc})

        role = request.query.get("role")
        if role in ("sonar", "gps") and not dev.pinned:
            dev.role = role
        baud = request.query.get("baud")
        dev.data_listeners.add(put)
        dev.state_listeners.add(on_state)
        await dev.acquire(baud=int(baud) if baud and baud.isdigit() else None)
        await ws.send_json({"type": "hello", "bridge": VERSION, "device": dev.info()})
        if dev.is_open or dev.desc != "Closed":       # else the state follows once the port has opened
            put({"type": "state", "open": dev.is_open, "desc": dev.desc})

        async def sender():
            while True:
                item = await q.get()
                if isinstance(item, (bytes, bytearray)):
                    chunks = [item]
                    while not q.empty() and isinstance(q._queue[0], (bytes, bytearray)):   # coalesce
                        chunks.append(q.get_nowait())
                    await ws.send_bytes(b"".join(chunks))
                else:
                    await ws.send_json(item)

        task = asyncio.create_task(sender())
        try:
            async for msg in ws:
                if msg.type == WSMsgType.BINARY:
                    dev.write(msg.data)
        finally:
            task.cancel()
            dev.data_listeners.discard(put)
            dev.state_listeners.discard(on_state)
            await dev.release()
            if not dev.pinned and not dev.users:
                bridge.devices.pop(dev.id, None)     # on-demand port: forget it, it may be unplugged later
            if dropped:
                log.info("%s: a slow browser missed %d chunks", dev.label, dropped)

    app.router.add_get("/", index)
    app.router.add_get("/echo_interface.html", index)
    app.router.add_get("/api/info", api_info)
    app.router.add_get("/api/devices", api_devices)
    app.router.add_post("/api/record", api_record)
    app.router.add_get("/api/recordings", api_recordings)
    app.router.add_get("/recordings/{name}", recording_file)
    app.router.add_get("/ws", ws_handler)
    return app


def local_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("10.255.255.255", 1))   # no packet is sent
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


async def main_async(args):
    bridge = Bridge(args)
    runner = web.AppRunner(make_app(bridge), access_log=None)
    await runner.setup()
    site = web.TCPSite(runner, args.host, args.port)
    try:
        await site.start()          # before opening any device: a busy port shouldn't leave them open
    except OSError as e:
        await runner.cleanup()
        sys.exit(f"Can't listen on {args.host}:{args.port} ({e.strerror or e}). "
                 f"Another program uses this port: start the bridge with --port <other port>, e.g. --port 8081.")
    await bridge.setup()
    log.info("Open Echo bridge %s running", VERSION)
    log.info("  this computer:   http://localhost:%d", args.port)
    if args.host in ("0.0.0.0", "::", ""):
        log.info("  other computers: http://%s:%d", local_ip(), args.port)
    try:
        await asyncio.Event().wait()
    finally:
        await bridge.close()
        await runner.cleanup()


def main():
    ap = argparse.ArgumentParser(description="Open Echo bridge: hosts the interface and connects serial / UDP devices to it.",
                                 formatter_class=argparse.ArgumentDefaultsHelpFormatter)
    ap.add_argument("--host", default="0.0.0.0", help="address to listen on (127.0.0.1 = this computer only)")
    ap.add_argument("--port", type=int, default=8080, help="HTTP / WebSocket port")
    ap.add_argument("--html", default=str(HERE / "echo_interface.html"), help="interface file to serve")
    g = ap.add_argument_group("devices kept open (optional: without them, browsers pick a port from the list)")
    g.add_argument("--sonar", metavar="SPEC", help="auto | serial port (/dev/ttyACM0, COM3) | udp:PORT")
    g.add_argument("--baud", type=int, default=1000000, help="sonar baud rate (UART_BAUD in the firmware)")
    g.add_argument("--gps", metavar="SPEC", help="auto | serial port | udp:PORT (NMEA 0183)")
    g.add_argument("--gps-baud", type=int, default=9600, help="GPS baud rate")
    g.add_argument("--udp", type=int, action="append", default=[], metavar="PORT",
                   help="extra UDP listener the browser can pick (repeatable)")
    g = ap.add_argument_group("network outputs")
    g.add_argument("--forward-udp", type=parse_hostport, metavar="HOST:PORT",
                   help="also send the sonar stream to another bridge / the PyQt interface (commands come back)")
    g.add_argument("--nmea-tcp", type=int, default=10110, metavar="PORT", help="NMEA depth TCP server port, 0 = off")
    g.add_argument("--nmea-udp", type=parse_hostport, action="append", default=[], metavar="HOST:PORT",
                   help="also send NMEA depth via UDP, e.g. 255.255.255.255:10110 (repeatable)")
    g = ap.add_argument_group("recording")
    g.add_argument("--record", action="store_true", help="start recording right away")
    g.add_argument("--record-dir", default="recordings", help="where recordings are stored")
    g.add_argument("--sound-speed", type=float, default=1480, help="m/s, stored in .oemap recordings")
    g.add_argument("--draft", type=float, default=0, help="transducer depth in m, stored in .oemap recordings")
    ap.add_argument("-v", "--verbose", action="store_true")
    args = ap.parse_args()
    logging.basicConfig(level=logging.DEBUG if args.verbose else logging.INFO,
                        format="%(asctime)s %(message)s", datefmt="%H:%M:%S")
    if args.record and not args.sonar:
        ap.error("--record needs a device to record: add --sonar")
    try:
        asyncio.run(main_async(args))
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
