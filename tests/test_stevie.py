"""Comprehensive unit tests for Philips TAV3000 protocol, presets, FOTA & mock BLE OTA."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import stat
import struct
import sys
import tempfile
import unittest
from unittest import mock
import zlib

os.environ["STEVIE_LANG"] = "fr"  # avant tout import de philips_stevie
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from philips_stevie import config  # noqa: E402
from philips_stevie.config import DEFAULT_EQ_PRESETS, ConfigStore, saved_language, user_dirs  # noqa: E402
from philips_stevie.fota import (  # noqa: E402
    BleOtaManager,
    _parse_fota_response,
    check_latest_firmware,
    download_firmware,
    infer_version_from_filename,
    normalize_version_str,
)
from test_fota import make_image  # noqa: E402
from philips_stevie import protocol  # noqa: E402
from philips_stevie.protocol import (  # noqa: E402
    PLAYBACK_NEXT,
    PLAYBACK_PLAY_PAUSE,
    PLAYBACK_PREV,
    REMOTE_KEYS,
    FrameAccumulator,
    build_frame,
    cmd_auracast_rx_cur_name,
    cmd_auracast_rx_list,
    cmd_auracast_rx_program_info,
    cmd_auracast_rx_select,
    cmd_fw_update_packet,
    cmd_fw_update_start,
    cmd_get_fw_cur_ver,
    cmd_get_fw_rbv,
    cmd_get_fw_update_size,
    cmd_get_fw_version,
    cmd_get_le_audio,
    cmd_get_playback_ctrl,
    cmd_get_sonic_play,
    cmd_get_sonic_timer,
    cmd_get_sonic_volume,
    cmd_playback_ctrl,
    cmd_remote_key,
    cmd_reset_bass,
    cmd_reset_bass_treble,
    cmd_reset_treble,
    cmd_set_auracast_tx_start_stop,
    cmd_set_fw_cur_ver,
    cmd_set_fw_rbv,
    cmd_get_speakers_status,
    cmd_set_sonic_play,
    cmd_set_sonic_timer,
    cmd_set_sonic_volume,
    cmd_set_speakers,
    cmd_volume_step,
    decode_feature_bits,
    decode_source_mask,
    decode_system_state,
    fw_supports_speakers,
    parse_auracast_tx_passwd,
    parse_event,
    parse_frame,
)


class ProtocolExtensionsTest(unittest.TestCase):
    def test_source_mask_and_passwd_regression(self) -> None:
        self.assertEqual(decode_source_mask(0x050048), ["BLUETOOTH", "AUDIO_IN", "AURA", "PHONO"])
        raw = build_frame(17, 3, 91, 2, 0, 9, 0, b"\x00\x00\x08" + b"\x00" * 8)
        self.assertEqual(parse_auracast_tx_passwd(raw), "")

    def test_sonic_commands_and_events(self) -> None:
        for fn in (
            cmd_get_sonic_play(1),
            cmd_get_sonic_timer(2),
            cmd_get_sonic_volume(4),
            cmd_set_sonic_play(1, True),
            cmd_set_sonic_timer(4, 64),
            cmd_set_sonic_volume(2, 75),
        ):
            pkt = parse_frame(fn)
            self.assertTrue(pkt.checksum_ok)
            self.assertEqual((pkt.main, pkt.sub), (7, 4))

        ev_play = parse_event(parse_frame(build_frame(7, 4, 37, 2, 0, 4, 0)))
        self.assertEqual(ev_play, {"type": "sonic_play", "sonic_type": 4, "playing": True, "code": 2})

        ev_timer = parse_event(parse_frame(build_frame(7, 4, 83, 0x00, 0x01, 4, 0)))
        self.assertEqual(ev_timer, {"type": "sonic_timer", "sonic_type": 4, "timer_val": 256})

        ev_vol = parse_event(parse_frame(build_frame(7, 4, 84, 2, 0, 55, 0)))
        self.assertEqual(ev_vol, {"type": "sonic_volume", "sonic_type": 2, "volume": 55})

    def test_playback_ctrl(self) -> None:
        p = parse_frame(cmd_get_playback_ctrl())
        self.assertTrue(p.checksum_ok)
        self.assertEqual((p.main, p.sub, p.cmd), (1, 8, 1))
        for code in (PLAYBACK_PLAY_PAUSE, PLAYBACK_PREV, PLAYBACK_NEXT):
            cp = parse_frame(cmd_playback_ctrl(code))
            self.assertTrue(cp.checksum_ok)
            self.assertEqual((cp.main, cp.sub, cp.cmd), (1, 8, 17))
            self.assertEqual((cp.code_l, cp.code_h, cp.data_l, cp.data_h), (code, 0, 1, 0))
            cp_long = parse_frame(cmd_playback_ctrl(code, long_press=True))
            self.assertTrue(cp_long.checksum_ok)
            self.assertEqual((cp_long.code_l, cp_long.code_h, cp_long.data_l, cp_long.data_h), (code, 0, 2, 2))
        ev = parse_event(parse_frame(build_frame(1, 8, 33, 1)))
        self.assertEqual(ev, {"type": "playback_state", "code": 1, "playing": True})
        ev_ack = parse_event(parse_frame(build_frame(1, 8, 97, 0)))
        self.assertEqual(ev_ack, {"type": "playback_ctrl_ack", "code": 0})

    def test_speakers_commands_and_decode(self) -> None:
        status = parse_frame(cmd_get_speakers_status())
        self.assertTrue(status.checksum_ok)
        self.assertEqual((status.main, status.sub, status.cmd, status.code_l), (5, 1, 2, 0))
        on = parse_frame(cmd_set_speakers(True))
        self.assertEqual((on.main, on.sub, on.cmd, on.code_l), (5, 1, 2, 1))
        off = parse_frame(cmd_set_speakers(False))
        self.assertEqual((off.main, off.sub, off.cmd, off.code_l), (5, 1, 2, 2))

        # Réponse du gestionnaire (5, 1, 0x52) : action = code_l, flags = data_l.
        ev_off = parse_event(parse_frame(build_frame(5, 1, 0x52, 2, 0, 0b100, 0)))
        self.assertEqual(
            ev_off,
            {"type": "speakers_status", "action": 2, "flags": 0b100,
             "jack_inserted": False, "on_applied": False, "off_applied": True},
        )
        ev_on = parse_event(parse_frame(build_frame(5, 1, 0x52, 1, 0, 0b010, 0)))
        self.assertTrue(ev_on["on_applied"] and not ev_on["jack_inserted"])
        ev_jack = parse_event(parse_frame(build_frame(5, 1, 0x52, 0, 0, 0b001, 0)))
        self.assertTrue(ev_jack["jack_inserted"] and not ev_jack["on_applied"])

    def test_fw_supports_speakers(self) -> None:
        for ok in ("00.00.57", "000057", "00.00.58", "0.1.0", "01.00.00", "  00.00.57  "):
            self.assertTrue(fw_supports_speakers(ok), ok)
        for bad in (None, "", "00.00.56", "000056", "00.00", "0.0", "abc", "00.00.xx"):
            self.assertFalse(fw_supports_speakers(bad), repr(bad))

    def test_remote_key_wire_bytes_and_ack(self) -> None:
        for name, code in REMOTE_KEYS.items():
            pkt = parse_frame(cmd_remote_key(code))
            self.assertTrue(pkt.checksum_ok, msg=f"bad checksum for {name}")
            self.assertEqual((pkt.main, pkt.sub, pkt.cmd), (9, 2, 17))
            self.assertEqual(
                (pkt.code_l, pkt.code_h, pkt.data_l, pkt.data_h),
                (1, code, 1, 0),
                msg=f"wrong short-press bytes for {name}",
            )
            pkt_long = parse_frame(cmd_remote_key(code, long_press=True))
            self.assertTrue(pkt_long.checksum_ok, msg=f"bad checksum for long {name}")
            self.assertEqual(
                (pkt_long.code_l, pkt_long.code_h, pkt_long.data_l, pkt_long.data_h),
                (1, code, 2, 2),
                msg=f"wrong long-press bytes for {name}",
            )
        ev_ack = parse_event(parse_frame(build_frame(9, 2, 97, 0)))
        self.assertEqual(ev_ack, {"type": "remote_key_ack", "code": 0})

    def test_extra_ack_events(self) -> None:
        self.assertEqual(
            parse_event(parse_frame(build_frame(1, 1, 99, 0))),
            {"type": "eq_target_ack", "code": 0},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(1, 1, 98, 1, 0, 0x57, 0x76))),
            {"type": "eq_7band_ack", "part": 1, "values": [7, 5, 6, 7]},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(2, 1, 97, 0, 0, 7, 0))),
            {"type": "bass", "wire": 7, "db": 1},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(2, 1, 98, 0, 0, 7, 0))),
            {"type": "treble", "wire": 7, "db": 1},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(7, 4, 99, 0))),
            {"type": "sonic_timer_ack", "code": 0},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(7, 4, 100, 0))),
            {"type": "sonic_volume_ack", "code": 0},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(7, 4, 101, 0))),
            {"type": "sonic_play_ack", "code": 0},
        )

    def test_auracast_tx_start_stop_polarity(self) -> None:
        p_start = parse_frame(cmd_set_auracast_tx_start_stop(True))
        self.assertTrue(p_start.checksum_ok)
        self.assertEqual((p_start.main, p_start.sub, p_start.cmd, p_start.code_l, p_start.code_h), (17, 3, 24, 0, 1))
        p_stop = parse_frame(cmd_set_auracast_tx_start_stop(False))
        self.assertTrue(p_stop.checksum_ok)
        self.assertEqual((p_stop.main, p_stop.sub, p_stop.cmd, p_stop.code_l, p_stop.code_h), (17, 3, 24, 0, 2))

    def test_auracast_rx_list_current_select(self) -> None:
        p_cur = parse_frame(cmd_auracast_rx_cur_name())
        self.assertEqual((p_cur.main, p_cur.sub, p_cur.cmd), (17, 3, 1))
        p_list = parse_frame(cmd_auracast_rx_list())
        self.assertEqual((p_list.main, p_list.sub, p_list.cmd), (17, 3, 2))

        p_sel = parse_frame(cmd_auracast_rx_select(1, "Salon", "1234"))
        self.assertTrue(p_sel.checksum_ok)
        self.assertEqual((p_sel.main, p_sel.sub, p_sel.cmd), (17, 3, 19))
        self.assertEqual(p_sel.data_l, len(b"Salon") + 3 + len(b"1234"))
        self.assertEqual(p_sel.ext, b"\x00\x00\x01\x05Salon\x041234")

        # Build mock list frame: status=4, cur_page=1 | is_last(8) = 9, cur_idx=2
        name1 = b"Cafe"
        name2 = b"Maison"
        ext = (
            bytes([0, 0, 0x22, 0x09, 0x02])
            + bytes([len(name1), 0x00, 1]) + name1
            + bytes([len(name2), 0x01, 2]) + name2
        )
        raw_list = build_frame(17, 3, 82, 4, 0, len(ext) - 2, 0, ext)
        ev = parse_event(parse_frame(raw_list))
        assert ev is not None
        self.assertEqual(ev["type"], "auracast_rx_list")
        self.assertTrue(ev["is_last"])
        self.assertEqual(len(ev["broadcasts"]), 2)
        self.assertEqual(ev["broadcasts"][0].name, "Cafe")
        self.assertFalse(ev["broadcasts"][0].encrypted)
        self.assertFalse(ev["broadcasts"][0].selected)
        self.assertEqual(ev["broadcasts"][1].name, "Maison")
        self.assertTrue(ev["broadcasts"][1].encrypted)
        self.assertTrue(ev["broadcasts"][1].selected)

        # Current broadcast
        cur_name = b"Salon"
        cur_ext = bytes([0, 0, 2, 0]) + cur_name
        raw_cur = build_frame(17, 3, 81, 4, 0, len(cur_name) + 2, 0, cur_ext)
        ev_cur = parse_event(parse_frame(raw_cur))
        assert ev_cur is not None
        self.assertEqual(ev_cur["name"], "Salon")
        self.assertEqual(ev_cur["index"], 2)

    def test_fw_and_ota_frames(self) -> None:
        self.assertEqual(parse_frame(cmd_get_fw_version()).code_l, 1)
        self.assertEqual(parse_frame(cmd_get_fw_update_size()).code_h, 1)
        self.assertEqual(parse_frame(cmd_get_fw_rbv()).cmd, 6)
        self.assertEqual(parse_frame(cmd_get_fw_cur_ver()).cmd, 9)

        p_rbv = parse_frame(cmd_set_fw_rbv(0x01020304))
        self.assertEqual(p_rbv.ext, b"\x00\x00\x00\x00\x01\x02\x03\x04")

        p_ver = parse_frame(cmd_set_fw_cur_ver("0.0.55"))
        self.assertEqual(p_ver.ext, b"\x00\x00000055")

        self.assertTrue(parse_frame(cmd_fw_update_start()).checksum_ok)
        self.assertFalse(hasattr(protocol, "cmd_fw_update_complete"))

        chunk = b"PhilipsOTA!" * 5
        p_pkt = parse_frame(cmd_fw_update_packet(chunk, 3))
        self.assertTrue(p_pkt.checksum_ok)
        self.assertEqual(p_pkt.data_l | (p_pkt.data_h << 8), len(chunk) + 5)
        self.assertEqual(p_pkt.ext[2], 3)
        crc_got = struct.unpack_from("<I", p_pkt.ext, 3)[0]
        self.assertEqual(crc_got, zlib.crc32(chunk) & 0xFFFFFFFF)
        self.assertEqual(p_pkt.ext[7:], chunk)

        raw_short = build_frame(16, 1, 81, 1, 0, 6, 0, b"\x00\x00000055")
        self.assertEqual(
            parse_event(parse_frame(raw_short)),
            {"type": "fw_short_version", "version": "00.00.55"},
        )

    def test_tone_reset_and_new_commands_and_events(self) -> None:
        p_bass = parse_frame(cmd_reset_bass())
        p_treble = parse_frame(cmd_reset_treble())
        self.assertTrue(p_bass.checksum_ok)
        self.assertTrue(p_treble.checksum_ok)
        self.assertEqual((p_bass.main, p_bass.sub, p_bass.cmd, p_bass.code_l), (2, 1, 19, 1))
        self.assertEqual((p_treble.main, p_treble.sub, p_treble.cmd, p_treble.code_l), (2, 1, 19, 2))
        self.assertEqual(cmd_reset_bass_treble(), [cmd_reset_bass(), cmd_reset_treble()])

        p_vol_up = parse_frame(cmd_volume_step(True))
        p_vol_dn = parse_frame(cmd_volume_step(False))
        self.assertTrue(p_vol_up.checksum_ok)
        self.assertTrue(p_vol_dn.checksum_ok)
        self.assertEqual((p_vol_up.main, p_vol_up.sub, p_vol_up.cmd, p_vol_up.code_l), (1, 2, 19, 1))
        self.assertEqual((p_vol_dn.main, p_vol_dn.sub, p_vol_dn.cmd, p_vol_dn.code_l), (1, 2, 19, 2))

        p_le = parse_frame(cmd_get_le_audio())
        self.assertTrue(p_le.checksum_ok)
        self.assertEqual((p_le.main, p_le.sub, p_le.cmd), (7, 3, 1))

        p_prog = parse_frame(cmd_auracast_rx_program_info())
        self.assertTrue(p_prog.checksum_ok)
        self.assertEqual((p_prog.main, p_prog.sub, p_prog.cmd), (17, 3, 5))

        for cmd_code in (100, 52):
            self.assertEqual(
                parse_event(parse_frame(build_frame(1, 1, cmd_code, 3))),
                {"type": "eq_reset_ack", "code": 3},
            )
        # Ensure (1, 1, 51) still decodes as eq_target
        self.assertEqual(
            parse_event(parse_frame(build_frame(1, 1, 51, 0x04, 0x10))),
            {"type": "eq_target", "eq_bit": 0x04, "eq_type": 1},
        )
        for cmd_code in (99, 51):
            self.assertEqual(
                parse_event(parse_frame(build_frame(2, 1, cmd_code, 2))),
                {"type": "tone_reset_ack", "code": 2},
            )
        self.assertEqual(
            parse_event(parse_frame(build_frame(1, 2, 99, 1))),
            {"type": "volume_step_ack", "code": 1},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(7, 3, 81, 2))),
            {"type": "le_audio", "enabled": True},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(7, 3, 81, 1))),
            {"type": "le_audio", "enabled": False},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(7, 3, 97, 2))),
            {"type": "le_audio_ack", "enabled": True},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(7, 1, 98, 8, 0, 0, 0))),
            {"type": "source_ack", "source_id": 8, "name": "BLUETOOTH"},
        )
        self.assertEqual(
            parse_event(parse_frame(build_frame(7, 1, 34, 8, 0, 0, 0))),
            {"type": "source", "source_id": 8, "name": "BLUETOOTH"},
        )
        for cmd_code in (85, 37):
            raw_prog = build_frame(17, 3, cmd_code, 4, 0, 2, 0, b"\x00\x00hi")
            self.assertEqual(
                parse_event(parse_frame(raw_prog)),
                {"type": "auracast_rx_program", "code": 4, "raw": raw_prog},
            )


# Réponses enregistrées sur une platine (firmware 0.0.55).
REAL_FRAMES = [
    bytes.fromhex(text)
    for text in (
        "55 aa 08 00 03 03 58 01 00 00 00 c9 d0",
        "55 aa 10 00 10 01 51 01 00 06 00 00 00 00 30 30 30 30 35 35 5d",
        "55 aa 0a 00 11 03 51 02 00 00 00 a1 00 00 ee",
        "55 aa 0c 00 11 03 57 01 00 02 00 e2 00 00 01 00 a3",
        "55 aa 13 00 11 03 5b 02 00 09 00 c6 00 00 08 00 00 00 00 00 00 00 00 a5",
    )
]


def event(main: int, sub: int, cmd: int, data: bytes, code_l: int = 0) -> dict | None:
    """Événement d'une réponse portant ces données, avec de vraies sommes de contrôle."""
    raw = build_frame(main, sub, cmd, code_l, 0, len(data), 0, b"\x00\x00" + data)
    return parse_event(parse_frame(raw))


class FrameBoundsTest(unittest.TestCase):
    """La somme de contrôle finale ne doit jamais être lue comme une donnée."""

    def test_real_replies_are_still_understood(self) -> None:
        events = [parse_event(parse_frame(raw)) for raw in REAL_FRAMES]
        self.assertEqual(events[1], {"type": "fw_short_version", "version": "00.00.55"})
        self.assertEqual((events[2]["status"], events[2]["index"]), (2, -1))
        self.assertEqual((events[3]["mode_type"], events[3]["status"], events[3]["active"]), (1, 1, False))
        self.assertEqual(events[4]["type"], "auracast_tx_passwd")

    def test_ota_windows(self) -> None:
        window = struct.pack("<HI", 489, 0x01020304)
        for cmd, kind in ((97, "fw_ota_start_resp"), (98, "fw_ota_packet_resp")):
            self.assertEqual(event(16, 2, cmd, window), {"type": kind, "packet_size": 489, "offset": 0x01020304})
            self.assertIsNone(event(16, 2, cmd, window[:-1]))

    def test_ota_block_size(self) -> None:
        for data in (b"\xe9\x01", b"\xe9\x01\x00\x00"):
            self.assertEqual(event(16, 1, 84, data), {"type": "fw_update_size", "packet_size": 489})
        for data in (b"", b"\xe9"):
            self.assertIsNone(event(16, 1, 84, data))

    def test_ota_resume_position(self) -> None:
        self.assertEqual(event(16, 1, 86, b"\x04\x03\x02\x01"), {"type": "fw_rbv", "rbv": 0x01020304})
        for data in (b"", b"\x04\x03\x02"):
            self.assertIsNone(event(16, 1, 86, data))

    def test_short_firmware_version(self) -> None:
        self.assertEqual(event(16, 1, 89, b"000055"), {"type": "fw_cur_ver", "version": "00.00.55"})
        self.assertEqual(event(16, 1, 89, b"00005"), {"type": "fw_cur_ver", "version": ""})

    def test_auracast_reception(self) -> None:
        self.assertEqual(event(17, 3, 81, b"\x02", code_l=4)["index"], 2)
        self.assertEqual(event(17, 3, 81, b"", code_l=4)["index"], -1)

    def test_auracast_transmission(self) -> None:
        self.assertTrue(event(17, 3, 87, b"\x02", code_l=2)["active"])
        self.assertEqual(event(17, 3, 87, b"", code_l=2)["status"], 0)

    def test_system_state_fields(self) -> None:
        state = build_frame(16, 3, 82, ext=bytes(18) + b"\x02\x00")  # finit juste après la sourdine
        self.assertEqual(len(state), 33)
        self.assertIn("mute", decode_system_state(state))
        self.assertNotIn("mute", decode_system_state(build_frame(16, 3, 82, ext=bytes(18) + b"\x02")))

    def test_unknown_mute_state(self) -> None:
        for value, expected in ((1, True), (2, False), (0, None), (3, None)):
            with self.subTest(value):
                raw = build_frame(16, 3, 82, ext=bytes(18) + bytes([value, 0]))
                self.assertIs(decode_system_state(raw)["mute"], expected)

    def test_standby_detection(self) -> None:
        def sys2(ctrl_32: int) -> bytes:
            raw = bytearray(281)
            src = ctrl_32.to_bytes(4, "little")
            raw[102:104] = src[:2]
            raw[114:120] = b"\x05\x00" + src[2:] + b"\x00\x00"
            return build_frame(16, 3, 82, ext=bytes(raw[12:-1]))

        awake = decode_system_state(sys2(protocol.SOURCE_IDS["PHONO"]))
        self.assertFalse(awake["standby"])
        self.assertEqual(awake["src_current"], "PHONO")

        asleep = decode_system_state(sys2(0))
        self.assertTrue(asleep["standby"])
        self.assertNotIn("src_current", asleep)
        self.assertEqual(asleep["src_ctrl_32"], "0x0")

    def test_feature_bits(self) -> None:
        self.assertEqual(decode_feature_bits(bytes(97) + b"\x01"), [])
        self.assertEqual(len(decode_feature_bits(bytes(97) + b"\x01\x00")), 1)

    def test_auracast_select_lengths(self) -> None:
        self.assertEqual(parse_frame(cmd_auracast_rx_select(1, "é" * 127, "p" * 255)).ext[3], 254)
        for args in (("é" * 128,), ("Salon", "p" * 256)):
            with self.assertRaisesRegex(ValueError, "at most 255"):
                cmd_auracast_rx_select(1, *args)


class FrameAccumulatorTest(unittest.TestCase):
    LONG = build_frame(16, 3, 82, ext=bytes(range(256)) + b"\x55\xaa\x08\x00")
    NOISES = (
        b"\x55",
        b"\x55\xaa",
        b"\x55\xaa\x08\x00",
        b"\x55\xaa\x20\x00\x01\x02\x03",
        b"\x00\x55\x55\xaa\xff\xff",
        REAL_FRAMES[0][:-1],
        REAL_FRAMES[0][:-1] + b"\x00",
    )

    def collect(self, chunks: list[bytes]) -> list[bytes]:
        acc = FrameAccumulator()
        return [frame for chunk in chunks for frame in acc.feed(chunk)]

    def test_split_at_every_position(self) -> None:
        frames = [*REAL_FRAMES, self.LONG, REAL_FRAMES[0]]
        stream = b"".join(frames)
        for cut in range(len(stream) + 1):
            self.assertEqual(self.collect([stream[:cut], stream[cut:]]), frames, cut)
        self.assertEqual(self.collect([bytes([b]) for b in stream]), frames)

    def test_noise_before_and_between_frames(self) -> None:
        frames = [*REAL_FRAMES, self.LONG]
        for noise in self.NOISES:
            stream = b"".join(noise + frame for frame in frames)
            for cut in range(len(stream) + 1):
                self.assertEqual(self.collect([stream[:cut], stream[cut:]]), frames, (noise, cut))
            self.assertEqual(self.collect([bytes([b]) for b in stream]), frames, noise)

    def test_damaged_frame_does_not_hide_the_next_one(self) -> None:
        for pos in range(len(REAL_FRAMES[1])):
            damaged = bytearray(REAL_FRAMES[1])
            damaged[pos] ^= 0x01
            got = self.collect([bytes(damaged), self.LONG, REAL_FRAMES[0]])
            self.assertEqual(got, [self.LONG, REAL_FRAMES[0]], pos)


class ConfigStorePresetsTest(unittest.TestCase):
    def test_presets_and_compact_mode(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = ConfigStore(Path(td) / "config.json")
            presets = cfg.get_eq_presets()
            self.assertEqual(set(presets.keys()), set(DEFAULT_EQ_PRESETS.keys()))

            cfg.save_eq_preset("Mon Vinyle", [1, 2, 0, -1, 1, 2, 0], 2, 1)
            cfg.compact_mode = True

            reloaded = ConfigStore(Path(td) / "config.json")
            self.assertTrue(reloaded.compact_mode)
            self.assertEqual(
                reloaded.get_eq_presets()["Mon Vinyle"],
                {"bands": [1, 2, 0, -1, 1, 2, 0], "bass": 2, "treble": 1},
            )
            self.assertTrue(reloaded.delete_eq_preset("Mon Vinyle"))
            self.assertFalse(reloaded.delete_eq_preset("Inexistant"))


class ConfigStoreRobustnessTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "config.json"
        self.backup = self.dir / "config.json.bak"

    def test_damaged_file_is_kept(self) -> None:
        for content in (b'{"device_id": "pc-linux-abc", "eq_', b"[1, 2]", b"\xff\xfe\x00garbage"):
            with self.subTest(content):
                self.path.write_bytes(content)
                store = ConfigStore(self.path)
                self.assertTrue(self.backup.exists())
                self.assertEqual(self.backup.read_bytes(), content)
                self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["device_id"], store.device_id)

    def test_empty_file_does_not_replace_a_backup(self) -> None:
        self.backup.write_bytes(b"precieux")
        for content in (b"", b"\xef\xbb\xbf \r\n", b"\0" * 64):
            self.path.write_bytes(content)
            ConfigStore(self.path)
            self.assertEqual(self.backup.read_bytes(), b"precieux")

    def test_reading_the_language_leaves_a_damaged_file_alone(self) -> None:
        self.path.write_bytes(b"{")
        self.assertEqual(saved_language(self.path), "auto")
        self.assertEqual([p.name for p in self.dir.iterdir()], ["config.json"])

    def test_written_to_disk_before_being_replaced(self) -> None:
        steps: list[str] = []
        fsync, replace = os.fsync, os.replace
        with mock.patch.object(config.os, "fsync", lambda fd: (steps.append("fsync"), fsync(fd))), \
                mock.patch.object(config.os, "replace", lambda a, b: (steps.append("replace"), replace(a, b))):
            ConfigStore(self.path)
        self.assertEqual(steps, ["fsync", "replace"])
        self.assertEqual([p.name for p in self.dir.iterdir()], ["config.json"])

    @unittest.skipIf(sys.platform == "win32", "droits et liens POSIX")
    def test_new_file_is_private_and_link_target_folder_is_created(self) -> None:
        self.path.symlink_to(self.dir / "ailleurs" / "vrai.json")
        ConfigStore(self.path)
        self.assertTrue(self.path.is_symlink())
        self.assertEqual(stat.S_IMODE(self.path.stat().st_mode), 0o600)

    def test_unchanged_values_are_not_rewritten(self) -> None:
        store = ConfigStore(self.path)
        store.last_mac, store.last_name = "02:00:00:00:00:01", "The Stevie-LE"
        with mock.patch.object(store, "save") as save:
            store.last_mac, store.last_name = "02:00:00:00:00:01", "The Stevie-LE"
            save.assert_not_called()
            store.last_mac = "02:00:00:00:00:02"
            save.assert_called_once()

    def test_same_value_is_written_after_a_failed_save(self) -> None:
        store = ConfigStore(self.path)
        with mock.patch.object(config, "_replace", side_effect=PermissionError), self.assertRaises(PermissionError):
            store.last_mac = "02:00:00:00:00:01"
        store.last_mac = "02:00:00:00:00:01"
        self.assertEqual(ConfigStore(self.path).last_mac, "02:00:00:00:00:01")

    def test_incomplete_or_invalid_presets(self) -> None:
        presets = {
            "court": {"bands": [1, 2]},
            "faux": {"bands": [1, "x", None, 99, -99, 2, 3, 4], "bass": "?", "treble": float("inf")},
            "sans bandes": {"bands": None, "bass": 2},
        }
        self.path.write_text(json.dumps({"device_id": "pc-x", "eq_presets": presets}), encoding="utf-8")
        before = self.path.read_bytes()
        store = ConfigStore(self.path)
        self.assertEqual(store.get_eq_presets(), {
            "court": {"bands": [1, 2, 0, 0, 0, 0, 0], "bass": 0, "treble": 0},
            "faux": {"bands": [1, 0, 0, 5, -5, 2, 3], "bass": 0, "treble": 0},
            "sans bandes": {"bands": [0] * 7, "bass": 2, "treble": 0},
        })
        self.assertEqual(self.path.read_bytes(), before)
        store.save_eq_preset("nouveau", [3], 0, 0)
        self.assertEqual(store.data["eq_presets"]["nouveau"]["bands"], [3, 0, 0, 0, 0, 0, 0])


class XdgTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.old = Path(tmp.name) / "ancien"
        self.new = Path(tmp.name) / "xdg"
        self.old.mkdir()
        env = {k: v for k, v in os.environ.items() if k != "FLATPAK_ID"}
        for patcher in (
            mock.patch.dict(os.environ, env, clear=True),
            mock.patch.object(config, "OLD_CONFIG_DIR", self.old),
            mock.patch.object(config, "CONFIG_DIR", self.new),
            mock.patch.object(config, "CONFIG_PATH", self.new / "config.json"),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)

    def test_folders(self) -> None:
        home = Path("maison")
        xdg = {"XDG_CONFIG_HOME": "/xdg/config", "XDG_DATA_HOME": "/xdg/data"}
        self.assertEqual(
            user_dirs("linux", xdg, home), (Path("/xdg/config/philips-stevie"), Path("/xdg/data/philips-stevie"))
        )
        default = (home / ".config" / "philips-stevie", home / ".local" / "share" / "philips-stevie")
        for env in ({}, {"XDG_CONFIG_HOME": "", "XDG_DATA_HOME": "relatif"}):
            self.assertEqual(user_dirs("linux", env, home), default)

    @unittest.skipIf(sys.platform == "win32", "dossiers XDG")
    def test_settings_of_the_old_folder_are_taken_over(self) -> None:
        old = self.old / "config.json"
        old.write_text(json.dumps({"device_id": "pc-linux-ancien", "language": "de"}), encoding="utf-8")
        before = old.read_bytes()
        self.assertEqual(saved_language(), "de")
        self.assertFalse(self.new.exists())
        self.assertEqual(ConfigStore().device_id, "pc-linux-ancien")
        self.assertEqual(json.loads((self.new / "config.json").read_text(encoding="utf-8"))["language"], "de")
        # Ensuite, seul le nouveau fichier compte.
        ConfigStore().language = "it"
        self.assertEqual((saved_language(), old.read_bytes()), ("it", before))

    def test_another_path_never_reads_the_old_folder(self) -> None:
        (self.old / "config.json").write_text('{"device_id": "pc-linux-ancien"}', encoding="utf-8")
        with mock.patch.object(config, "CONFIG_PATH", self.new / "essai" / "config.json"):
            self.assertNotEqual(ConfigStore().device_id, "pc-linux-ancien")


class FotaAndMockOtaTest(unittest.TestCase):
    def setUp(self) -> None:
        # Un remplacement incomplet doit échouer ici, pas joindre le vrai serveur.
        patcher = mock.patch("socket.create_connection", side_effect=AssertionError("accès réseau dans un test"))
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_version_helpers_and_parse(self) -> None:
        self.assertEqual(normalize_version_str("0.0.55"), "00.00.55")
        self.assertEqual(normalize_version_str("V55"), "00.00.55")
        self.assertEqual(infer_version_from_filename(Path("Philips_TAV3000_V55_20261123.bin")), "00.00.55")
        st, body = _parse_fota_response(json.dumps({"statusCode": 415, "body": json.dumps({"message": "Latest"})}))
        self.assertEqual(st, 415)
        self.assertEqual(body["message"], "Latest")

    def test_check_latest_firmware_up_to_date_and_available(self) -> None:
        def fake_open_uptodate(req, timeout):
            url = req.full_url
            if url.endswith("/register"):
                payload = {"statusCode": 450, "body": json.dumps({"message": "exists"})}
            elif url.endswith("/signon"):
                payload = {"statusCode": 200, "body": json.dumps({"token": "tok-123"})}
            else:
                payload = {"statusCode": 415, "body": json.dumps({"message": "Already latest"})}
            return io.BytesIO(json.dumps(payload).encode("utf-8"))

        with mock.patch("philips_stevie.fota._open_https", side_effect=fake_open_uptodate):
            res = check_latest_firmware("02:00:00:00:00:01", "0.0.55")
            self.assertFalse(res.update_available)
            self.assertEqual(res.current_version, "00.00.55")

        def fake_open_avail(req, timeout):
            url = req.full_url
            if url.endswith("/register"):
                payload = {"statusCode": 200, "body": {"message": "ok"}}
            elif url.endswith("/signon"):
                payload = {"statusCode": 200, "body": {"token": "tok-456"}}
            else:
                payload = {
                    "statusCode": 200,
                    "body": {
                        "fwversion": "00.00.56",
                        "downloadurl": "https://example.com/fw.bin",
                        "firmwarehash": "abcdef",
                        "whatsnew": "Fixes",
                        "forceupgrade": False,
                    },
                }
            return io.BytesIO(json.dumps(payload).encode("utf-8"))

        with mock.patch("philips_stevie.fota._open_https", side_effect=fake_open_avail):
            res = check_latest_firmware("02:00:00:00:00:01", "0.0.55")
            self.assertTrue(res.update_available)
            self.assertEqual(res.latest_version, "00.00.56")
            self.assertEqual(res.md5_hash, "abcdef")

    def test_download_md5_verification(self) -> None:
        content = b"X" * 2048
        good_md5 = hashlib.md5(content).hexdigest()

        class FakeResp(io.BytesIO):
            headers = {"Content-Length": str(len(content))}
            def __enter__(self):
                return self
            def __exit__(self, *_a):
                self.close()

        with tempfile.TemporaryDirectory() as td:
            with mock.patch("philips_stevie.fota._open_https", return_value=FakeResp(content)):
                p = download_firmware("https://example.com/test_V56.bin", Path(td), expected_md5=good_md5)
                self.assertTrue(p.exists())
                self.assertEqual(p.read_bytes(), content)

            with mock.patch("philips_stevie.fota._open_https", return_value=FakeResp(content)):
                with self.assertRaises(ValueError):
                    download_firmware("https://example.com/bad.bin", Path(td), expected_md5="0" * 32)
                self.assertFalse((Path(td) / "bad.bin").exists())

    def test_ble_ota_manager_two_windows_and_reboot(self) -> None:
        fw_data = make_image(3000)
        sent: list[bytes] = []
        progress: list[int] = []
        completed: list[tuple[bool, str]] = []

        with tempfile.TemporaryDirectory() as td:
            fw_path = Path(td) / "Philips_TAV3000_V56.bin"
            fw_path.write_bytes(fw_data)

            mgr = BleOtaManager(
                write_fn=sent.append,
                get_mtu_fn=lambda: 517,
                on_progress=lambda _d, _t, pct, _txt: progress.append(pct),
                on_complete=lambda ok, msg: completed.append((ok, msg)),
                retry_delay_s=0.0,
                use_threads=False,
                resume_path=Path(td) / "ota_resume.json",
            )
            mgr.start(fw_path)
            self.assertEqual(parse_frame(sent[-1]).cmd, 4)

            mgr.handle_event({"type": "fw_update_size", "packet_size": 400})
            self.assertEqual(parse_frame(sent[-1]).cmd, 6)

            # Simulate resume offset mismatch -> SET_RBV(0) -> SET_CUR_VER -> START
            mgr.handle_event({"type": "fw_rbv", "rbv": 100})
            self.assertEqual(parse_frame(sent[-1]).cmd, 9)
            mgr.handle_event({"type": "fw_cur_ver", "version": "00.00.55"})
            self.assertEqual(parse_frame(sent[-1]).cmd, 22)
            mgr.handle_event({"type": "fw_rbv_ack"})
            self.assertEqual(parse_frame(sent[-1]).cmd, 25)
            mgr.handle_event({"type": "fw_cur_ver_ack"})
            self.assertEqual((parse_frame(sent[-1]).sub, parse_frame(sent[-1]).cmd), (2, 17))

            # Window 1: 0..1600
            sent.clear()
            mgr.handle_event({"type": "fw_ota_start_resp", "packet_size": 1600, "offset": 0})
            self.assertEqual(len(sent), 4)
            # Window 2: 1600..3000
            mgr.handle_event({"type": "fw_ota_packet_resp", "packet_size": 1400, "offset": 1600})
            self.assertEqual(len(sent), 8)
            # Verify reconstructed payload matches exact firmware bytes
            reconstructed = b"".join(parse_frame(f).ext[7:] for f in sent)
            self.assertEqual(reconstructed, fw_data)

            # End window (size=0) -> WAITING_REBOOT -> disconnect must be verified
            mgr.handle_event({"type": "fw_ota_packet_resp", "packet_size": 0, "offset": 3000})
            self.assertEqual(mgr.state, BleOtaManager.WAITING_REBOOT)
            reconnects: list[bool] = []
            mgr.set_verify_handler(reconnects.append)
            self.assertTrue(mgr.handle_disconnect())
            self.assertEqual(completed, [])
            self.assertEqual(mgr.state, BleOtaManager.VERIFYING)
            self.assertEqual(reconnects, [True])
            # The previous version was not given: matching the target proves nothing
            mgr.handle_event({"type": "fw_short_version", "version": "00.00.56"})
            self.assertEqual(len(completed), 1)
            self.assertFalse(completed[0][0])
            self.assertEqual(mgr.last_outcome, BleOtaManager.UNVERIFIED)

    def test_ble_ota_manager_cancel_and_midtransfer_disconnect(self) -> None:
        fw_data = make_image(1200)
        completed: list[tuple[bool, str]] = []
        with tempfile.TemporaryDirectory() as td:
            fw_path = Path(td) / "fw_V56.bin"
            fw_path.write_bytes(fw_data)
            mgr = BleOtaManager(
                write_fn=lambda _b: None,
                get_mtu_fn=lambda: 517,
                on_progress=lambda *_a: None,
                on_complete=lambda ok, msg: completed.append((ok, msg)),
                retry_delay_s=0.0,
                use_threads=False,
                resume_path=Path(td) / "ota_resume.json",
            )
            mgr.start(fw_path)
            mgr.cancel()
            self.assertFalse(mgr.is_active)
            self.assertEqual(completed[-1][0], False)

            mgr.start(fw_path)
            self.assertTrue(mgr.handle_disconnect())
            self.assertEqual(completed[-1][0], False)


if __name__ == "__main__":
    unittest.main()
