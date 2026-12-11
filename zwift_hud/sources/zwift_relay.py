"""Zwift live relay monitor client using a secondary free Zwift account."""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging
import os
import struct
import time
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlencode

import aiohttp
from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from zwift_hud.proto import (
    WORLD_NAMES,
    ClientToServer,
    EventPositions,
    LoginRequest,
    LoginResponse,
    PlayerState,
    RelaySessionRenewRequest,
    RelaySessionRenewResponse,
    ServerToClient,
    UDPConfigVOD,
    UDPServer,
    UDPServerVODPool,
    decode_world_update_event,
)

log = logging.getLogger(__name__)

ZWIFT_EPOCH_MS = 1414016074400
DEFAULT_REST_HOST = "secure.zwift.com"
DEFAULT_RELAY_HOST = "us-or-rly101.zwift.com"
REALM = 1

USER_AGENT = "CNL/3.44.0 (Darwin Kernel 23.2.0) zwift/1.0.122968 game/1.54.0 curl/8.4.0"

FLAG_SEQNO = 1
FLAG_CONN_ID = 2
FLAG_RELAY_ID = 4

DEVICE_GAME = 1
CHANNEL_UDP_CLIENT = 1
CHANNEL_UDP_SERVER = 2
CHANNEL_TCP_CLIENT = 3
CHANNEL_TCP_SERVER = 4


class WorldClock:
    """Tracks Zwift server worldTime relative to local wall clock."""

    def __init__(self) -> None:
        self.offset_ms: int = 0

    def now_world_ms(self) -> int:
        return int(time.time() * 1000) + self.offset_ms - ZWIFT_EPOCH_MS

    def server_now_ms(self) -> int:
        return int(time.time() * 1000) + self.offset_ms


class RelayIV:
    """12-byte GCM IV builder matching Zwift's TCP/UDP relay framing."""

    def __init__(self, device_type: int, channel_type: int, conn_id: int) -> None:
        self.device_type = device_type
        self.channel_type = channel_type
        self.conn_id = conn_id & 0xFFFF
        self.seqno = 0
        self._prefix = struct.pack(">HHHH", 0, device_type, channel_type, self.conn_id)

    def to_bytes(self, seqno: int | None = None) -> bytes:
        s = self.seqno if seqno is None else seqno
        return self._prefix + struct.pack(">I", s & 0xFFFFFFFF)


class RelayChannelCrypto:
    """Encrypts/decrypts Zwift TCP/UDP relay packets using AES-128-GCM (4-byte tag)."""

    def __init__(self, aes_key: bytes, relay_id: int, conn_id: int, *, protocol: str) -> None:
        if len(aes_key) != 16:
            raise ValueError("AES-128 key must be 16 bytes")
        self.aes_key = aes_key
        self.relay_id = relay_id & 0xFFFFFFFF
        self.conn_id = conn_id & 0xFFFF
        self.protocol = protocol
        if protocol == "tcp":
            self.send_iv = RelayIV(DEVICE_GAME, CHANNEL_TCP_CLIENT, self.conn_id)
            self.recv_iv = RelayIV(DEVICE_GAME, CHANNEL_TCP_SERVER, self.conn_id)
        elif protocol == "udp":
            self.send_iv = RelayIV(DEVICE_GAME, CHANNEL_UDP_CLIENT, self.conn_id)
            self.recv_iv = RelayIV(DEVICE_GAME, CHANNEL_UDP_SERVER, self.conn_id)
        else:
            raise ValueError(f"Unsupported protocol {protocol}")
        self._cts_seqno = 1

    def encode_header(self, *, hello: bool = False, force_seq: bool = False) -> bytes:
        flags = 0
        buf = bytearray(1)
        if hello:
            flags |= FLAG_RELAY_ID | FLAG_CONN_ID
            buf += struct.pack(">IH", self.relay_id, self.conn_id)
        if (hello and self.send_iv.seqno) or force_seq:
            flags |= FLAG_SEQNO
            buf += struct.pack(">I", self.send_iv.seqno)
        buf[0] = flags
        return bytes(buf)

    def encrypt_payload(self, plaintext: bytes, *, hello: bool = False, force_seq: bool = False) -> bytes:
        header = self.encode_header(hello=hello, force_seq=force_seq)
        iv = self.send_iv.to_bytes()
        enc = Cipher(algorithms.AES(self.aes_key), modes.GCM(iv)).encryptor()
        enc.authenticate_additional_data(header)
        ct = enc.update(plaintext) + enc.finalize()
        tag4 = enc.tag[:4]
        self.send_iv.seqno = (self.send_iv.seqno + 1) & 0xFFFFFFFF
        return header + ct + tag4

    def pack_tcp(self, cts: ClientToServer, *, hello: bool = False) -> bytes:
        cts.seqno = self._cts_seqno
        self._cts_seqno += 1
        prefix = bytes([2, 0 if hello else 1])
        body = self.encrypt_payload(prefix + cts.encode(), hello=hello, force_seq=False)
        return struct.pack(">H", len(body)) + body

    def pack_udp(self, cts: ClientToServer, *, hello: bool = False) -> bytes:
        cts.seqno = self._cts_seqno
        self._cts_seqno += 1
        prefix = b"\x01"
        return self.encrypt_payload(prefix + cts.encode(), hello=hello, force_seq=True)

    def decrypt_packet(self, data: bytes) -> bytes:
        if len(data) < 5:
            raise ValueError("Packet too short")
        flags = data[0]
        offt = 1
        if flags & FLAG_RELAY_ID:
            relay_id = struct.unpack_from(">I", data, offt)[0]
            if relay_id != self.relay_id:
                raise ValueError(f"Relay ID mismatch: {relay_id} != {self.relay_id}")
            offt += 4
        if flags & FLAG_CONN_ID:
            conn_id = struct.unpack_from(">H", data, offt)[0]
            if conn_id != self.conn_id:
                raise ValueError(f"Conn ID mismatch: {conn_id} != {self.conn_id}")
            offt += 2
        seqno = self.recv_iv.seqno
        if flags & FLAG_SEQNO:
            seqno = struct.unpack_from(">I", data, offt)[0]
            offt += 4
        if len(data) < offt + 4:
            raise ValueError("Packet missing auth tag")
        aad = data[:offt]
        ciphertext = data[offt:-4]
        tag4 = data[-4:]
        iv = self.recv_iv.to_bytes(seqno)
        dec = Cipher(
            algorithms.AES(self.aes_key),
            modes.GCM(iv, tag4, min_tag_length=4),
        ).decryptor()
        dec.authenticate_additional_data(aad)
        plain = dec.update(ciphertext) + dec.finalize()
        self.recv_iv.seqno = (seqno + 1) & 0xFFFFFFFF
        return plain


class ZwiftRestClient:
    """Async Zwift OAuth + REST / Protobuf API client."""

    def __init__(self, session: aiohttp.ClientSession, rest_host: str = DEFAULT_REST_HOST) -> None:
        self.http = session
        self.rest_host = rest_host
        self.relay_host = DEFAULT_RELAY_HOST
        self.access_token: str = ""
        self.refresh_token: str = ""
        self.expires_at: float = 0.0
        self.refresh_expires_at: float = 0.0
        self.profile: dict[str, Any] = {}

    def _base_headers(self) -> dict[str, str]:
        return {
            "Platform": "OSX",
            "Source": "Game Client",
            "User-Agent": USER_AGENT,
        }

    async def authenticate(self, username: str, password: str) -> dict[str, Any]:
        url = f"https://{self.rest_host}/auth/realms/zwift/protocol/openid-connect/token"
        data = urlencode({
            "client_id": "Zwift Game Client",
            "grant_type": "password",
            "username": username,
            "password": password,
        })
        headers = {
            **self._base_headers(),
            "Content-Type": "application/x-www-form-urlencoded",
            "Accept": "application/json",
        }
        async with self.http.post(url, data=data, headers=headers) as resp:
            payload = await resp.json()
            if resp.status != 200:
                raise RuntimeError(payload.get("error_description") or f"Zwift auth failed ({resp.status})")
        self._apply_token_resp(payload)
        self.profile = await self.get_profile("me") or {}
        return self.profile

    def _apply_token_resp(self, payload: dict[str, Any]) -> None:
        now = time.time()
        self.access_token = payload["access_token"]
        self.refresh_token = payload.get("refresh_token", "")
        self.expires_at = now + float(payload.get("expires_in", 300)) - 15.0
        self.refresh_expires_at = now + float(payload.get("refresh_expires_in", 1800)) - 30.0

    async def ensure_token(self) -> str:
        now = time.time()
        if self.access_token and now < self.expires_at:
            return self.access_token
        if self.refresh_token and now < self.refresh_expires_at:
            url = f"https://{self.rest_host}/auth/realms/zwift/protocol/openid-connect/token"
            data = urlencode({
                "client_id": "Zwift Game Client",
                "grant_type": "refresh_token",
                "refresh_token": self.refresh_token,
            })
            headers = {
                **self._base_headers(),
                "Content-Type": "application/x-www-form-urlencoded",
                "Accept": "application/json",
            }
            async with self.http.post(url, data=data, headers=headers) as resp:
                payload = await resp.json()
                if resp.status == 200 and "access_token" in payload:
                    self._apply_token_resp(payload)
                    return self.access_token
        raise RuntimeError("Zwift token expired and could not be refreshed")

    async def request_bytes(
        self,
        path: str,
        *,
        method: str = "GET",
        body: bytes | None = None,
        accept: str = "application/x-protobuf-lite",
        content_type: str | None = None,
    ) -> tuple[int, bytes]:
        token = await self.ensure_token()
        url = f"https://{self.relay_host}/{path.lstrip('/')}"
        headers = {
            **self._base_headers(),
            "Authorization": f"Bearer {token}",
            "Accept": accept,
        }
        if content_type:
            headers["Content-Type"] = content_type
        async with self.http.request(method, url, data=body, headers=headers) as resp:
            raw = await resp.read()
            return resp.status, raw

    async def login_relay(self, aes_key: bytes) -> LoginResponse:
        req = LoginRequest(aes_key=aes_key).encode()
        status, raw = await self.request_bytes(
            "/api/users/login",
            method="POST",
            body=req,
            accept="application/x-protobuf-lite",
            content_type="application/x-protobuf-lite; version=2.0",
        )
        if status != 200:
            raise RuntimeError(f"/api/users/login failed with HTTP {status}")
        return LoginResponse.decode(raw)

    async def renew_relay(self, relay_session_id: int, aes_key: bytes) -> RelaySessionRenewResponse:
        req = RelaySessionRenewRequest(relay_session_id=relay_session_id, aes_key=aes_key).encode()
        status, raw = await self.request_bytes(
            "/relay/session/renew",
            method="POST",
            body=req,
            accept="application/x-protobuf-lite",
            content_type="application/x-protobuf-lite; version=2.0",
        )
        if status != 200:
            raise RuntimeError(f"/relay/session/renew failed with HTTP {status}")
        return RelaySessionRenewResponse.decode(raw)

    async def get_player_state(self, athlete_id: int) -> PlayerState | None:
        status, raw = await self.request_bytes(
            f"/relay/worlds/1/players/{athlete_id}",
            accept="application/x-protobuf-lite",
        )
        if status == 404:
            return None
        if status != 200:
            raise RuntimeError(f"get_player_state({athlete_id}) HTTP {status}")
        return PlayerState.decode(raw)

    async def get_profile(self, athlete_id: int | str) -> dict[str, Any] | None:
        status, raw = await self.request_bytes(
            f"/api/profiles/{athlete_id}",
            accept="application/json",
        )
        if status == 404:
            return None
        if status != 200:
            raise RuntimeError(f"get_profile({athlete_id}) HTTP {status}")
        return json.loads(raw.decode("utf-8"))


class ProfileCache:
    """Async rate-limited rider profile cache persisted to ~/.cache/zwift-hud/profiles.json."""

    def __init__(self, cache_path: Path | None = None) -> None:
        self.cache_path = cache_path or (Path.home() / ".cache" / "zwift-hud" / "profiles.json")
        self._profiles: dict[int, dict[str, Any]] = {}
        self._inflight: set[int] = set()
        self._sem = asyncio.Semaphore(3)
        self._dirty = False
        self._load()

    def _load(self) -> None:
        if not self.cache_path.is_file():
            return
        try:
            data = json.loads(self.cache_path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                for k, v in data.items():
                    if isinstance(v, dict):
                        self._profiles[int(k)] = v
        except Exception:
            pass

    def save(self) -> None:
        if not self._dirty:
            return
        self.cache_path.parent.mkdir(parents=True, exist_ok=True)
        payload = {str(k): v for k, v in self._profiles.items()}
        tmp = self.cache_path.with_suffix(".tmp")
        tmp.write_text(json.dumps(payload), encoding="utf-8")
        os.replace(tmp, self.cache_path)
        self._dirty = False

    def get(self, athlete_id: int) -> dict[str, Any] | None:
        return self._profiles.get(int(athlete_id))

    def put(self, athlete_id: int, profile: dict[str, Any]) -> None:
        self._profiles[int(athlete_id)] = {
            "id": int(athlete_id),
            "firstName": profile.get("firstName", ""),
            "lastName": profile.get("lastName", ""),
            "countryCode": profile.get("countryCode", 0),
            "weight": profile.get("weight", 75000),
            "ftp": profile.get("ftp", 0),
        }
        self._dirty = True

    def ensure_fetch(self, api: ZwiftRestClient, athlete_id: int) -> None:
        aid = int(athlete_id)
        if aid <= 0 or aid in self._profiles or aid in self._inflight:
            return
        self._inflight.add(aid)
        asyncio.create_task(self._fetch_one(api, aid), name=f"profile-{aid}")

    async def _fetch_one(self, api: ZwiftRestClient, athlete_id: int) -> None:
        try:
            async with self._sem:
                prof = await api.get_profile(athlete_id)
                if prof:
                    self.put(athlete_id, prof)
        except Exception:
            pass
        finally:
            self._inflight.discard(athlete_id)


class _UDPProtocol(asyncio.DatagramProtocol):
    def __init__(self, on_datagram: Callable[[bytes], None], on_error: Callable[[Exception], None]) -> None:
        self._on_datagram = on_datagram
        self._on_error = on_error

    def datagram_received(self, data: bytes, addr) -> None:
        self._on_datagram(data)

    def error_received(self, exc: Exception) -> None:
        self._on_error(exc)


class ZwiftRelayMonitor:
    """Connects a monitor Zwift account to Zwift's encrypted TCP+UDP relay."""

    def __init__(
        self,
        *,
        monitor_username: str,
        monitor_password: str,
        main_username: str = "",
        main_password: str = "",
        main_rider_id: int | None = None,
        on_player_states: Callable[[list[PlayerState], int | None], None],
        on_event_positions: Callable[[EventPositions], None] | None = None,
        on_world_event: Callable[[dict[str, Any]], None] | None = None,
        profile_cache: ProfileCache | None = None,
    ) -> None:
        self.monitor_username = monitor_username
        self.monitor_password = monitor_password
        self.main_username = main_username
        self.main_password = main_password
        self.main_rider_id = main_rider_id
        self.on_player_states = on_player_states
        self.on_event_positions = on_event_positions
        self.on_world_event = on_world_event
        self.profile_cache = profile_cache or ProfileCache()

        self.clock = WorldClock()
        self._stop = False
        self._task: asyncio.Task | None = None
        self._tcp_conn_inc = 0
        self._udp_conn_inc = 0
        self._udp_pools: dict[tuple[int, int], UDPServerVODPool] = {}
        self._udp_portal_pools: dict[tuple[int, int], UDPServerVODPool] = {}
        self._course_id: int | None = None
        self._watching_state: PlayerState | None = None
        self._last_wa_ts: int = 0

        self.status: dict[str, Any] = {
            "state": "disabled",
            "detail": "",
            "course_id": None,
            "world": None,
            "watching_id": main_rider_id,
            "packets_rx": 0,
        }

    async def start(self) -> None:
        if not self.monitor_username or not self.monitor_password:
            self.status["state"] = "unconfigured"
            self.status["detail"] = "Monitor Zwift account credentials required for Tier 2"
            return
        self._stop = False
        self._task = asyncio.create_task(self._run_forever(), name="zwift-relay-monitor")

    async def stop(self) -> None:
        self._stop = True
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
            self._task = None
        self.profile_cache.save()
        self.status["state"] = "stopped"

    async def _resolve_main_rider_id(self, http: aiohttp.ClientSession, mon_api: ZwiftRestClient) -> int:
        if self.main_rider_id:
            return int(self.main_rider_id)
        if self.main_username and self.main_password:
            main_api = ZwiftRestClient(http)
            prof = await main_api.authenticate(self.main_username, self.main_password)
            rid = int(prof["id"])
            self.profile_cache.put(rid, prof)
            self.main_rider_id = rid
            return rid
        # Fall back to monitor profile itself if user runs single-account test
        rid = int(mon_api.profile["id"])
        self.main_rider_id = rid
        return rid

    async def _run_forever(self) -> None:
        backoff = 2.0
        timeout = aiohttp.ClientTimeout(total=20)
        async with aiohttp.ClientSession(timeout=timeout) as http:
            mon_api = ZwiftRestClient(http)
            while not self._stop:
                try:
                    self.status["state"] = "authenticating"
                    self.status["detail"] = "Logging in monitor account"
                    mon_profile = await mon_api.authenticate(self.monitor_username, self.monitor_password)
                    mon_id = int(mon_profile["id"])
                    target_id = await self._resolve_main_rider_id(http, mon_api)
                    self.status["watching_id"] = target_id
                    backoff = 2.0
                    await self._run_session(mon_api, mon_id, target_id)
                except asyncio.CancelledError:
                    raise
                except Exception as exc:
                    self.status["state"] = "reconnecting"
                    self.status["detail"] = str(exc)
                    log.warning("Zwift relay session error: %s", exc)
                if not self._stop:
                    await asyncio.sleep(backoff)
                    backoff = min(backoff * 1.5, 30.0)

    async def _run_session(self, api: ZwiftRestClient, mon_id: int, target_id: int) -> None:
        # Poll until main rider is active in a world
        self.status["state"] = "waiting_for_rider"
        self.status["detail"] = f"Waiting for rider {target_id} to enter a world"
        target_state: PlayerState | None = None
        while not self._stop:
            target_state = await api.get_player_state(target_id)
            if target_state and target_state.course_id > 0:
                break
            await asyncio.sleep(4.0)
        if self._stop or target_state is None:
            return

        self._watching_state = target_state
        self._course_id = target_state.course_id
        self.status["course_id"] = self._course_id
        self.status["world"] = WORLD_NAMES.get(self._course_id, f"World {self._course_id}")
        self.on_player_states([target_state], target_id)

        aes_key = os.urandom(16)
        login_resp = await api.login_relay(aes_key)
        if login_resp.session.time:
            server_ms = int(login_resp.session.time) * 1000
            delta_ms = server_ms - int(time.time() * 1000)
            if abs(delta_ms - self.clock.offset_ms) > 5000:
                self.clock.offset_ms = delta_ms

        relay_id = login_resp.relay_session_id
        servers = [s for s in login_resp.session.tcp_config.servers if (not s.realm or s.realm == REALM) and not s.course_id]
        if not servers:
            raise RuntimeError("No Zwift TCP relay servers returned")

        server = servers[0]
        tcp_port = server.secure_port or 3025

        self.status["state"] = "connecting_tcp"
        self.status["detail"] = f"{server.host}:{tcp_port}"

        reader = None
        writer = None
        tcp_crypto = None
        for attempt in range(1, 6):
            if self._stop:
                return
            await asyncio.sleep(0.25 * attempt)
            conn_id = self._tcp_conn_inc % 0xFFFF
            self._tcp_conn_inc += 1
            cand_crypto = RelayChannelCrypto(aes_key, relay_id, conn_id, protocol="tcp")
            cand_reader, cand_writer = await asyncio.open_connection(server.host, tcp_port)
            try:
                hello_cts = ClientToServer(
                    realm=REALM,
                    athlete_id=mon_id,
                    world_time=0,
                    largest_wa_ts=self._last_wa_ts,
                )
                cand_writer.write(cand_crypto.pack_tcp(hello_cts, hello=True))
                await cand_writer.drain()

                while not self._stop:
                    len_buf = await asyncio.wait_for(cand_reader.readexactly(2), timeout=15.0)
                    pkt_len = struct.unpack(">H", len_buf)[0]
                    enc_pkt = await asyncio.wait_for(cand_reader.readexactly(pkt_len), timeout=15.0)
                    plain = cand_crypto.decrypt_packet(enc_pkt)
                    stc = ServerToClient.decode(plain)
                    if stc.world_time > 0:
                        self.clock.offset_ms = int(stc.world_time) + ZWIFT_EPOCH_MS - int(time.time() * 1000)
                    self._ingest_stc(api, stc, target_id)
                    if stc.udp_config_vod is not None:
                        break
                reader, writer, tcp_crypto = cand_reader, cand_writer, cand_crypto
                break
            except (asyncio.IncompleteReadError, ConnectionResetError):
                cand_writer.close()
                with contextlib.suppress(Exception):
                    await cand_writer.wait_closed()
                if attempt == 5:
                    raise

        if reader is None or writer is None or tcp_crypto is None:
            return

        udp_transport: asyncio.DatagramTransport | None = None
        udp_crypto: RelayChannelCrypto | None = None

        try:
            udp_server = self._select_udp_server(target_state)
            if udp_server is None:
                raise RuntimeError("TCP handshake did not provide a matching UDP relay server")

            loop = asyncio.get_running_loop()
            udp_queue: asyncio.Queue[bytes] = asyncio.Queue()
            current_udp_addr: tuple[str, int] | None = None

            async def open_udp(srv: UDPServer) -> tuple[asyncio.DatagramTransport, RelayChannelCrypto]:
                nonlocal udp_transport, udp_crypto, udp_queue, current_udp_addr
                if udp_transport is not None:
                    udp_transport.close()
                    udp_transport = None
                udp_queue = asyncio.Queue()
                u_port = srv.secure_port or 3024
                u_conn_id = self._udp_conn_inc % 0xFFFF
                self._udp_conn_inc += 1
                cand_crypto = RelayChannelCrypto(aes_key, relay_id, u_conn_id, protocol="udp")
                tr, _ = await loop.create_datagram_endpoint(
                    lambda q=udp_queue: _UDPProtocol(q.put_nowait, lambda e: log.debug("UDP err: %s", e)),
                    remote_addr=(srv.host, u_port),
                )
                # Send initial UDP hello and await server worldTime sync before PlayerState heartbeats
                for _attempt in range(3):
                    tr.sendto(cand_crypto.pack_udp(ClientToServer(realm=REALM, athlete_id=mon_id, world_time=0), hello=True))
                    try:
                        raw0 = await asyncio.wait_for(udp_queue.get(), timeout=1.5)
                        u0 = ServerToClient.decode(cand_crypto.decrypt_packet(raw0))
                        if u0.world_time > 0:
                            self.clock.offset_ms = int(u0.world_time) + ZWIFT_EPOCH_MS - int(time.time() * 1000)
                        self._ingest_stc(api, u0, target_id)
                        break
                    except asyncio.TimeoutError:
                        continue
                udp_transport = tr
                udp_crypto = cand_crypto
                current_udp_addr = (srv.host, u_port)
                self.status["state"] = "connected"
                self.status["detail"] = f"{self.status['world']} ({srv.host}:{u_port})"
                return tr, cand_crypto

            def send_watching_heartbeat() -> None:
                if udp_transport is None or udp_crypto is None:
                    return
                wt = self.clock.now_world_ms()
                ws = self._watching_state
                ps = PlayerState(
                    athlete_id=mon_id,
                    world_time=wt,
                    just_watching=True,
                    watching_athlete_id=target_id,
                    course_id=self._course_id or 6,
                    event_subgroup_id=ws.event_subgroup_id if ws else 0,
                )
                cts = ClientToServer(realm=REALM, athlete_id=mon_id, world_time=wt, state=ps)
                udp_transport.sendto(udp_crypto.pack_udp(cts, hello=False))

            await open_udp(udp_server)
            send_watching_heartbeat()

            renew_interval = max(60.0, (login_resp.expiration or 60) * 60.0 * 0.75)
            last_renew = time.monotonic()
            last_send = time.monotonic()
            last_poll = 0.0
            last_profile_save = time.monotonic()
            last_sent_subgroup = self._watching_state.event_subgroup_id if self._watching_state else 0

            tcp_read_task = asyncio.create_task(self._read_tcp_loop(reader, tcp_crypto, api, target_id))
            try:
                while not self._stop and not tcp_read_task.done():
                    now_m = time.monotonic()

                    # Switch UDP shard dynamically if rider moved across pool rectangles/portals
                    ws = self._watching_state
                    if ws is not None:
                        if ws.course_id > 0 and ws.course_id != self._course_id:
                            self._course_id = ws.course_id
                            self.status["course_id"] = self._course_id
                            self.status["world"] = WORLD_NAMES.get(self._course_id, f"World {self._course_id}")
                            break
                        desired = self._select_udp_server(ws)
                        if desired is not None:
                            desired_addr = (desired.host, desired.secure_port or 3024)
                            if desired_addr != current_udp_addr:
                                log.info("Switching UDP shard %s -> %s", current_udp_addr, desired_addr)
                                await open_udp(desired)
                                send_watching_heartbeat()
                                last_send = now_m
                                last_sent_subgroup = ws.event_subgroup_id
                        if ws.event_subgroup_id != last_sent_subgroup:
                            send_watching_heartbeat()
                            last_send = now_m
                            last_sent_subgroup = ws.event_subgroup_id

                    if now_m - last_send >= 1.0:
                        send_watching_heartbeat()
                        last_send = now_m

                    if now_m - last_renew >= renew_interval:
                        await api.renew_relay(relay_id, aes_key)
                        last_renew = now_m

                    if now_m - last_poll >= 5.0:
                        refreshed = await api.get_player_state(target_id)
                        if refreshed:
                            if refreshed.course_id != self._course_id:
                                self._course_id = refreshed.course_id
                                self.status["course_id"] = self._course_id
                                self.status["world"] = WORLD_NAMES.get(self._course_id, f"World {self._course_id}")
                                break
                            self._watching_state = refreshed
                            self.on_player_states([refreshed], target_id)
                        last_poll = now_m

                    if now_m - last_profile_save >= 30.0:
                        self.profile_cache.save()
                        last_profile_save = now_m

                    try:
                        pkt = await asyncio.wait_for(udp_queue.get(), timeout=0.25)
                        assert udp_crypto is not None
                        plain_u = udp_crypto.decrypt_packet(pkt)
                        stc_u = ServerToClient.decode(plain_u)
                        self._ingest_stc(api, stc_u, target_id)
                    except asyncio.TimeoutError:
                        pass
            finally:
                tcp_read_task.cancel()
                with contextlib.suppress(asyncio.CancelledError, Exception):
                    await tcp_read_task
        finally:
            if udp_transport is not None:
                udp_transport.close()
            writer.close()
            with contextlib.suppress(Exception):
                await writer.wait_closed()

    async def _read_tcp_loop(
        self,
        reader: asyncio.StreamReader,
        crypto: RelayChannelCrypto,
        api: ZwiftRestClient,
        target_id: int,
    ) -> None:
        while not self._stop:
            len_buf = await reader.readexactly(2)
            pkt_len = struct.unpack(">H", len_buf)[0]
            enc_pkt = await reader.readexactly(pkt_len)
            plain = crypto.decrypt_packet(enc_pkt)
            stc = ServerToClient.decode(plain)
            self._ingest_stc(api, stc, target_id)

    def _ingest_stc(self, api: ZwiftRestClient, stc: ServerToClient, target_id: int) -> None:
        self.status["packets_rx"] += 1
        if stc.udp_config_vod is not None:
            self._update_udp_pools(stc.udp_config_vod)
        if stc.event_positions is not None and self.on_event_positions is not None:
            self.on_event_positions(stc.event_positions)
        for wu in stc.world_updates:
            if wu.ts > self._last_wa_ts:
                self._last_wa_ts = wu.ts
            if self.on_world_event is not None:
                ev = decode_world_update_event(wu)
                if ev is not None:
                    self.on_world_event(ev)
        if stc.player_states:
            for ps in stc.player_states:
                if ps.athlete_id == target_id:
                    self._watching_state = ps
                self.profile_cache.ensure_fetch(api, ps.athlete_id)
            self.on_player_states(stc.player_states, target_id)

    def _update_udp_pools(self, cfg: UDPConfigVOD) -> None:
        if cfg.pools:
            self._udp_pools.clear()
            for pool in cfg.pools:
                self._udp_pools[(pool.realm, pool.course_id)] = pool
        if cfg.portal_pools:
            self._udp_portal_pools.clear()
            for pool in cfg.portal_pools:
                self._udp_portal_pools[(pool.realm, pool.course_id)] = pool

    def _select_udp_server(self, state: PlayerState) -> UDPServer | None:
        pools = self._udp_portal_pools if state.portal else self._udp_pools
        cid = state.road_id if state.portal else state.course_id
        pool = pools.get((REALM, cid)) or pools.get((0, cid)) or pools.get((0, 0))
        if not pool or not pool.servers:
            return None
        servers = pool.servers
        if pool.use_first_in_bounds:
            for srv in servers:
                if state.x <= srv.x_bound and state.y <= srv.y_bound:
                    return srv
            return servers[-1]
        if len(servers) == 1:
            return servers[0]
        return min(
            servers,
            key=lambda s: (s.x_bound - state.x) ** 2 + (s.y_bound - state.y) ** 2,
        )
