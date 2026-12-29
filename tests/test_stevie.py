"""Comprehensive unit tests for Philips TAV3000 protocol, presets, FOTA & mock BLE OTA."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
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

from philips_stevie.config import DEFAULT_EQ_PRESETS, ConfigStore  # noqa: E402
from philips_stevie.fota import (  # noqa: E402
    BleOtaManager,
    _parse_fota_response,
    check_latest_firmware,
    download_firmware,
    infer_version_from_filename,
    normalize_version_str,
)
from test_fota import make_image  # noqa: E402
from philips_stevie.protocol import (  # noqa: E402
    PLAYBACK_NEXT,
    PLAYBACK_PLAY_PAUSE,
    PLAYBACK_PREV,
    REMOTE_KEYS,
    build_frame,
    cmd_auracast_rx_cur_name,
    cmd_auracast_rx_list,
    cmd_auracast_rx_select,
    cmd_fw_update_complete,
    cmd_fw_update_packet,
    cmd_fw_update_start,
    cmd_get_fw_cur_ver,
    cmd_get_fw_rbv,
    cmd_get_fw_update_size,
    cmd_get_fw_version,
    cmd_get_playback_ctrl,
    cmd_get_sonic_play,
    cmd_get_sonic_timer,
    cmd_get_sonic_volume,
    cmd_playback_ctrl,
    cmd_remote_key,
    cmd_set_auracast_tx_start_stop,
    cmd_set_fw_cur_ver,
    cmd_set_fw_rbv,
    cmd_set_sonic_play,
    cmd_set_sonic_timer,
    cmd_set_sonic_volume,
    decode_source_mask,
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
        self.assertTrue(parse_frame(cmd_fw_update_complete()).checksum_ok)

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


class FotaAndMockOtaTest(unittest.TestCase):
    def test_version_helpers_and_parse(self) -> None:
        self.assertEqual(normalize_version_str("0.0.55"), "00.00.55")
        self.assertEqual(normalize_version_str("V55"), "00.00.55")
        self.assertEqual(infer_version_from_filename(Path("Philips_TAV3000_V55_20261123.bin")), "00.00.55")
        st, body = _parse_fota_response(json.dumps({"statusCode": 415, "body": json.dumps({"message": "Latest"})}))
        self.assertEqual(st, 415)
        self.assertEqual(body["message"], "Latest")

    def test_check_latest_firmware_up_to_date_and_available(self) -> None:
        def fake_urlopen_uptodate(req, timeout=20.0):
            url = req.full_url
            if url.endswith("/register"):
                payload = {"statusCode": 450, "body": json.dumps({"message": "exists"})}
            elif url.endswith("/signon"):
                payload = {"statusCode": 200, "body": json.dumps({"token": "tok-123"})}
            else:
                payload = {"statusCode": 415, "body": json.dumps({"message": "Already latest"})}
            return io.BytesIO(json.dumps(payload).encode("utf-8"))

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen_uptodate):
            res = check_latest_firmware("02:00:00:00:00:01", "0.0.55")
            self.assertFalse(res.update_available)
            self.assertEqual(res.current_version, "00.00.55")

        def fake_urlopen_avail(req, timeout=20.0):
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

        with mock.patch("urllib.request.urlopen", side_effect=fake_urlopen_avail):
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
        fw_data = make_image(1500)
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

            # Window 1: 0..800
            sent.clear()
            mgr.handle_event({"type": "fw_ota_start_resp", "packet_size": 800, "offset": 0})
            self.assertEqual(len(sent), 2)
            # Window 2: 800..1500
            mgr.handle_event({"type": "fw_ota_packet_resp", "packet_size": 700, "offset": 800})
            self.assertEqual(len(sent), 4)
            # Verify reconstructed payload matches exact firmware bytes
            reconstructed = b"".join(parse_frame(f).ext[7:] for f in sent)
            self.assertEqual(reconstructed, fw_data)

            # End window (size=0) -> WAITING_REBOOT -> disconnect must be verified
            mgr.handle_event({"type": "fw_ota_packet_resp", "packet_size": 0, "offset": 1500})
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
