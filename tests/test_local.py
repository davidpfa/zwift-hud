import struct
import unittest

from zwift_hud.sources.local import (
    BLE_BASE_TAIL,
    CrankCadenceEstimator,
    DaemonStream,
    DirConStream,
    decode_cycling_power,
    decode_hr,
    decode_indoor_bike,
    parse_daemon_device_update,
)


def _uuid16(short: int) -> bytes:
    return b"\x00\x00" + struct.pack(">H", short) + BLE_BASE_TAIL


class TestLocalDecoders(unittest.TestCase):
    def test_dircon_stream_cycling_power_and_cadence(self):
        # DirCon Notification (0x06) with 0x2A63 Cycling Power (power=312W, crank_revs + crank_t)
        cp_payload = struct.pack("<HhHH", 0x0020, 312, 10, 1024)
        body = _uuid16(0x2A63) + cp_payload
        frame = struct.pack(">BBBBH", 1, 0x06, 1, 0, len(body)) + body

        stream = DirConStream()
        stream.feed(100, frame[:10])
        self.assertEqual(list(stream.messages()), [])
        stream.feed(110, frame[10:])
        msgs = list(stream.messages())
        self.assertEqual(len(msgs), 1)
        mid, _sq, _rc, mbody = msgs[0]
        self.assertEqual(mid, 0x06)
        dec = decode_cycling_power(mbody[16:])
        self.assertEqual(dec["power"], 312)
        self.assertEqual(dec["crank_revs"], 10)

        cad = CrankCadenceEstimator()
        self.assertIsNone(cad.update(10, 1024, 1.0))
        # +1 rev in 683 ticks (~0.667s -> ~90 rpm)
        rpm = cad.update(11, 1707, 1.7)
        self.assertEqual(rpm, 90)

    def test_indoor_bike_data(self):
        # flags: speed present (bit0=0), avg_speed=0, cadence present (bit2=1), power present (bit6=1)
        flags = 0x0004 | 0x0040
        payload = struct.pack("<HHHh", flags, 3650, 180, 275)
        dec = decode_indoor_bike(payload)
        self.assertAlmostEqual(dec["speed_kmh"], 36.5)
        self.assertEqual(dec["cadence"], 90)
        self.assertEqual(dec["power"], 275)

    def test_zwift_ble_daemon_hr_frame(self):
        # Build EVT_DEVICE_UPDATE (0x83) with 0x2A37 HR=158 bpm
        def pstr(s: str) -> bytes:
            b = s.encode()
            return struct.pack("<H", len(b)) + b

        def pblob(b: bytes) -> bytes:
            return struct.pack("<I", len(b)) + b

        hr_bytes = bytes([0x00, 158])
        inner = (
            struct.pack("<iQh", 2, 0x112233445566, -60)
            + pstr("Polar H10")
            + struct.pack("<H", 1)
            + pstr("0000180d-0000-1000-8000-00805f9b34fb")
            + struct.pack("<H", 1)
            + pstr("00002a37-0000-1000-8000-00805f9b34fb")
            + pblob(hr_bytes)
        )
        wire = struct.pack("<BI", 0x83, len(inner)) + inner
        ds = DaemonStream()
        ds.feed(1, wire)
        msgs = list(ds.messages())
        self.assertEqual(len(msgs), 1)
        mtype, body = msgs[0]
        self.assertEqual(mtype, 0x83)
        updates = parse_daemon_device_update(body)
        self.assertEqual(len(updates), 1)
        self.assertEqual(decode_hr(updates[0][1])["hr"], 158)


if __name__ == "__main__":
    unittest.main()
