import unittest

from zwift_hud.proto import (
    ClientToServer,
    EventPositions,
    LoginRequest,
    LoginResponse,
    PlayerPlacement,
    PlayerState,
    RideOn,
    ServerToClient,
    SessionInfo,
    SocialPlayerAction,
    TCPConfig,
    TCPServer,
    UDPConfigVOD,
    UDPServer,
    UDPServerVODPool,
    WorldUpdate,
    decode_world_update_event,
    encode_player_state_flags2,
)


class TestProtoCodec(unittest.TestCase):
    def test_login_request_and_response_roundtrip(self):
        key = b"\x01\x02\x03\x04\x05\x06\x07\x08\x09\x0a\x0b\x0c\x0d\x0e\x0f\x10"
        req = LoginRequest(aes_key=key)
        dec_req = LoginRequest.decode(req.encode())
        self.assertEqual(dec_req.aes_key, key)
        self.assertTrue(dec_req.use_computed_economy_config)

        resp = LoginResponse(
            session_id="abc-123",
            relay_session_id=98765,
            expiration=60,
            session=SessionInfo(
                relay_url="https://us-or-rly101.zwift.com",
                time=1700000000,
                tcp_config=TCPConfig(
                    servers=[TCPServer(host="198.51.100.10", port=3023, realm=1, secure_port=3025)]
                ),
            ),
        )
        dec_resp = LoginResponse.decode(resp.encode())
        self.assertEqual(dec_resp.session_id, "abc-123")
        self.assertEqual(dec_resp.relay_session_id, 98765)
        self.assertEqual(dec_resp.expiration, 60)
        self.assertEqual(len(dec_resp.session.tcp_config.servers), 1)
        self.assertEqual(dec_resp.session.tcp_config.servers[0].host, "198.51.100.10")
        self.assertEqual(dec_resp.session.tcp_config.servers[0].secure_port, 3025)

    def test_player_state_and_server_to_client_roundtrip(self):
        ps = PlayerState(
            athlete_id=424242,
            world_time=123456789,
            distance=15200,
            road_time=500000,
            raw_speed=38_500_000,
            raw_cadence=1_500_000,
            draft=21,
            heartrate=162,
            power=315,
            raw_heading=1_570_796,
            flags1=0b111,  # forward
            flags2=encode_player_state_flags2(road_id=42, active_powerup=5),  # AERO
            just_watching=False,
            mw_hours=250000,
            x=123.5,
            z=44.25,
            y=-88.5,
            watching_athlete_id=424242,
            event_subgroup_id=9901,
            course_id=1,
        )
        cts = ClientToServer(realm=1, athlete_id=424242, world_time=0, seqno=7, state=ps)
        dec_cts = ClientToServer.decode(cts.encode())
        self.assertEqual(dec_cts.athlete_id, 424242)
        self.assertEqual(dec_cts.seqno, 7)
        self.assertIsNotNone(dec_cts.state)
        self.assertEqual(dec_cts.state.power, 315)
        self.assertEqual(dec_cts.state.heartrate, 162)
        self.assertEqual(dec_cts.state.cadence, 90)
        self.assertAlmostEqual(dec_cts.state.speed_kmh, 38.5, places=3)
        self.assertEqual(dec_cts.state.road_id, 42)
        self.assertFalse(dec_cts.state.reverse)
        self.assertEqual(dec_cts.state.active_powerup, "AERO")
        self.assertAlmostEqual(dec_cts.state.x, 123.5, places=3)
        self.assertAlmostEqual(dec_cts.state.z, 44.25, places=3)
        self.assertAlmostEqual(dec_cts.state.y, -88.5, places=3)

        stc = ServerToClient(
            realm=1,
            athlete_id=111,
            world_time=999,
            ack_seqno=7,
            player_states=[ps],
            udp_config_vod=UDPConfigVOD(
                pools=[
                    UDPServerVODPool(
                        realm=1,
                        course_id=1,
                        servers=[UDPServer(host="203.0.113.5", secure_port=3024, x_bound=100.0, y_bound=200.0)],
                    )
                ]
            ),
        )
        dec_stc = ServerToClient.decode(stc.encode())
        self.assertEqual(dec_stc.ack_seqno, 7)
        self.assertEqual(len(dec_stc.player_states), 1)
        self.assertEqual(dec_stc.player_states[0].draft, 21)
        self.assertIsNotNone(dec_stc.udp_config_vod)
        self.assertEqual(dec_stc.udp_config_vod.pools[0].servers[0].host, "203.0.113.5")

    def test_player_state_emits_zero_xyz_on_wire(self):
        ps = PlayerState(athlete_id=10, just_watching=True, course_id=6, x=0.0, y=0.0, z=0.0)
        raw = ps.encode()
        # Protobuf field tags for float x=25 ((25<<3)|5 = 0xcd 0x01), z=26 (0xd5 0x01), y=27 (0xdd 0x01)
        self.assertIn(b"\xcd\x01\x00\x00\x00\x00", raw)
        self.assertIn(b"\xd5\x01\x00\x00\x00\x00", raw)
        self.assertIn(b"\xdd\x01\x00\x00\x00\x00", raw)

    def test_event_positions_and_world_update_chat_rideon(self):
        ep = EventPositions(
            position=14,
            active_athlete_count=88,
            watching_athlete_id=13572,
            watching_time_gap_to_leader_ms=12400,
            players1=[PlayerPlacement(athlete_id=101, distance_covered=4200.5, time_gap_to_leader_ms=0, position=1)],
        )
        stc = ServerToClient(realm=1, athlete_id=13572, event_positions=ep)
        dec = ServerToClient.decode(stc.encode())
        self.assertIsNotNone(dec.event_positions)
        self.assertEqual(dec.event_positions.position, 14)
        self.assertEqual(dec.event_positions.active_athlete_count, 88)
        self.assertEqual(dec.event_positions.watching_time_gap_to_leader_ms, 12400)
        self.assertEqual(dec.event_positions.players1[0].position, 1)

        spa = SocialPlayerAction(
            player_id=99,
            to_player_id=0,
            spa_type=1,
            first_name="Jane",
            last_name="Doe",
            message="Hold the wheel!",
            country_code=840,
        )
        chat_ev = decode_world_update_event(WorldUpdate(payload_type=5, payload=spa.encode()))
        self.assertEqual(chat_ev["type"], "chat")
        self.assertEqual(chat_ev["name"], "Jane Doe")
        self.assertEqual(chat_ev["message"], "Hold the wheel!")

        ro = RideOn(from_id=55, to_id=13572, first_name="Alex", last_name="R", country_code=250)
        ro_ev = decode_world_update_event(WorldUpdate(payload_type=4, payload=ro.encode()))
        self.assertEqual(ro_ev["type"], "rideon")
        self.assertEqual(ro_ev["to_id"], 13572)
        self.assertEqual(ro_ev["name"], "Alex R")


if __name__ == "__main__":
    unittest.main()
