import os
import struct
import unittest

from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes

from zwift_hud.proto import ClientToServer, PlayerState, ServerToClient, UDPConfigVOD, UDPServer, UDPServerVODPool
from zwift_hud.sources.zwift_relay import (
    CHANNEL_TCP_SERVER,
    CHANNEL_UDP_SERVER,
    DEVICE_GAME,
    FLAG_CONN_ID,
    FLAG_RELAY_ID,
    FLAG_SEQNO,
    RelayChannelCrypto,
    RelayIV,
    ZwiftRelayMonitor,
)


def _server_encrypt(aes_key: bytes, channel_type: int, conn_id: int, seqno: int, plain: bytes) -> bytes:
    header = bytes([FLAG_SEQNO]) + struct.pack(">I", seqno)
    iv = RelayIV(DEVICE_GAME, channel_type, conn_id).to_bytes(seqno)
    enc = Cipher(algorithms.AES(aes_key), modes.GCM(iv)).encryptor()
    enc.authenticate_additional_data(header)
    ct = enc.update(plain) + enc.finalize()
    return header + ct + enc.tag[:4]


class TestRelayCrypto(unittest.TestCase):
    def test_tcp_hello_and_server_decrypt(self):
        key = os.urandom(16)
        relay_id = 0x12345678
        conn_id = 3
        crypto = RelayChannelCrypto(key, relay_id, conn_id, protocol="tcp")

        cts = ClientToServer(realm=1, athlete_id=777, world_time=0)
        wire = crypto.pack_tcp(cts, hello=True)
        frame_len = struct.unpack_from(">H", wire, 0)[0]
        pkt = wire[2:]
        self.assertEqual(frame_len, len(pkt))
        self.assertEqual(pkt[0], FLAG_RELAY_ID | FLAG_CONN_ID)
        parsed_relay, parsed_conn = struct.unpack_from(">IH", pkt, 1)
        self.assertEqual(parsed_relay, relay_id)
        self.assertEqual(parsed_conn, conn_id)

        # Decrypt server -> client TCP packet
        stc = ServerToClient(realm=1, athlete_id=777, world_time=5555, player_states=[PlayerState(athlete_id=888, power=290)])
        server_pkt = _server_encrypt(key, CHANNEL_TCP_SERVER, conn_id, 0, stc.encode())
        plain = crypto.decrypt_packet(server_pkt)
        dec = ServerToClient.decode(plain)
        self.assertEqual(dec.world_time, 5555)
        self.assertEqual(dec.player_states[0].power, 290)

    def test_udp_hello_and_tampered_tag_fails(self):
        key = os.urandom(16)
        crypto = RelayChannelCrypto(key, 42, 9, protocol="udp")
        cts = ClientToServer(realm=1, athlete_id=55, world_time=100)
        pkt = crypto.pack_udp(cts, hello=True)
        self.assertEqual(pkt[0], FLAG_RELAY_ID | FLAG_CONN_ID | FLAG_SEQNO)

        stc = ServerToClient(realm=1, athlete_id=55, world_time=999, ack_seqno=1)
        server_pkt = bytearray(_server_encrypt(key, CHANNEL_UDP_SERVER, 9, 0, stc.encode()))
        dec = ServerToClient.decode(crypto.decrypt_packet(bytes(server_pkt)))
        self.assertEqual(dec.ack_seqno, 1)

        # Flip 1 bit in auth tag -> must raise
        server_pkt[-1] ^= 0x01
        with self.assertRaises(Exception):
            crypto.decrypt_packet(bytes(server_pkt))

    def test_udp_pool_use_first_in_bounds(self):
        mon = ZwiftRelayMonitor(
            monitor_username="m",
            monitor_password="p",
            on_player_states=lambda *_args: None,
        )
        cfg = UDPConfigVOD(
            pools=[
                UDPServerVODPool(
                    realm=1,
                    course_id=6,
                    use_first_in_bounds=True,
                    servers=[
                        UDPServer(host="shard-a", secure_port=3024, x_bound=25681.0, y_bound=-31208.0),
                        UDPServer(host="shard-b", secure_port=3024, x_bound=25681.0, y_bound=1e20),
                        UDPServer(host="shard-c", secure_port=3024, x_bound=1e20, y_bound=1e20),
                    ],
                )
            ]
        )
        mon._update_udp_pools(cfg)

        s0 = mon._select_udp_server(PlayerState(course_id=6, x=0.0, y=-50000.0))
        s1 = mon._select_udp_server(PlayerState(course_id=6, x=-852100.0, y=147110.0))
        s2 = mon._select_udp_server(PlayerState(course_id=6, x=50000.0, y=0.0))
        self.assertEqual(s0.host, "shard-a")
        self.assertEqual(s1.host, "shard-b")
        self.assertEqual(s2.host, "shard-c")


if __name__ == "__main__":
    unittest.main()
