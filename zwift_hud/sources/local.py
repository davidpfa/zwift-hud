"""Passive local sensor telemetry from Wahoo DirCon and zwift-linux-ble."""

from __future__ import annotations

import asyncio
import contextlib
import logging
import shutil
import struct
import subprocess
import time
from dataclasses import dataclass
from typing import Callable

log = logging.getLogger(__name__)

BLE_BASE_TAIL = bytes.fromhex("00001000800000805f9b34fb")
DIRCON_MSG_TYPES = {0x01, 0x02, 0x03, 0x04, 0x05, 0x06}
DAEMON_MSG_TYPES = {0x01, 0x02, 0x03, 0x04, 0x05, 0x06, 0x81, 0x82, 0x83}


@dataclass
class LocalTelemetry:
    ts: float
    power: int | None = None
    cadence: int | None = None
    hr: int | None = None
    speed_kmh: float | None = None
    source: str = ""


def uuid_short(raw: bytes) -> int | None:
    if len(raw) == 16 and raw[0:2] == b"\x00\x00" and raw[4:] == BLE_BASE_TAIL:
        return struct.unpack(">H", raw[2:4])[0]
    return None


def decode_cycling_power(data: bytes) -> dict[str, int]:
    """Decode BLE GATT 0x2A63 Cycling Power Measurement."""
    if len(data) < 4:
        return {}
    flags, power = struct.unpack_from("<Hh", data, 0)
    out: dict[str, int] = {"power": power}
    idx = 4
    if flags & 0x01:
        idx += 1
    if flags & 0x04:
        idx += 2
    if flags & 0x10:
        idx += 6
    if (flags & 0x20) and len(data) >= idx + 4:
        revs, last_evt = struct.unpack_from("<HH", data, idx)
        out["crank_revs"] = revs
        out["crank_t"] = last_evt
    return out


def decode_indoor_bike(data: bytes) -> dict[str, float | int]:
    """Decode BLE GATT 0x2AD2 FTMS Indoor Bike Data."""
    if len(data) < 2:
        return {}
    flags = struct.unpack_from("<H", data, 0)[0]
    idx = 2
    out: dict[str, float | int] = {}

    def take(fmt: str) -> int | None:
        nonlocal idx
        sz = struct.calcsize(fmt)
        if len(data) < idx + sz:
            return None
        val = struct.unpack_from(fmt, data, idx)[0]
        idx += sz
        return val

    if not (flags & 0x0001):
        v = take("<H")
        if v is not None:
            out["speed_kmh"] = v / 100.0
    if flags & 0x0002:
        take("<H")
    if flags & 0x0004:
        v = take("<H")
        if v is not None:
            out["cadence"] = round(v / 2.0)
    if flags & 0x0008:
        take("<H")
    if flags & 0x0010 and len(data) >= idx + 3:
        idx += 3
    if flags & 0x0020:
        take("<h")
    if flags & 0x0040:
        v = take("<h")
        if v is not None:
            out["power"] = int(v)
    if flags & 0x0080:
        take("<h")
    return out


def decode_hr(data: bytes) -> dict[str, int]:
    """Decode BLE GATT 0x2A37 Heart Rate Measurement."""
    if len(data) < 2:
        return {}
    flags = data[0]
    if (flags & 0x01) and len(data) >= 3:
        hr = struct.unpack_from("<H", data, 1)[0]
    else:
        hr = data[1]
    return {"hr": int(hr)}


class TCPStreamReassembler:
    """In-order TCP payload reassembler for passive pcap streams."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.next_seq: int | None = None

    def feed(self, seq: int, payload: bytes) -> None:
        if not payload:
            return
        if self.next_seq is None:
            self.next_seq = seq
        if seq < self.next_seq:
            skip = self.next_seq - seq
            if skip >= len(payload):
                return
            payload = payload[skip:]
            seq = self.next_seq
        if seq > self.next_seq:
            self.buf.clear()
        self.buf += payload
        self.next_seq = seq + len(payload)


class DirConStream(TCPStreamReassembler):
    """Wahoo Direct Connect (DirCon) binary framing parser."""

    def messages(self):
        while len(self.buf) >= 6:
            ver, mid, sq, rc, ln = struct.unpack_from(">BBBBH", self.buf, 0)
            if ver != 1 or mid not in DIRCON_MSG_TYPES:
                del self.buf[0]
                continue
            if len(self.buf) < 6 + ln:
                return
            body = bytes(self.buf[6 : 6 + ln])
            del self.buf[: 6 + ln]
            yield mid, sq, rc, body


class DaemonStream(TCPStreamReassembler):
    """zwift-ble-daemon <-> BleWin10Lib.dll framing: type u8, len u32 LE."""

    def messages(self):
        while len(self.buf) >= 5:
            mtype, ln = struct.unpack_from("<BI", self.buf, 0)
            if mtype not in DAEMON_MSG_TYPES or ln > (1 << 20):
                del self.buf[0]
                continue
            if len(self.buf) < 5 + ln:
                return
            body = bytes(self.buf[5 : 5 + ln])
            del self.buf[: 5 + ln]
            yield mtype, body


class _BinReader:
    def __init__(self, b: bytes) -> None:
        self.b = b
        self.i = 0

    def take(self, fmt: str):
        v = struct.unpack_from(fmt, self.b, self.i)[0]
        self.i += struct.calcsize(fmt)
        return v

    def str(self) -> str:
        n = self.take("<H")
        v = self.b[self.i : self.i + n].decode(errors="replace")
        self.i += n
        return v

    def blob(self) -> bytes:
        n = self.take("<I")
        v = self.b[self.i : self.i + n]
        self.i += n
        return v


def parse_daemon_device_update(body: bytes) -> list[tuple[str, bytes]]:
    """Parse EVT_DEVICE_UPDATE (0x83) -> list of (char_uuid_str, payload_bytes)."""
    r = _BinReader(body)
    status = r.take("<i")
    if status != 2:
        return []
    r.take("<Q")  # address
    r.take("<h")  # rssi
    r.str()  # device name
    out: list[tuple[str, bytes]] = []
    for _ in range(r.take("<H")):
        r.str()  # service uuid
        for _ in range(r.take("<H")):
            ch_uuid = r.str()
            data = r.blob()
            out.append((ch_uuid, data))
    return out


def parse_ipv4_tcp(linktype: int, pkt: bytes):
    """Extract (src_ip, sport, dst_ip, dport, seq, payload) from Ethernet/SLL/SLL2."""
    if linktype == 1:
        if len(pkt) < 14:
            return None
        off, etype = 14, struct.unpack_from(">H", pkt, 12)[0]
        if etype == 0x8100 and len(pkt) >= 18:
            etype = struct.unpack_from(">H", pkt, 16)[0]
            off = 18
    elif linktype == 113:
        if len(pkt) < 16:
            return None
        off, etype = 16, struct.unpack_from(">H", pkt, 14)[0]
    elif linktype == 276:
        if len(pkt) < 20:
            return None
        off, etype = 20, struct.unpack_from(">H", pkt, 0)[0]
    else:
        return None

    if etype != 0x0800 or len(pkt) < off + 20:
        return None
    ihl = (pkt[off] & 0x0F) * 4
    if pkt[off + 9] != 6 or len(pkt) < off + ihl + 20:
        return None
    tot = struct.unpack_from(">H", pkt, off + 2)[0]
    src = ".".join(map(str, pkt[off + 12 : off + 16]))
    dst = ".".join(map(str, pkt[off + 16 : off + 20]))
    t = off + ihl
    sport, dport, seq = struct.unpack_from(">HHI", pkt, t)
    doff = (pkt[t + 12] >> 4) * 4
    payload = pkt[t + doff : min(len(pkt), off + tot)]
    return src, sport, dst, dport, seq, payload


def iter_pcap_packets(stream):
    """Read classic pcap records synchronously from a binary stream."""
    hdr = stream.read(24)
    if len(hdr) < 24:
        return
    magic = hdr[:4]
    if magic in (b"\xd4\xc3\xb2\xa1", b"\x4d\x3c\xb2\xa1"):
        e = "<"
    elif magic in (b"\xa1\xb2\xc3\xd4", b"\xa1\xb2\x3c\x4d"):
        e = ">"
    else:
        return
    nano = magic in (b"\x4d\x3c\xb2\xa1", b"\xa1\xb2\x3c\x4d")
    linktype = struct.unpack(e + "I", hdr[20:24])[0]
    while True:
        rh = stream.read(16)
        if len(rh) < 16:
            return
        ts_s, ts_u, incl, _ = struct.unpack(e + "IIII", rh)
        data = stream.read(incl)
        if len(data) < incl:
            return
        yield ts_s + ts_u / (1e9 if nano else 1e6), linktype, data


class CrankCadenceEstimator:
    """Compute cadence RPM from BLE Cycling Power crank revolution counters."""

    def __init__(self) -> None:
        self._last_revs: int | None = None
        self._last_t: int | None = None
        self._last_ts: float = 0.0
        self._cadence: int | None = None

    def update(self, revs: int, crank_t: int, now: float) -> int | None:
        if self._last_revs is None or self._last_t is None:
            self._last_revs = revs
            self._last_t = crank_t
            self._last_ts = now
            return self._cadence

        d_revs = (revs - self._last_revs) & 0xFFFF
        d_t = (crank_t - self._last_t) & 0xFFFF
        if d_revs > 0 and d_t > 0:
            # 1024 ticks per second per Bluetooth Cycling Power spec
            rpm = round((d_revs * 60.0 * 1024.0) / d_t)
            if 10 <= rpm <= 240:
                self._cadence = rpm
            self._last_revs = revs
            self._last_t = crank_t
            self._last_ts = now
        elif now - self._last_ts > 3.0:
            self._cadence = 0
        return self._cadence


class LocalSensorSource:
    """Spawns read-only tcpdump captures for DirCon and zwift-ble-daemon."""

    def __init__(
        self,
        *,
        trainer_ip: str = "",
        iface: str = "",
        ble_port: int = 35199,
        on_telemetry: Callable[[LocalTelemetry], None],
    ) -> None:
        self.trainer_ip = trainer_ip.strip()
        self.iface = iface.strip()
        self.ble_port = int(ble_port)
        self.on_telemetry = on_telemetry
        self._tasks: list[asyncio.Task] = []
        self._procs: list[subprocess.Popen] = []
        self._stop = False
        self._cadence_est = CrankCadenceEstimator()
        self.status: dict[str, str] = {
            "ble_daemon": "idle",
            "dircon": "disabled" if not self.trainer_ip else "idle",
        }

    async def start(self) -> None:
        self._stop = False
        if not shutil.which("tcpdump"):
            log.warning("tcpdump not found; local passive sensor capture disabled")
            self.status["ble_daemon"] = "unavailable (no tcpdump)"
            if self.trainer_ip:
                self.status["dircon"] = "unavailable (no tcpdump)"
            return

        self._tasks.append(asyncio.create_task(self._run_ble_loop(), name="local-ble"))
        if self.trainer_ip:
            self._tasks.append(asyncio.create_task(self._run_dircon_loop(), name="local-dircon"))

    async def stop(self) -> None:
        self._stop = True
        for proc in list(self._procs):
            with contextlib.suppress(Exception):
                proc.terminate()
        for t in self._tasks:
            t.cancel()
        for t in self._tasks:
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await t
        self._tasks.clear()
        self._procs.clear()

    def _spawn_tcpdump(self, cmd: list[str]) -> subprocess.Popen:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
        )
        self._procs.append(proc)
        return proc

    def _cleanup_proc(self, proc: subprocess.Popen) -> None:
        if proc in self._procs:
            self._procs.remove(proc)
        with contextlib.suppress(Exception):
            if proc.poll() is None:
                proc.terminate()
                proc.wait(timeout=1.5)

    def _handle_gatt(self, uuid16: int | None, payload: bytes, source: str) -> None:
        now = time.time()
        if uuid16 == 0x2A37:
            decoded = decode_hr(payload)
            if "hr" in decoded:
                self.on_telemetry(LocalTelemetry(ts=now, hr=decoded["hr"], source=source))
        elif uuid16 == 0x2A63:
            decoded = decode_cycling_power(payload)
            cad = None
            if "crank_revs" in decoded and "crank_t" in decoded:
                cad = self._cadence_est.update(decoded["crank_revs"], decoded["crank_t"], now)
            if "power" in decoded:
                self.on_telemetry(
                    LocalTelemetry(
                        ts=now,
                        power=decoded["power"],
                        cadence=cad,
                        source=source,
                    )
                )
        elif uuid16 == 0x2AD2:
            decoded = decode_indoor_bike(payload)
            if decoded:
                self.on_telemetry(
                    LocalTelemetry(
                        ts=now,
                        power=int(decoded["power"]) if "power" in decoded else None,
                        cadence=int(decoded["cadence"]) if "cadence" in decoded else None,
                        speed_kmh=float(decoded["speed_kmh"]) if "speed_kmh" in decoded else None,
                        source=source,
                    )
                )

    async def _run_ble_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._stop:
            cmd = [
                "tcpdump", "-i", "lo", "-s", "0", "-U", "-w", "-",
                "tcp", "port", str(self.ble_port),
            ]
            try:
                proc = self._spawn_tcpdump(cmd)
                self.status["ble_daemon"] = "listening"
                await loop.run_in_executor(None, self._read_ble_proc, proc)
                err = proc.stderr.read().decode(errors="replace").strip() if proc.stderr else ""
                self._cleanup_proc(proc)
                if not self._stop and err:
                    if "permission" in err.lower() or "operation not permitted" in err.lower():
                        self.status["ble_daemon"] = "no CAP_NET_RAW"
                        log.warning("BLE capture lacks permission (%s); continuing without it", err)
                        return
                    self.status["ble_daemon"] = f"restarting ({err[:40]})"
            except Exception as exc:
                self.status["ble_daemon"] = f"error: {exc}"
            if not self._stop:
                await asyncio.sleep(3.0)

    def _read_ble_proc(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        streams: dict[tuple[str, int, str, int], DaemonStream] = {}
        for _ts, lt, pkt in iter_pcap_packets(proc.stdout):
            if self._stop:
                break
            parsed = parse_ipv4_tcp(lt, pkt)
            if not parsed:
                continue
            src, sport, dst, dport, seq, payload = parsed
            if sport != self.ble_port:
                continue
            st = streams.setdefault((src, sport, dst, dport), DaemonStream())
            st.feed(seq, payload)
            for mtype, body in st.messages():
                if mtype != 0x83:
                    continue
                try:
                    updates = parse_daemon_device_update(body)
                except struct.error:
                    continue
                for ch_uuid, data in updates:
                    upper = ch_uuid.upper()
                    if "2A37" in upper:
                        self._handle_gatt(0x2A37, data, "ble")
                    elif "2A63" in upper:
                        self._handle_gatt(0x2A63, data, "ble")
                    elif "2AD2" in upper:
                        self._handle_gatt(0x2AD2, data, "ble")

    async def _run_dircon_loop(self) -> None:
        loop = asyncio.get_running_loop()
        while not self._stop:
            iface = self.iface or "any"
            cmd = [
                "tcpdump", "-i", iface, "-s", "0", "-U", "-w", "-",
                "tcp", "host", self.trainer_ip,
            ]
            try:
                proc = self._spawn_tcpdump(cmd)
                self.status["dircon"] = "listening"
                await loop.run_in_executor(None, self._read_dircon_proc, proc)
                err = proc.stderr.read().decode(errors="replace").strip() if proc.stderr else ""
                self._cleanup_proc(proc)
                if not self._stop and err:
                    if "permission" in err.lower() or "operation not permitted" in err.lower():
                        self.status["dircon"] = "no CAP_NET_RAW"
                        log.warning("DirCon capture lacks permission (%s); continuing without it", err)
                        return
                    self.status["dircon"] = f"restarting ({err[:40]})"
            except Exception as exc:
                self.status["dircon"] = f"error: {exc}"
            if not self._stop:
                await asyncio.sleep(3.0)

    def _read_dircon_proc(self, proc: subprocess.Popen) -> None:
        assert proc.stdout is not None
        streams: dict[tuple[str, int, str, int], DirConStream] = {}
        for _ts, lt, pkt in iter_pcap_packets(proc.stdout):
            if self._stop:
                break
            parsed = parse_ipv4_tcp(lt, pkt)
            if not parsed:
                continue
            src, sport, dst, dport, seq, payload = parsed
            st = streams.setdefault((src, sport, dst, dport), DirConStream())
            st.feed(seq, payload)
            for mid, _sq, _rc, body in st.messages():
                if mid != 0x06 or len(body) < 16:
                    continue
                short = uuid_short(body[:16])
                if short in (0x2A63, 0x2AD2, 0x2A37):
                    self._handle_gatt(short, body[16:], "dircon")
