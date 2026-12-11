"""Zero-dependency Protocol Buffer wire codec and Zwift message schemas."""

from __future__ import annotations

import struct
from dataclasses import dataclass, field
from typing import Any

WIRE_VARINT = 0
WIRE_FIXED64 = 1
WIRE_BYTES = 2
WIRE_FIXED32 = 5

POWERUP_NAMES = {
    0: "LIGHTNESS",
    1: "DRAFTBOOST",
    2: "BONUS_XP_LIGHT",
    3: "BONUS_XP",
    4: "UNDRAFTABLE",
    5: "AERO",
    6: "NINJA",
    7: "STEAMROLLER",
    8: "ANVIL",
    15: None,
}

TURNING_NAMES = {
    0: None,
    1: "RIGHT",
    2: "LEFT",
}

SPORT_NAMES = {
    0: "cycling",
    1: "running",
    2: "rowing",
    3: "sport3",
    4: "sport4",
}

WORLD_NAMES = {
    2: "Richmond",
    6: "Watopia",
    7: "London",
    8: "New York",
    9: "Innsbruck",
    10: "Bologna",
    11: "Yorkshire",
    12: "Crit City",
    13: "Makuri Islands",
    14: "France",
    15: "Paris",
    16: "Gravel Mountain",
    17: "Scotland",
}

HALF_CIRCLE_MICRORAD = 1_000_000.0 * 3.141592653589793
CADENCE_MAX_UHZ = 240.0 * 1_000_000.0 / 60.0


def encode_varint(value: int) -> bytes:
    """Encode an unsigned or signed 64-bit integer as protobuf varint (two's complement for <0)."""
    if value < 0:
        value &= (1 << 64) - 1
    out = bytearray()
    while True:
        byte = value & 0x7F
        value >>= 7
        if value:
            out.append(byte | 0x80)
        else:
            out.append(byte)
            break
    return bytes(out)


def decode_varint(buf: bytes | memoryview, pos: int) -> tuple[int, int]:
    """Decode an unsigned 64-bit varint from buf[pos:], returning (value, new_pos)."""
    result = 0
    shift = 0
    length = len(buf)
    while pos < length:
        b = buf[pos]
        pos += 1
        result |= (b & 0x7F) << shift
        if not (b & 0x80):
            return result, pos
        shift += 7
        if shift > 70:
            raise ValueError("Varint too long")
    raise ValueError("Truncated varint")


def to_signed64(u: int) -> int:
    """Convert raw 64-bit varint to signed int64."""
    u &= (1 << 64) - 1
    return u - (1 << 64) if (u & (1 << 63)) else u


def to_signed32(u: int) -> int:
    """Convert raw varint to signed int32."""
    u &= 0xFFFFFFFF
    return u - 0x100000000 if (u & 0x80000000) else u


def zigzag_encode(n: int) -> int:
    return (n << 1) ^ (n >> 63)


def zigzag_decode(u: int) -> int:
    return (u >> 1) ^ -(u & 1)


def encode_tag(field_number: int, wire_type: int) -> bytes:
    return encode_varint((field_number << 3) | wire_type)


def encode_field_varint(field_number: int, value: int | bool | None, *, emit_zero: bool = False) -> bytes:
    if value is None:
        return b""
    iv = int(value)
    if iv == 0 and not emit_zero:
        return b""
    return encode_tag(field_number, WIRE_VARINT) + encode_varint(iv)


def encode_field_sint(field_number: int, value: int | None, *, emit_zero: bool = False) -> bytes:
    if value is None:
        return b""
    if value == 0 and not emit_zero:
        return b""
    return encode_tag(field_number, WIRE_VARINT) + encode_varint(zigzag_encode(int(value)))


def encode_field_float(field_number: int, value: float | None, *, emit_zero: bool = False) -> bytes:
    if value is None:
        return b""
    fv = float(value)
    if fv == 0.0 and not emit_zero:
        return b""
    return encode_tag(field_number, WIRE_FIXED32) + struct.pack("<f", fv)


def encode_field_fixed32(field_number: int, value: int | None, *, emit_zero: bool = False) -> bytes:
    if value is None:
        return b""
    iv = int(value) & 0xFFFFFFFF
    if iv == 0 and not emit_zero:
        return b""
    return encode_tag(field_number, WIRE_FIXED32) + struct.pack("<I", iv)


def encode_field_bytes(field_number: int, value: bytes | str | None, *, emit_empty: bool = False) -> bytes:
    if value is None:
        return b""
    raw = value.encode("utf-8") if isinstance(value, str) else bytes(value)
    if len(raw) == 0 and not emit_empty:
        return b""
    return encode_tag(field_number, WIRE_BYTES) + encode_varint(len(raw)) + raw


def iter_fields(buf: bytes | memoryview):
    """Yield (field_number, wire_type, raw_value) for each protobuf field in buf."""
    view = memoryview(buf)
    pos = 0
    end = len(view)
    while pos < end:
        tag, pos = decode_varint(view, pos)
        field_number = tag >> 3
        wire_type = tag & 0x07
        if field_number == 0:
            raise ValueError("Invalid protobuf field number 0")
        if wire_type == WIRE_VARINT:
            val, pos = decode_varint(view, pos)
            yield field_number, wire_type, val
        elif wire_type == WIRE_FIXED64:
            if pos + 8 > end:
                raise ValueError("Truncated fixed64")
            val = bytes(view[pos : pos + 8])
            pos += 8
            yield field_number, wire_type, val
        elif wire_type == WIRE_BYTES:
            ln, pos = decode_varint(view, pos)
            if pos + ln > end:
                raise ValueError("Truncated length-delimited field")
            val = bytes(view[pos : pos + ln])
            pos += ln
            yield field_number, wire_type, val
        elif wire_type == WIRE_FIXED32:
            if pos + 4 > end:
                raise ValueError("Truncated fixed32")
            val = bytes(view[pos : pos + 4])
            pos += 4
            yield field_number, wire_type, val
        else:
            raise ValueError(f"Unsupported wire type {wire_type}")


def decode_packed_varints(raw: bytes, *, signed: bool = False, zigzag: bool = False) -> list[int]:
    out: list[int] = []
    pos = 0
    end = len(raw)
    while pos < end:
        v, pos = decode_varint(raw, pos)
        if zigzag:
            v = zigzag_decode(v)
        elif signed:
            v = to_signed64(v)
        out.append(v)
    return out


# ---------------------------------------------------------------------------
# Zwift Protobuf Messages (field numbers verified against sauce_zwift.proto)
# ---------------------------------------------------------------------------


@dataclass
class LoginRequest:
    aes_key: bytes
    use_computed_economy_config: bool = True
    recompute_economy_config: bool = False
    xp_table_version: int = 0

    def encode(self) -> bytes:
        parts = [
            encode_field_bytes(2, self.aes_key, emit_empty=True),
            encode_field_varint(3, self.use_computed_economy_config),
            encode_field_varint(4, self.recompute_economy_config),
            encode_field_varint(6, self.xp_table_version),
        ]
        return b"".join(parts)

    @classmethod
    def decode(cls, buf: bytes) -> LoginRequest:
        aes_key = b""
        use_comp = False
        recomp = False
        xp_ver = 0
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 2 and wtype == WIRE_BYTES:
                aes_key = val
            elif fnum == 3 and wtype == WIRE_VARINT:
                use_comp = bool(val)
            elif fnum == 4 and wtype == WIRE_VARINT:
                recomp = bool(val)
            elif fnum == 6 and wtype == WIRE_VARINT:
                xp_ver = int(val)
        return cls(
            aes_key=aes_key,
            use_computed_economy_config=use_comp,
            recompute_economy_config=recomp,
            xp_table_version=xp_ver,
        )


@dataclass
class TCPServer:
    host: str = ""
    port: int = 0
    realm: int = 0
    course_id: int = 0
    secure_port: int = 0

    def encode(self) -> bytes:
        return b"".join([
            encode_field_bytes(1, self.host),
            encode_field_varint(2, self.port),
            encode_field_varint(3, self.realm),
            encode_field_varint(4, self.course_id),
            encode_field_varint(5, self.secure_port),
        ])

    @classmethod
    def decode(cls, buf: bytes) -> TCPServer:
        obj = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_BYTES:
                obj.host = val.decode("utf-8", errors="replace")
            elif fnum == 2 and wtype == WIRE_VARINT:
                obj.port = to_signed32(val)
            elif fnum == 3 and wtype == WIRE_VARINT:
                obj.realm = to_signed32(val)
            elif fnum == 4 and wtype == WIRE_VARINT:
                obj.course_id = to_signed32(val)
            elif fnum == 5 and wtype == WIRE_VARINT:
                obj.secure_port = to_signed32(val)
        return obj


@dataclass
class TCPConfig:
    servers: list[TCPServer] = field(default_factory=list)
    force_reconnect: bool = False

    def encode(self) -> bytes:
        parts = [encode_field_bytes(1, s.encode(), emit_empty=True) for s in self.servers]
        parts.append(encode_field_varint(2, self.force_reconnect))
        return b"".join(parts)

    @classmethod
    def decode(cls, buf: bytes) -> TCPConfig:
        obj = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_BYTES:
                obj.servers.append(TCPServer.decode(val))
            elif fnum == 2 and wtype == WIRE_VARINT:
                obj.force_reconnect = bool(val)
        return obj


@dataclass
class SessionInfo:
    relay_url: str = ""
    time: int = 0
    tcp_config: TCPConfig = field(default_factory=TCPConfig)
    max_segment_subs: int = 0

    def encode(self) -> bytes:
        return b"".join([
            encode_field_bytes(1, self.relay_url),
            encode_field_varint(3, self.time),
            encode_field_bytes(4, self.tcp_config.encode()),
            encode_field_varint(5, self.max_segment_subs),
        ])

    @classmethod
    def decode(cls, buf: bytes) -> SessionInfo:
        obj = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_BYTES:
                obj.relay_url = val.decode("utf-8", errors="replace")
            elif fnum == 3 and wtype == WIRE_VARINT:
                obj.time = int(val)
            elif fnum == 4 and wtype == WIRE_BYTES:
                obj.tcp_config = TCPConfig.decode(val)
            elif fnum == 5 and wtype == WIRE_VARINT:
                obj.max_segment_subs = to_signed32(val)
        return obj


@dataclass
class LoginResponse:
    session_id: str = ""
    session: SessionInfo = field(default_factory=SessionInfo)
    relay_session_id: int = 0
    expiration: int = 0

    def encode(self) -> bytes:
        return b"".join([
            encode_field_bytes(1, self.session_id),
            encode_field_bytes(2, self.session.encode()),
            encode_field_varint(3, self.relay_session_id),
            encode_field_varint(4, self.expiration),
        ])

    @classmethod
    def decode(cls, buf: bytes) -> LoginResponse:
        obj = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_BYTES:
                obj.session_id = val.decode("utf-8", errors="replace")
            elif fnum == 2 and wtype == WIRE_BYTES:
                obj.session = SessionInfo.decode(val)
            elif fnum == 3 and wtype == WIRE_VARINT:
                obj.relay_session_id = int(val)
            elif fnum == 4 and wtype == WIRE_VARINT:
                obj.expiration = int(val)
        return obj


@dataclass
class RelaySessionRenewRequest:
    relay_session_id: int
    aes_key: bytes

    def encode(self) -> bytes:
        return b"".join([
            encode_field_varint(1, self.relay_session_id, emit_zero=True),
            encode_field_bytes(2, self.aes_key, emit_empty=True),
        ])


@dataclass
class RelaySessionRenewResponse:
    relay_session_id: int = 0
    expiration: int = 0

    @classmethod
    def decode(cls, buf: bytes) -> RelaySessionRenewResponse:
        obj = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_VARINT:
                obj.relay_session_id = int(val)
            elif fnum == 2 and wtype == WIRE_VARINT:
                obj.expiration = int(val)
        return obj


@dataclass
class UDPServer:
    realm: int = 0
    course_id: int = 0
    host: str = ""
    port: int = 0
    x_bound: float = 0.0
    y_bound: float = 0.0
    x_bound_min: float = 0.0
    y_bound_min: float = 0.0
    secure_port: int = 3024

    def encode(self) -> bytes:
        return b"".join([
            encode_field_varint(1, self.realm),
            encode_field_varint(2, self.course_id),
            encode_field_bytes(3, self.host),
            encode_field_varint(4, self.port),
            encode_field_float(5, self.x_bound),
            encode_field_float(6, self.y_bound),
            encode_field_float(7, self.x_bound_min),
            encode_field_float(8, self.y_bound_min),
            encode_field_varint(9, self.secure_port),
        ])

    @classmethod
    def decode(cls, buf: bytes) -> UDPServer:
        obj = cls()
        has_secure = False
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_VARINT:
                obj.realm = to_signed32(val)
            elif fnum == 2 and wtype == WIRE_VARINT:
                obj.course_id = to_signed32(val)
            elif fnum == 3 and wtype == WIRE_BYTES:
                obj.host = val.decode("utf-8", errors="replace")
            elif fnum == 4 and wtype == WIRE_VARINT:
                obj.port = to_signed32(val)
            elif fnum == 5 and wtype == WIRE_FIXED32:
                obj.x_bound = struct.unpack("<f", val)[0]
            elif fnum == 6 and wtype == WIRE_FIXED32:
                obj.y_bound = struct.unpack("<f", val)[0]
            elif fnum == 7 and wtype == WIRE_FIXED32:
                obj.x_bound_min = struct.unpack("<f", val)[0]
            elif fnum == 8 and wtype == WIRE_FIXED32:
                obj.y_bound_min = struct.unpack("<f", val)[0]
            elif fnum == 9 and wtype == WIRE_VARINT:
                obj.secure_port = to_signed32(val)
                has_secure = True
        if not has_secure:
            obj.secure_port = 3024
        return obj


@dataclass
class UDPServerVODPool:
    realm: int = 0
    course_id: int = 0
    servers: list[UDPServer] = field(default_factory=list)
    use_first_in_bounds: bool = False

    def encode(self) -> bytes:
        parts = [
            encode_field_varint(1, self.realm),
            encode_field_varint(2, self.course_id),
        ]
        parts.extend(encode_field_bytes(3, s.encode(), emit_empty=True) for s in self.servers)
        parts.append(encode_field_varint(4, self.use_first_in_bounds))
        return b"".join(parts)

    @classmethod
    def decode(cls, buf: bytes) -> UDPServerVODPool:
        obj = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_VARINT:
                obj.realm = to_signed32(val)
            elif fnum == 2 and wtype == WIRE_VARINT:
                obj.course_id = to_signed32(val)
            elif fnum == 3 and wtype == WIRE_BYTES:
                obj.servers.append(UDPServer.decode(val))
            elif fnum == 4 and wtype == WIRE_VARINT:
                obj.use_first_in_bounds = bool(val)
        return obj


@dataclass
class UDPConfigVOD:
    pools: list[UDPServerVODPool] = field(default_factory=list)
    port: int = 3022
    max_player_state_as_of: int = 0
    watching_athlete_id: int = 0
    watching_x: float = 0.0
    watching_y: float = 0.0
    secure_port: int = 3024
    portal_pools: list[UDPServerVODPool] = field(default_factory=list)

    def encode(self) -> bytes:
        parts = [encode_field_bytes(1, p.encode(), emit_empty=True) for p in self.pools]
        parts.extend([
            encode_field_varint(2, self.port),
            encode_field_varint(3, self.max_player_state_as_of),
            encode_field_varint(4, self.watching_athlete_id),
            encode_field_float(5, self.watching_x),
            encode_field_float(6, self.watching_y),
            encode_field_varint(7, self.secure_port),
        ])
        parts.extend(encode_field_bytes(8, p.encode(), emit_empty=True) for p in self.portal_pools)
        return b"".join(parts)

    @classmethod
    def decode(cls, buf: bytes) -> UDPConfigVOD:
        obj = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_BYTES:
                obj.pools.append(UDPServerVODPool.decode(val))
            elif fnum == 2 and wtype == WIRE_VARINT:
                obj.port = to_signed32(val)
            elif fnum == 3 and wtype == WIRE_VARINT:
                obj.max_player_state_as_of = to_signed64(val)
            elif fnum == 4 and wtype == WIRE_VARINT:
                obj.watching_athlete_id = to_signed32(val)
            elif fnum == 5 and wtype == WIRE_FIXED32:
                obj.watching_x = struct.unpack("<f", val)[0]
            elif fnum == 6 and wtype == WIRE_FIXED32:
                obj.watching_y = struct.unpack("<f", val)[0]
            elif fnum == 7 and wtype == WIRE_VARINT:
                obj.secure_port = to_signed32(val)
            elif fnum == 8 and wtype == WIRE_BYTES:
                obj.portal_pools.append(UDPServerVODPool.decode(val))
        return obj


def decode_player_state_flags1(bits: int) -> dict[str, Any]:
    return {
        "power_meter": bool(bits & 0b1),
        "companion_app": bool(bits & 0b10),
        "reverse": not bool(bits & 0b100),
        "u_turn": bool(bits & 0b1000),
        "aux_course_id": (bits >> 16) & 0xFF,
        "rideons": (bits >> 24) & 0xFF,
    }


def decode_player_state_flags2(bits: int) -> dict[str, Any]:
    return {
        "active_powerup": POWERUP_NAMES.get(bits & 0xF),
        "turning": TURNING_NAMES.get((bits >> 4) & 0x3),
        "turn_choice": (bits >> 6) & 0x3,
        "road_id": (bits >> 8) & 0xFFFF,
    }


def encode_player_state_flags2(*, road_id: int = 0, active_powerup: int = 0xF) -> int:
    return ((road_id & 0xFFFF) << 8) | (active_powerup & 0xF)


@dataclass
class PlayerState:
    athlete_id: int = 0
    world_time: int = 0
    distance: int = 0
    road_time: int = 0
    laps: int = 0
    raw_speed: int = 0
    road_position: int = 0
    raw_cadence: int = 0
    draft: int = 0
    heartrate: int = 0
    power: int = 0
    raw_heading: int = 0
    lean: int = 0
    climbing: int = 0
    time: int = 0
    flags1: int = 0
    flags2: int = 0
    progress_raw: int = 0
    just_watching: bool = False
    mw_hours: int = 0
    x: float = 0.0
    z: float = 0.0  # altitude (field 26 in proto)
    y: float = 0.0  # planar y (field 27 in proto)
    watching_athlete_id: int = 0
    event_subgroup_id: int = 0
    sport: int = 0
    time_gap: int = 0
    event_distance_cm: float = 0.0
    course_id: int = 0
    route_id: int = 0
    portal: bool = False

    # Derived fields populated on decode/compute
    speed_kmh: float = 0.0
    cadence: int = 0
    heading_deg: float = 0.0
    kj: float = 0.0
    road_id: int = 0
    reverse: bool = False
    active_powerup: str | None = None
    road_completion: int = 0
    rideons: int = 0
    workout_zone: int | None = None

    def finalize_derived(self) -> PlayerState:
        f1 = decode_player_state_flags1(self.flags1)
        f2 = decode_player_state_flags2(self.flags2)
        self.reverse = f1["reverse"]
        self.rideons = int(f1["rideons"])
        self.road_id = f2["road_id"]
        self.active_powerup = f2["active_powerup"]
        self.workout_zone = (self.progress_raw & 0xF) or None
        self.speed_kmh = self.raw_speed / 1_000_000.0
        if self.raw_cadence and 0 < self.raw_cadence < CADENCE_MAX_UHZ:
            self.cadence = round(self.raw_cadence * 6e-5)
        else:
            self.cadence = 0
        self.heading_deg = (((self.raw_heading + HALF_CIRCLE_MICRORAD) / (2.0 * HALF_CIRCLE_MICRORAD)) * 360.0) % 360.0
        self.kj = self.mw_hours * 0.0036
        self.road_completion = (1_005_000 - self.road_time) if self.reverse else (self.road_time - 5_000)
        return self

    def encode(self) -> bytes:
        return b"".join([
            encode_field_varint(1, self.athlete_id),
            encode_field_varint(2, self.world_time),
            encode_field_varint(3, self.distance),
            encode_field_varint(4, self.road_time),
            encode_field_varint(5, self.laps),
            encode_field_varint(6, self.raw_speed),
            encode_field_varint(8, self.road_position),
            encode_field_varint(9, self.raw_cadence),
            encode_field_varint(10, self.draft),
            encode_field_varint(11, self.heartrate),
            encode_field_varint(12, self.power),
            encode_field_varint(13, self.raw_heading),
            encode_field_varint(14, self.lean),
            encode_field_varint(15, self.climbing),
            encode_field_varint(16, self.time),
            encode_field_varint(19, self.flags1),
            encode_field_varint(20, self.flags2),
            encode_field_varint(21, self.progress_raw),
            encode_field_varint(23, self.just_watching),
            encode_field_varint(24, self.mw_hours),
            encode_field_float(25, self.x, emit_zero=True),
            encode_field_float(26, self.z, emit_zero=True),
            encode_field_float(27, self.y, emit_zero=True),
            encode_field_varint(28, self.watching_athlete_id),
            encode_field_varint(29, self.event_subgroup_id),
            encode_field_varint(31, self.sport),
            encode_field_varint(33, self.time_gap),
            encode_field_float(34, self.event_distance_cm),
            encode_field_varint(35, self.course_id),
            encode_field_varint(39, self.route_id),
            encode_field_varint(43, self.portal),
        ])

    @classmethod
    def decode(cls, buf: bytes) -> PlayerState:
        ps = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_VARINT:
                ps.athlete_id = to_signed32(val)
            elif fnum == 2 and wtype == WIRE_VARINT:
                ps.world_time = int(val)
            elif fnum == 3 and wtype == WIRE_VARINT:
                ps.distance = to_signed32(val)
            elif fnum == 4 and wtype == WIRE_VARINT:
                ps.road_time = to_signed32(val)
            elif fnum == 5 and wtype == WIRE_VARINT:
                ps.laps = to_signed32(val)
            elif fnum == 6 and wtype == WIRE_VARINT:
                ps.raw_speed = to_signed32(val)
            elif fnum == 8 and wtype == WIRE_VARINT:
                ps.road_position = to_signed32(val)
            elif fnum == 9 and wtype == WIRE_VARINT:
                ps.raw_cadence = to_signed32(val)
            elif fnum == 10 and wtype == WIRE_VARINT:
                ps.draft = to_signed32(val)
            elif fnum == 11 and wtype == WIRE_VARINT:
                ps.heartrate = to_signed32(val)
            elif fnum == 12 and wtype == WIRE_VARINT:
                ps.power = to_signed32(val)
            elif fnum == 13 and wtype == WIRE_VARINT:
                ps.raw_heading = to_signed32(val)
            elif fnum == 14 and wtype == WIRE_VARINT:
                ps.lean = to_signed32(val)
            elif fnum == 15 and wtype == WIRE_VARINT:
                ps.climbing = to_signed32(val)
            elif fnum == 16 and wtype == WIRE_VARINT:
                ps.time = to_signed32(val)
            elif fnum == 19 and wtype == WIRE_VARINT:
                ps.flags1 = val & 0xFFFFFFFF
            elif fnum == 20 and wtype == WIRE_VARINT:
                ps.flags2 = val & 0xFFFFFFFF
            elif fnum == 21 and wtype == WIRE_VARINT:
                ps.progress_raw = val & 0xFFFFFFFF
            elif fnum == 23 and wtype == WIRE_VARINT:
                ps.just_watching = bool(val)
            elif fnum == 24 and wtype == WIRE_VARINT:
                ps.mw_hours = to_signed32(val)
            elif fnum == 25 and wtype == WIRE_FIXED32:
                ps.x = struct.unpack("<f", val)[0]
            elif fnum == 26 and wtype == WIRE_FIXED32:
                ps.z = struct.unpack("<f", val)[0]
            elif fnum == 27 and wtype == WIRE_FIXED32:
                ps.y = struct.unpack("<f", val)[0]
            elif fnum == 28 and wtype == WIRE_VARINT:
                ps.watching_athlete_id = to_signed32(val)
            elif fnum == 29 and wtype == WIRE_VARINT:
                ps.event_subgroup_id = to_signed32(val)
            elif fnum == 31 and wtype == WIRE_VARINT:
                ps.sport = to_signed32(val)
            elif fnum == 33 and wtype == WIRE_VARINT:
                ps.time_gap = to_signed32(val)
            elif fnum == 34 and wtype == WIRE_FIXED32:
                ps.event_distance_cm = struct.unpack("<f", val)[0]
            elif fnum == 35 and wtype == WIRE_VARINT:
                ps.course_id = to_signed32(val)
            elif fnum == 39 and wtype == WIRE_VARINT:
                ps.route_id = val & 0xFFFFFFFF
            elif fnum == 43 and wtype == WIRE_VARINT:
                ps.portal = bool(val)
        return ps.finalize_derived()


@dataclass
class PlayerPlacement:
    athlete_id: int = 0
    distance_covered: float = 0.0
    time_gap_to_leader_ms: int = 0
    position: int = 0

    def encode(self) -> bytes:
        return b"".join([
            encode_field_varint(1, self.athlete_id),
            encode_field_float(2, self.distance_covered),
            encode_field_varint(3, self.time_gap_to_leader_ms),
            encode_field_varint(4, self.position),
        ])

    @classmethod
    def decode(cls, buf: bytes) -> PlayerPlacement:
        pp = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_VARINT:
                pp.athlete_id = to_signed32(val)
            elif fnum == 2 and wtype == WIRE_FIXED32:
                pp.distance_covered = struct.unpack("<f", val)[0]
            elif fnum == 3 and wtype == WIRE_VARINT:
                pp.time_gap_to_leader_ms = to_signed32(val)
            elif fnum == 4 and wtype == WIRE_VARINT:
                pp.position = to_signed32(val)
        return pp


@dataclass
class EventPositions:
    position: int = 0
    players1: list[PlayerPlacement] = field(default_factory=list)
    players3: list[PlayerPlacement] = field(default_factory=list)
    players4: list[PlayerPlacement] = field(default_factory=list)
    active_athlete_count: int = 0
    watching_athlete_id: int = 0
    watching_time_gap_to_leader_ms: int = 0

    def encode(self) -> bytes:
        parts = [encode_field_varint(1, self.position)]
        parts.extend(encode_field_bytes(2, p.encode(), emit_empty=True) for p in self.players1)
        parts.extend(encode_field_bytes(4, p.encode(), emit_empty=True) for p in self.players3)
        parts.extend(encode_field_bytes(5, p.encode(), emit_empty=True) for p in self.players4)
        parts.extend([
            encode_field_varint(6, self.active_athlete_count),
            encode_field_varint(7, self.watching_athlete_id),
            encode_field_varint(8, self.watching_time_gap_to_leader_ms),
        ])
        return b"".join(parts)

    @classmethod
    def decode(cls, buf: bytes) -> EventPositions:
        ep = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_VARINT:
                ep.position = to_signed32(val)
            elif fnum == 2 and wtype == WIRE_BYTES:
                ep.players1.append(PlayerPlacement.decode(val))
            elif fnum == 4 and wtype == WIRE_BYTES:
                ep.players3.append(PlayerPlacement.decode(val))
            elif fnum == 5 and wtype == WIRE_BYTES:
                ep.players4.append(PlayerPlacement.decode(val))
            elif fnum == 6 and wtype == WIRE_VARINT:
                ep.active_athlete_count = to_signed32(val)
            elif fnum == 7 and wtype == WIRE_VARINT:
                ep.watching_athlete_id = to_signed32(val)
            elif fnum == 8 and wtype == WIRE_VARINT:
                ep.watching_time_gap_to_leader_ms = to_signed32(val)
        return ep


@dataclass
class SocialPlayerAction:
    player_id: int = 0
    to_player_id: int = 0
    spa_type: int = 0
    first_name: str = ""
    last_name: str = ""
    message: str = ""
    country_code: int = 0
    event_subgroup: int = 0

    def encode(self) -> bytes:
        return b"".join([
            encode_field_varint(1, self.player_id),
            encode_field_varint(2, self.to_player_id),
            encode_field_varint(3, self.spa_type),
            encode_field_bytes(4, self.first_name),
            encode_field_bytes(5, self.last_name),
            encode_field_bytes(6, self.message),
            encode_field_varint(8, self.country_code),
            encode_field_varint(11, self.event_subgroup),
        ])

    @classmethod
    def decode(cls, buf: bytes) -> SocialPlayerAction:
        spa = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_VARINT:
                spa.player_id = to_signed64(val)
            elif fnum == 2 and wtype == WIRE_VARINT:
                spa.to_player_id = to_signed64(val)
            elif fnum == 3 and wtype == WIRE_VARINT:
                spa.spa_type = to_signed32(val)
            elif fnum == 4 and wtype == WIRE_BYTES:
                spa.first_name = val.decode("utf-8", errors="replace")
            elif fnum == 5 and wtype == WIRE_BYTES:
                spa.last_name = val.decode("utf-8", errors="replace")
            elif fnum == 6 and wtype == WIRE_BYTES:
                spa.message = val.decode("utf-8", errors="replace")
            elif fnum == 8 and wtype == WIRE_VARINT:
                spa.country_code = to_signed32(val)
            elif fnum == 11 and wtype == WIRE_VARINT:
                spa.event_subgroup = to_signed64(val)
        return spa


@dataclass
class RideOn:
    from_id: int = 0
    to_id: int = 0
    first_name: str = ""
    last_name: str = ""
    country_code: int = 0

    def encode(self) -> bytes:
        return b"".join([
            encode_field_varint(1, self.from_id),
            encode_field_varint(2, self.to_id),
            encode_field_bytes(3, self.first_name),
            encode_field_bytes(4, self.last_name),
            encode_field_varint(5, self.country_code),
        ])

    @classmethod
    def decode(cls, buf: bytes) -> RideOn:
        ro = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_VARINT:
                ro.from_id = to_signed32(val)
            elif fnum == 2 and wtype == WIRE_VARINT:
                ro.to_id = to_signed32(val)
            elif fnum == 3 and wtype == WIRE_BYTES:
                ro.first_name = val.decode("utf-8", errors="replace")
            elif fnum == 4 and wtype == WIRE_BYTES:
                ro.last_name = val.decode("utf-8", errors="replace")
            elif fnum == 5 and wtype == WIRE_VARINT:
                ro.country_code = to_signed32(val)
        return ro


def decode_world_update_event(wu: WorldUpdate) -> dict[str, Any] | None:
    """Decode SocialPlayerAction (chat, type=5) or RideOn (type=4) WorldUpdates."""
    if not wu.payload:
        return None
    if wu.payload_type == 5:
        spa = SocialPlayerAction.decode(wu.payload)
        if not spa.message and spa.spa_type != 2:
            return None
        name = f"{spa.first_name} {spa.last_name}".strip() or f"Rider {spa.player_id}"
        if spa.spa_type == 2:
            return {
                "type": "rideon",
                "from_id": int(spa.player_id),
                "to_id": int(spa.to_player_id),
                "name": name,
                "country_code": spa.country_code,
            }
        return {
            "type": "chat",
            "player_id": int(spa.player_id),
            "to_player_id": int(spa.to_player_id),
            "name": name,
            "message": spa.message,
            "country_code": spa.country_code,
            "event_subgroup": int(spa.event_subgroup),
        }
    if wu.payload_type == 4:
        ro = RideOn.decode(wu.payload)
        name = f"{ro.first_name} {ro.last_name}".strip() or f"Rider {ro.from_id}"
        return {
            "type": "rideon",
            "from_id": int(ro.from_id),
            "to_id": int(ro.to_id),
            "name": name,
            "country_code": ro.country_code,
        }
    return None


@dataclass
class WorldUpdate:
    realm: int = 0
    payload_type: int = 0
    payload: bytes = b""
    ts: int = 0
    course_id: int = 0

    @classmethod
    def decode(cls, buf: bytes) -> WorldUpdate:
        wu = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 2 and wtype == WIRE_VARINT:
                wu.realm = to_signed32(val)
            elif fnum == 3 and wtype == WIRE_VARINT:
                wu.payload_type = to_signed32(val)
            elif fnum == 4 and wtype == WIRE_BYTES:
                wu.payload = val
            elif fnum == 14 and wtype == WIRE_VARINT:
                wu.ts = int(val)
            elif fnum == 15 and wtype == WIRE_VARINT:
                wu.course_id = to_signed32(val)
        return wu


@dataclass
class ClientToServer:
    realm: int = 1
    athlete_id: int = 0
    world_time: int | None = None
    seqno: int = 0
    state: PlayerState | None = None
    largest_wa_ts: int = 0

    def encode(self) -> bytes:
        parts = [
            encode_field_varint(1, self.realm),
            encode_field_varint(2, self.athlete_id),
            encode_field_varint(3, self.world_time, emit_zero=(self.world_time is not None)),
            encode_field_varint(4, self.seqno),
        ]
        if self.state is not None:
            parts.append(encode_field_bytes(7, self.state.encode(), emit_empty=True))
        parts.append(encode_field_varint(13, self.largest_wa_ts))
        return b"".join(parts)

    @classmethod
    def decode(cls, buf: bytes) -> ClientToServer:
        cts = cls(realm=0)
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_VARINT:
                cts.realm = to_signed32(val)
            elif fnum == 2 and wtype == WIRE_VARINT:
                cts.athlete_id = to_signed32(val)
            elif fnum == 3 and wtype == WIRE_VARINT:
                cts.world_time = to_signed64(val)
            elif fnum == 4 and wtype == WIRE_VARINT:
                cts.seqno = to_signed32(val)
            elif fnum == 7 and wtype == WIRE_BYTES:
                cts.state = PlayerState.decode(val)
            elif fnum == 13 and wtype == WIRE_VARINT:
                cts.largest_wa_ts = to_signed64(val)
        return cts


@dataclass
class ServerToClient:
    realm: int = 0
    athlete_id: int = 0
    world_time: int = 0
    seqno: int = 0
    ack_seqno: int = 0
    player_states: list[PlayerState] = field(default_factory=list)
    world_updates: list[WorldUpdate] = field(default_factory=list)
    athlete_count: int = 0
    msg_count: int = 0
    msg: int = 0
    multiple_logins: bool = False
    event_positions: EventPositions | None = None
    udp_config_vod: UDPConfigVOD | None = None
    tcp_config: TCPConfig | None = None

    def encode(self) -> bytes:
        parts = [
            encode_field_varint(1, self.realm),
            encode_field_varint(2, self.athlete_id),
            encode_field_varint(3, self.world_time),
            encode_field_varint(4, self.seqno),
            encode_field_varint(5, self.ack_seqno),
        ]
        for ps in self.player_states:
            parts.append(encode_field_bytes(8, ps.encode(), emit_empty=True))
        parts.extend([
            encode_field_varint(14, self.athlete_count),
            encode_field_varint(18, self.msg_count),
            encode_field_varint(19, self.msg),
            encode_field_varint(20, self.multiple_logins),
        ])
        if self.event_positions is not None:
            parts.append(encode_field_bytes(23, self.event_positions.encode(), emit_empty=True))
        if self.udp_config_vod is not None:
            parts.append(encode_field_bytes(25, self.udp_config_vod.encode(), emit_empty=True))
        if self.tcp_config is not None:
            parts.append(encode_field_bytes(29, self.tcp_config.encode(), emit_empty=True))
        return b"".join(parts)

    @classmethod
    def decode(cls, buf: bytes) -> ServerToClient:
        stc = cls()
        for fnum, wtype, val in iter_fields(buf):
            if fnum == 1 and wtype == WIRE_VARINT:
                stc.realm = to_signed32(val)
            elif fnum == 2 and wtype == WIRE_VARINT:
                stc.athlete_id = to_signed32(val)
            elif fnum == 3 and wtype == WIRE_VARINT:
                stc.world_time = int(val)
            elif fnum == 4 and wtype == WIRE_VARINT:
                stc.seqno = to_signed32(val)
            elif fnum == 5 and wtype == WIRE_VARINT:
                stc.ack_seqno = to_signed32(val)
            elif fnum in (8, 28) and wtype == WIRE_BYTES:
                stc.player_states.append(PlayerState.decode(val))
            elif fnum == 9 and wtype == WIRE_BYTES:
                stc.world_updates.append(WorldUpdate.decode(val))
            elif fnum == 14 and wtype == WIRE_VARINT:
                stc.athlete_count = to_signed32(val)
            elif fnum == 18 and wtype == WIRE_VARINT:
                stc.msg_count = to_signed32(val)
            elif fnum == 19 and wtype == WIRE_VARINT:
                stc.msg = to_signed32(val)
            elif fnum == 20 and wtype == WIRE_VARINT:
                stc.multiple_logins = bool(val)
            elif fnum == 23 and wtype == WIRE_BYTES:
                stc.event_positions = EventPositions.decode(val)
            elif fnum == 25 and wtype == WIRE_BYTES:
                stc.udp_config_vod = UDPConfigVOD.decode(val)
            elif fnum == 29 and wtype == WIRE_BYTES:
                stc.tcp_config = TCPConfig.decode(val)
        return stc
