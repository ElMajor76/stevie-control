"""Tests des mises à jour firmware : contrôle d'image, sécurité du transfert et vérification."""

from __future__ import annotations

import hashlib
import io
import json
import os
from pathlib import Path
import socket
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request
import zlib

os.environ["STEVIE_LANG"] = "fr"  # avant tout import de philips_stevie
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from philips_stevie import fota  # noqa: E402
from philips_stevie.fota import (  # noqa: E402
    BleOtaManager,
    download_firmware,
    infer_version_from_filename,
    parse_strict_version,
    read_firmware_file,
    validate_firmware_image,
)
from philips_stevie.protocol import build_frame, parse_event, parse_frame  # noqa: E402


_network_attempts: list[str] = []


def _refuse_network(*args, **_kwargs):
    _network_attempts.append(repr(args))
    raise AssertionError(f"accès réseau réel pendant un test : {args!r}")


def setUpModule() -> None:
    """Aucun test de ce fichier ne doit pouvoir joindre un vrai serveur."""
    for target, name in ((socket, "getaddrinfo"), (socket, "create_connection"), (socket.socket, "connect")):
        patcher = mock.patch.object(target, name, _refuse_network)
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


def tearDownModule() -> None:
    # Même si le code testé a avalé l'erreur.
    if _network_attempts:
        raise AssertionError(f"accès réseau réels : {_network_attempts}")


def make_image(size: int = 3000, model: bytes = b"The Stevie-LE", seed: int = 0) -> bytes:
    """Image factice au format officiel zklx : CRC32 à l'offset 4, taille à l'offset 8, nom BLE."""
    base = bytearray(_make_zklx_image(model=model))
    if size > len(base):
        pad_len = size - len(base)
        base.extend((i * 7 + seed) % 31 for i in range(pad_len))
    struct.pack_into("<I", base, 8, len(base))
    struct.pack_into("<I", base, 4, zlib.crc32(base[8:]))
    return bytes(base)


class FakeClock:
    """Horloge et minuteurs simulés : aucun délai réel."""

    def __init__(self) -> None:
        self.now = 0.0
        self.timers: list[list] = []

    def schedule(self, delay, callback):
        timer = [self.now + delay, callback]
        self.timers.append(timer)
        return lambda: self.timers.remove(timer) if timer in self.timers else None

    def advance(self, seconds: float) -> None:
        end = self.now + seconds
        while due := [t for t in self.timers if t[0] <= end]:
            timer = min(due, key=lambda t: t[0])
            self.timers.remove(timer)
            self.now = max(self.now, timer[0])
            timer[1]()
        self.now = end


class ImageValidationTest(unittest.TestCase):
    def test_accepts_conforming_image(self) -> None:
        data = make_image()
        check = validate_firmware_image(data)
        self.assertEqual((check.size, check.md5), (len(data), hashlib.md5(data).hexdigest()))
        self.assertFalse(check.md5_verified)
        self.assertEqual(check.warnings, ())

    def test_refuses_truncated_corrupted_or_foreign_files(self) -> None:
        good = make_image()
        corrupted = bytearray(good)
        corrupted[-1] ^= 1
        for label, data in (
            ("tronquée", good[:-1]),
            ("rallongée", good + b"\x00"),
            ("corrompue", bytes(corrupted)),
            ("minuscule", good[:100]),
            ("vide", b""),
            ("quelconque", b"\xaa" * 3000),
            ("sans modèle", make_image(model=b"\x00")),
            ("nom prolongé", make_image(model=b"The Stevie-LEX")),
        ):
            with self.subTest(label), self.assertRaises(ValueError):
                validate_firmware_image(data)

    def test_other_model_is_refused_even_with_official_md5(self) -> None:
        for model in (b"The Stevie Pro-LE", b"Philips TAV5000-LE", b"The Tina-LE-A", b"The Stevie Pro"):
            data = make_image(model=model)
            for md5 in (None, hashlib.md5(data).hexdigest()):
                with self.subTest(model=model, md5=md5), self.assertRaisesRegex(ValueError, "autre modèle"):
                    validate_firmware_image(data, md5)

    def test_verified_official_md5_turns_format_problems_into_warnings(self) -> None:
        data = make_image()[:-1]
        check = validate_firmware_image(data, hashlib.md5(data).hexdigest().upper())
        self.assertTrue(check.md5_verified)
        self.assertEqual(len(check.warnings), 1)
        with self.assertRaisesRegex(ValueError, "MD5"):
            validate_firmware_image(make_image(), "0" * 32)
        for absent in (None, "", "  "):
            with self.assertRaises(ValueError):
                validate_firmware_image(data, absent)

    def test_strict_versions(self) -> None:
        for text, expected in (
            ("0.0.55", "00.00.55"), ("V00.00.56", "00.00.56"), ("V55", "00.00.55"), ("000056", "00.00.56"),
            ("", None), (None, None), ("00.00.00", None), ("V155", None), ("1.2.345", None),
            ("1.2.3.4", None), ("inconnue", None), ("  .  .  ", None),
        ):
            with self.subTest(text):
                self.assertEqual(parse_strict_version(text), expected)
        self.assertIsNone(infer_version_from_filename(Path("firmware.bin")))
        self.assertIsNone(infer_version_from_filename(Path("fw_V155.bin")))


class DownloadTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def test_https_only(self) -> None:
        with mock.patch.object(urllib.request.OpenerDirector, "open") as opened:
            for url in ("http://example.com/fw.bin", "file:///etc/passwd", "ftp://example.com/fw.bin", "fw.bin"):
                with self.subTest(url), self.assertRaisesRegex(ValueError, "HTTPS"):
                    download_firmware(url, self.dir)
            opened.assert_not_called()
        handler = fota._HttpsOnlyRedirectHandler()
        req = urllib.request.Request("https://example.com/fw.bin")
        with self.assertRaisesRegex(ValueError, "HTTPS"):
            handler.redirect_request(req, None, 302, "Found", {}, "http://example.com/fw.bin")
        self.assertIsNotNone(handler.redirect_request(req, None, 302, "Found", {}, "https://cdn.example.com/fw.bin"))

    def test_incomplete_or_oversized_download_leaves_nothing(self) -> None:
        class Resp(io.BytesIO):
            headers = {"Content-Length": "5000"}

        with mock.patch.object(fota, "_open_https", return_value=Resp(b"x" * 4000)):
            with self.assertRaisesRegex(ValueError, "incomplet"):
                download_firmware("https://example.com/fw.bin", self.dir)
        with mock.patch.object(fota, "_open_https", return_value=Resp(b"x" * 5000)), mock.patch.object(
            fota, "MAX_FW_SIZE", 4096
        ):
            with self.assertRaisesRegex(ValueError, "volumineux"):
                download_firmware("https://example.com/fw.bin", self.dir)
        self.assertEqual(list(self.dir.iterdir()), [])


    def download(self, url: str = "https://example.com/fw.bin", body: bytes = b"x" * 5000, **headers) -> Path:
        resp = Response(body)
        resp.headers = headers
        with mock.patch.object(fota, "_open_https", return_value=resp):
            return download_firmware(url, self.dir)

    def test_unsafe_names_never_leave_the_folder(self) -> None:
        for tail in ("", "..", "a/..", ".", "%2e%2e", "..%2f..%2f.bashrc", ".hidden"):
            with self.subTest(tail):
                path = self.download(f"https://example.com/{tail}")
                self.assertEqual(path, self.dir / "philips_firmware.bin")
        self.assertEqual(self.download("https://example.com/x/Philips%20V56.bin").name, "Philips_V56.bin")
        self.assertEqual(len(list(self.dir.iterdir())), 2)

    def test_link_to_another_folder_is_refused(self) -> None:
        outside = self.dir / "ailleurs" / "cible"
        outside.parent.mkdir()
        try:
            (self.dir / "fw.bin").symlink_to(outside)
        except OSError:
            self.skipTest("liens symboliques indisponibles")
        with self.assertRaises(OSError):
            self.download()
        self.assertFalse(outside.exists())

    def test_temporary_file_does_not_follow_a_planted_link(self) -> None:
        victim = self.dir / "victime"
        victim.write_bytes(b"intact")
        try:
            (self.dir / ".fw.bin.part").symlink_to(victim)
        except OSError:
            self.skipTest("liens symboliques indisponibles")
        with mock.patch.object(fota.os, "fsync") as fsync:
            self.assertEqual(self.download().read_bytes(), b"x" * 5000)
        fsync.assert_called_once()
        self.assertEqual(victim.read_bytes(), b"intact")

    def test_content_length_is_bounded_and_parsed_safely(self) -> None:
        resp = Response(b"x" * 5000)
        resp.headers = {"Content-Length": str(fota.MAX_FW_SIZE + 1)}
        with mock.patch.object(fota, "_open_https", return_value=resp), \
                mock.patch.object(resp, "read") as read, self.assertRaisesRegex(ValueError, "volumineux"):
            download_firmware("https://example.com/fw.bin", self.dir)
        read.assert_not_called()
        self.assertEqual(list(self.dir.iterdir()), [])
        for value in ("beaucoup", "-5", "", "²"):
            with self.subTest(value):
                self.assertEqual(self.download(**{"Content-Length": value}).stat().st_size, 5000)


class Response(io.BytesIO):
    status = 200
    headers: dict = {}


class ReadFirmwareFileTest(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "fw_V56.bin"

    def test_size_is_checked_before_reading(self) -> None:
        with mock.patch.object(fota, "MAX_FW_SIZE", 4096):
            self.path.write_bytes(b"x" * 4096)
            self.assertEqual(read_firmware_file(self.path), b"x" * 4096)
            self.path.write_bytes(b"x" * 4097)
            with mock.patch.object(Path, "open") as opened, self.assertRaisesRegex(ValueError, "4097"):
                read_firmware_file(self.path)
            opened.assert_not_called()
            with self.assertRaises(ValueError):  # start() passe par la même lecture
                BleOtaManager(mock.Mock(), lambda: 517, mock.Mock(), mock.Mock()).start(self.path)

    def test_file_growing_after_the_check_is_refused(self) -> None:
        self.path.write_bytes(b"x")
        with mock.patch.object(fota, "MAX_FW_SIZE", 4096), \
                mock.patch.object(Path, "open", return_value=io.BytesIO(b"x" * 9000)), self.assertRaises(ValueError):
            read_firmware_file(self.path)

    def test_only_regular_files(self) -> None:
        for path in (self.path, self.path.parent):  # absent, dossier
            with self.assertRaises(OSError):
                read_firmware_file(path)
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.path)
            with mock.patch.object(Path, "open") as opened, self.assertRaises(OSError):
                read_firmware_file(self.path)
            opened.assert_not_called()  # l'ouverture d'un tube bloquerait


class ServerTest(unittest.TestCase):
    """Réponses simulées : aucune requête ne part vers le serveur."""

    def test_network_guard_blocks_unmocked_requests(self) -> None:
        for call in (
            lambda: fota.check_latest_firmware("02:00:00:00:00:01", "0.0.55", base_url="https://example.invalid/"),
            lambda: download_firmware("https://example.invalid/fw.bin", Path(tempfile.gettempdir())),
        ):
            with self.assertRaisesRegex(AssertionError, "réseau réel"):
                call()
        self.assertTrue(_network_attempts)
        _network_attempts.clear()

    def check(self, *bodies) -> tuple[fota.FotaCheckResult, mock.Mock]:
        replies = [b if isinstance(b, (bytes, Exception)) else json.dumps(b).encode() for b in bodies]
        with mock.patch.object(
            urllib.request.OpenerDirector, "open",
            side_effect=[r if isinstance(r, Exception) else Response(r) for r in replies],
        ) as opened:
            return fota.check_latest_firmware("02:00:00:00:00:01", "0.0.55"), opened

    REGISTERED = {"statusCode": 450, "body": "{}"}
    SIGNED_ON = {"statusCode": 200, "body": {"token": "jeton"}}

    def latest(self, body) -> fota.FotaCheckResult:
        return self.check(self.REGISTERED, self.SIGNED_ON, {"statusCode": 200, "body": body})[0]

    def test_null_fields_are_not_an_update(self) -> None:
        res = self.latest(dict.fromkeys(("fwversion", "downloadurl", "firmwarehash", "whatsnew", "forceupgrade", "message")))
        self.assertFalse(res.update_available)
        self.assertEqual((res.latest_version, res.download_url, res.md5_hash, res.whats_new), (None, None, None, ""))
        self.assertFalse(res.force_upgrade)
        self.assertIn("à jour", res.message)
        self.assertFalse(self.latest(None).update_available)
        self.assertFalse(self.latest("null").update_available)

    def test_available_update_and_force_flag(self) -> None:
        for value, expected in ((True, True), ("true", True), (1, True), (False, False), ("false", False), ("0", False)):
            with self.subTest(value=value):
                res = self.latest(json.dumps({"downloadurl": " https://example.com/fw.bin ", "forceupgrade": value}))
                self.assertTrue(res.update_available)
                self.assertEqual(res.download_url, "https://example.com/fw.bin")
                self.assertIs(res.force_upgrade, expected)

    def test_malformed_answers_are_clean_errors(self) -> None:
        def http_error() -> Exception:
            return urllib.error.HTTPError("https://example.com", 502, "Bad", {}, io.BytesIO(b"<html>"))

        for reply in (b"null", b"[1]", b'"x"', b"<html>", {"statusCode": None}, {"statusCode": "abc"},
                      {"statusCode": [], "body": {"message": None}}, http_error()):
            with self.subTest(reply=reply), self.assertRaises(RuntimeError) as caught:
                self.check(reply)
            self.assertNotIn("None", str(caught.exception))

    def test_requests_require_https(self) -> None:
        with mock.patch.object(urllib.request.OpenerDirector, "open") as opened, \
                self.assertRaisesRegex(ValueError, "HTTPS"):
            fota.check_latest_firmware("02:00:00:00:00:01", "0.0.55", base_url="http://example.com/")
        opened.assert_not_called()
        _res, opened = self.check(self.REGISTERED, self.SIGNED_ON, {"statusCode": 415})
        self.assertEqual(opened.call_count, 3)
        self.assertEqual(opened.call_args.args[0].get_header("Authorization"), "Bearer jeton")

    def test_token_is_not_sent_to_another_server(self) -> None:
        req = urllib.request.Request("https://example.com/a", headers={"Authorization": "Bearer jeton"})
        for url, kept in (
            ("https://example.com/b", True), ("https://example.com:443/b", True),
            ("https://example.com:8443/b", False), ("https://autre.example.com/b", False),
        ):
            with self.subTest(url):
                new = fota._HttpsOnlyRedirectHandler().redirect_request(req, None, 302, "Found", {}, url)
                self.assertEqual(new.has_header("Authorization"), kept)


class OtaTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.resume_path = self.dir / "etat" / "ota_resume.json"
        self.image = make_image()
        self.fw = self.dir / "Philips_TAV3000_V56.bin"
        self.fw.write_bytes(self.image)
        self.clock = FakeClock()
        self.sent: list[bytes] = []
        self.completed: list[tuple[bool, str]] = []
        self.verify_calls: list[bool] = []
        self.mgr = self.make_manager()

    def make_manager(self, **kwargs) -> BleOtaManager:
        options = dict(
            write_fn=self.sent.append,
            get_mtu_fn=lambda: 517,
            on_progress=lambda *_a: None,
            on_complete=lambda ok, msg: self.completed.append((ok, msg)),
            retry_delay_s=0.0,
            use_threads=False,
            resume_path=self.resume_path,
            schedule_fn=self.clock.schedule,
            clock=lambda: self.clock.now,
        )
        mgr = BleOtaManager(**{**options, **kwargs})
        mgr.set_verify_handler(self.verify_calls.append)
        return mgr

    def ev(self, etype: str, **fields) -> bool:
        return self.mgr.handle_event({"type": etype, **fields})

    def last_cmd(self) -> tuple[int, int]:
        pkt = parse_frame(self.sent[-1])
        return pkt.sub, pkt.cmd

    def advance_to(self, state: str, **start_kwargs) -> None:
        """Mène une nouvelle session jusqu'à l'étape voulue par le chemin normal."""
        m = self.mgr
        m.start(self.fw, **{"current_version": "0.0.55", **start_kwargs})
        if state == m.GET_SIZE:
            return
        self.ev("fw_update_size", packet_size=489)
        if state == m.GET_RBV:
            return
        if state in (m.GET_CUR_VER, m.SET_RBV):
            self.ev("fw_rbv", rbv=100)
            if state == m.SET_RBV:
                self.ev("fw_cur_ver", version="00.00.55")
            return
        self.ev("fw_rbv", rbv=0)
        if state == m.SET_CUR_VER:
            return
        self.ev("fw_cur_ver_ack")
        if state == m.START:
            return
        self.ev("fw_ota_start_resp", packet_size=2000, offset=0)
        if state == m.TRANSFERRING:
            return
        self.ev("fw_ota_packet_resp", packet_size=1000, offset=2000)
        self.ev("fw_ota_packet_resp", packet_size=0, offset=3000)
        if state == m.WAITING_REBOOT:
            return
        m.handle_disconnect()

    STATES = (
        "GET_SIZE", "GET_RBV", "GET_CUR_VER", "SET_RBV", "SET_CUR_VER",
        "START", "TRANSFERRING", "WAITING_REBOOT", "VERIFYING",
    )

    def each_state(self, states=STATES):
        for state in states:
            with self.subTest(state=state):
                self.setUp()
                self.advance_to(state)
                self.assertEqual(self.mgr.state, state)
                yield state


class DisabledTest(OtaTestCase):
    def test_nothing_is_sent_when_disabled(self) -> None:
        with mock.patch.object(fota, "FIRMWARE_UPDATE_ENABLED", False), \
                mock.patch.object(urllib.request.OpenerDirector, "open") as opened, \
                mock.patch.object(fota, "_open_https") as open_https:
            for action in (
                lambda: self.mgr.start(self.fw, current_version="0.0.55"),
                lambda: fota.check_latest_firmware("02:00:00:00:00:01", "0.0.55"),
                lambda: download_firmware("https://example.com/fw.bin", self.fw.parent),
            ):
                with self.assertRaisesRegex(RuntimeError, "désactivées"):
                    action()
        self.assertEqual((self.sent, self.mgr.state, self.completed), ([], "IDLE", []))
        opened.assert_not_called()
        open_https.assert_not_called()

    def test_environment_variable(self) -> None:
        code = "from philips_stevie import fota; print(fota.FIRMWARE_UPDATE_ENABLED)"
        for value, expected in ((None, "True"), ("1", "True"), ("0", "False")):
            env = {**os.environ, "PYTHONPATH": str(ROOT / "src")}
            env.pop("STEVIE_FIRMWARE_UPDATE", None)
            if value is not None:
                env["STEVIE_FIRMWARE_UPDATE"] = value
            res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, timeout=30)
            self.assertEqual(res.stdout.strip(), expected, res.stderr)


class OtaSessionTest(OtaTestCase):
    def test_timeout_at_every_step(self) -> None:
        for state in self.each_state():
            delay = BleOtaManager.DEFAULT_TIMEOUTS[state]
            self.clock.advance(delay - 1)
            self.assertEqual(self.completed, [])
            self.clock.advance(2)
            self.assertEqual(len(self.completed), 1)
            self.assertFalse(self.completed[0][0])
            self.assertFalse(self.mgr.is_active)
            self.assertEqual(self.mgr.last_outcome, "unverified" if state == "VERIFYING" else "failure")
            self.assertEqual(self.clock.timers, [])

    def test_reboot_delay_is_longer_and_delays_are_injectable(self) -> None:
        delays = BleOtaManager.DEFAULT_TIMEOUTS
        self.assertGreater(delays["WAITING_REBOOT"], delays["TRANSFERRING"])
        self.mgr = self.make_manager(timeouts={"GET_SIZE": 2.0})
        self.advance_to("GET_SIZE")
        self.clock.advance(2.1)
        self.assertEqual(len(self.completed), 1)

    def test_slow_but_progressing_transfer_does_not_time_out(self) -> None:
        def slow_write(frame: bytes) -> None:
            self.sent.append(frame)
            if parse_frame(frame).cmd == 18:
                self.clock.advance(20)

        self.mgr = self.make_manager(write_fn=slow_write)
        self.advance_to("TRANSFERRING")  # 5 paquets, 100 s simulées pour un délai de 30 s
        self.assertEqual(self.completed, [])
        self.clock.advance(31)
        self.assertEqual(len(self.completed), 1)

    def test_cancel_at_every_step_then_late_events(self) -> None:
        for _state in self.each_state(self.STATES[:7]):
            self.assertTrue(self.mgr.cancel())
            self.assertFalse(self.mgr.cancel())
            self.mgr.handle_disconnect()
            self.clock.advance(1000)
            n_sent = len(self.sent)
            for late in ("fw_update_size", "fw_rbv", "fw_cur_ver_ack", "fw_ota_packet_resp", "fw_ota_complete_notify"):
                self.ev(late, packet_size=489, offset=0, success=True)
            self.assertEqual(len(self.sent), n_sent)
            self.assertEqual(self.completed, [(False, "Mise à jour annulée.")])

    def test_cancel_refused_once_image_is_received(self) -> None:
        self.advance_to("WAITING_REBOOT")
        self.assertFalse(self.mgr.can_cancel)
        self.assertFalse(self.mgr.cancel())
        self.assertTrue(self.mgr.is_active)
        self.assertEqual(self.completed, [])

    def test_disconnect_at_every_step_fails_once(self) -> None:
        for _state in self.each_state(self.STATES[:7]):
            self.assertTrue(self.mgr.handle_disconnect())
            self.assertFalse(self.mgr.handle_disconnect())
            self.mgr.cancel()
            self.clock.advance(1000)
            self.assertEqual(len(self.completed), 1)
            self.assertFalse(self.completed[0][0])
            self.assertEqual(self.verify_calls, [])

    def test_simultaneous_endings_complete_once(self) -> None:
        for _ in range(30):
            self.setUp()
            self.advance_to("TRANSFERRING")
            timer = self.clock.timers[0][1]
            self.clock.now += 1000
            barrier = threading.Barrier(4)

            def run(fn, barrier=barrier):
                barrier.wait(5)
                fn()

            fail = lambda: self.ev("fw_ota_complete_notify", success=False, code=2)  # noqa: E731
            threads = [
                threading.Thread(target=run, args=(fn,))
                for fn in (self.mgr.cancel, self.mgr.handle_disconnect, timer, fail)
            ]
            for t in threads:
                t.start()
            for t in threads:
                t.join(5)
            self.assertEqual(len(self.completed), 1)

    def test_late_events_do_not_disturb_next_session(self) -> None:
        self.advance_to("TRANSFERRING")
        self.mgr.cancel()
        self.advance_to("GET_SIZE")
        n_sent = len(self.sent)
        self.ev("fw_ota_packet_resp", packet_size=1000, offset=2000)
        self.ev("fw_ota_complete_notify", success=False, code=2)
        self.ev("fw_ota_complete_notify", success=True, code=1)
        self.assertEqual(self.mgr.state, "GET_SIZE")
        self.assertEqual(len(self.sent), n_sent)
        self.assertEqual(len(self.completed), 1)

    def test_write_error_fails_once_after_five_attempts(self) -> None:
        writer = mock.Mock(side_effect=RuntimeError("bus"))
        self.mgr = self.make_manager(write_fn=writer)
        self.mgr.start(self.fw)
        self.assertEqual(writer.call_count, 5)
        self.assertEqual(len(self.completed), 1)
        self.assertIn("bus", self.completed[0][1])

    def test_threaded_writes_leave_caller_and_stale_worker_never_writes(self) -> None:
        entered, release = threading.Event(), threading.Event()
        writers: list[int] = []
        frames: list[bytes] = []

        def blocking_write(frame: bytes) -> None:
            writers.append(threading.get_ident())
            frames.append(frame)
            if len(frames) == 1:
                entered.set()
                release.wait(5)
                raise RuntimeError("trop tard")

        self.mgr = self.make_manager(write_fn=blocking_write, use_threads=True)
        self.mgr.start(self.fw)  # rend la main alors que l'écriture est bloquée
        self.assertTrue(entered.wait(5))
        self.assertNotIn(threading.get_ident(), writers)
        self.assertTrue(self.mgr.cancel())
        with self.assertRaisesRegex(RuntimeError, "réessayez"):
            self.mgr.start(self.fw)
        release.set()
        pause = threading.Event()
        for _ in range(500):
            if not self.mgr._job_running:
                break
            pause.wait(0.01)
        self.assertEqual(len(frames), 1)  # aucun nouvel essai de l'ancienne session
        self.mgr.start(self.fw)
        for _ in range(500):
            if len(frames) == 2:
                break
            pause.wait(0.01)
        self.assertEqual(parse_frame(frames[1]).cmd, 4)
        self.mgr.cancel()
        self.assertEqual(len(self.completed), 2)

    def test_threaded_transfer_sends_exact_image(self) -> None:
        done = threading.Event()

        def device(frame: bytes) -> None:
            self.sent.append(frame)
            pkt = parse_frame(frame)
            if pkt.cmd == 4:
                self.ev("fw_update_size", packet_size=489)
            elif (pkt.sub, pkt.cmd) == (1, 6):
                self.ev("fw_rbv", rbv=0)
            elif pkt.cmd == 25:
                self.ev("fw_cur_ver_ack")
            elif (pkt.sub, pkt.cmd) == (2, 17):
                self.ev("fw_ota_start_resp", packet_size=2000, offset=0)
            elif pkt.cmd == 18:
                got = len(self.payload())
                if got == 2000:
                    self.ev("fw_ota_packet_resp", packet_size=1000, offset=2000)
                elif got == 3000:  # réponse reçue avant même la fin de l'écriture
                    self.ev("fw_ota_packet_resp", packet_size=0, offset=3000)
                    done.set()

        self.mgr = self.make_manager(write_fn=device, use_threads=True)
        self.mgr.start(self.fw)
        self.assertTrue(done.wait(5))
        self.assertEqual(self.payload(), self.image)
        self.assertEqual(self.mgr.state, "WAITING_REBOOT")
        self.assertEqual(self.completed, [])

    def payload(self) -> bytes:
        pkts = [parse_frame(f) for f in list(self.sent)]
        return b"".join(p.ext[7:] for p in pkts if (p.sub, p.cmd) == (2, 18))

    def test_is_active_only_while_closing_would_hurt(self) -> None:
        for state in self.each_state():
            self.assertEqual(self.mgr.is_active, state != "VERIFYING")
        with self.assertRaisesRegex(RuntimeError, "vérification"):
            self.mgr.start(self.fw)

    # ---------------- Refus avant envoi ----------------

    def test_nothing_is_sent_when_start_is_refused(self) -> None:
        other = self.dir / "fw_V57.bin"
        other.write_bytes(make_image(model=b"The Stevie Pro-LE"))
        cut = self.dir / "fw_V58.bin"
        cut.write_bytes(self.image[:-10])
        unnamed = self.dir / "firmware.bin"
        unnamed.write_bytes(self.image)
        for path, kwargs in (
            (other, {}), (cut, {}), (unnamed, {}),
            (unnamed, {"target_version": "00.00.00"}), (unnamed, {"target_version": "?"}),
            (self.fw, {"official_md5": "0" * 32}), (self.fw, {"expected_md5": "0" * 32}),
        ):
            with self.subTest(path=path.name, **kwargs), self.assertRaises(ValueError):
                self.mgr.start(path, **kwargs)
            self.assertFalse(self.mgr.is_active)
        self.assertEqual((self.sent, self.completed), ([], []))

    # ---------------- Fenêtres demandées par la platine ----------------

    def test_incoherent_windows_stop_the_transfer(self) -> None:
        cases = {
            "départ non nul": ("START", "fw_ota_start_resp", 1000, 500),
            "fin dès le départ": ("START", "fw_ota_start_resp", 0, 0),
            "fenêtre au-delà de la fin": ("START", "fw_ota_start_resp", 3001, 0),
            "fenêtre négative": ("START", "fw_ota_start_resp", 0x8000, 0),
            "trou": ("TRANSFERRING", "fw_ota_packet_resp", 500, 2100),
            "décalage hors image": ("TRANSFERRING", "fw_ota_packet_resp", 100, 9000),
            "arrêt prématuré": ("TRANSFERRING", "fw_ota_packet_resp", 0, 3000),
        }
        for label, (state, etype, window, offset) in cases.items():
            with self.subTest(label):
                self.setUp()
                self.advance_to(state)
                n_sent = len(self.sent)
                self.ev(etype, packet_size=window, offset=offset)
                self.assertEqual(len(self.sent), n_sent)
                self.assertEqual(self.mgr.last_outcome, "failure")
                self.assertEqual(len(self.completed), 1)

    def test_repeated_window_is_allowed_but_not_forever(self) -> None:
        self.advance_to("TRANSFERRING")
        for _ in range(BleOtaManager.MAX_STALLED_WINDOWS):
            self.ev("fw_ota_packet_resp", packet_size=1000, offset=1000)
            self.assertEqual(self.mgr.state, "TRANSFERRING")
        self.ev("fw_ota_packet_resp", packet_size=1000, offset=1000)
        self.assertEqual(self.mgr.last_outcome, "failure")

    def test_truncated_answers_end_with_a_timeout(self) -> None:
        for state, cmd, ext in (("GET_SIZE", 84, b"\x00"), ("GET_RBV", 86, b"\x00" * 4)):
            with self.subTest(state):
                self.setUp()
                self.advance_to(state)
                n_sent = len(self.sent)
                pkt = parse_frame(build_frame(16, 1, cmd, ext=ext))
                self.assertIsNone(parse_event(pkt))  # rien n'est inventé : le gestionnaire ne reçoit rien
                self.clock.advance(BleOtaManager.DEFAULT_TIMEOUTS[state] + 1)
                self.assertEqual((self.mgr.state, self.mgr.last_outcome), ("IDLE", "failure"))
                self.assertEqual((len(self.completed), len(self.sent), self.clock.timers), (1, n_sent, []))
                self.mgr.start(self.fw)
                self.assertEqual(self.mgr.state, "GET_SIZE")

    def test_invalid_packet_size_is_refused(self) -> None:
        self.advance_to("GET_SIZE")
        self.ev("fw_update_size", packet_size=0)
        self.assertEqual(self.mgr.last_outcome, "failure")

    def test_complete_notify_before_whole_image_is_a_failure(self) -> None:
        self.advance_to("TRANSFERRING")
        self.ev("fw_ota_complete_notify", success=True, code=1)
        self.assertEqual(self.mgr.last_outcome, "failure")


class OtaResumeTest(OtaTestCase):
    def interrupt(self, device: str = "AA") -> None:
        self.advance_to("TRANSFERRING", device_id=device)
        self.mgr.handle_disconnect()
        self.sent.clear()
        # Nouveau gestionnaire : l'image mémorisée doit survivre au redémarrage de l'application
        self.mgr = self.make_manager()

    def retry(self, rbv: int = 2000, version: str = "00.00.56", device: str = "AA", **kwargs) -> None:
        self.mgr.start(self.fw, device_id=device, **kwargs)
        self.ev("fw_update_size", packet_size=489)
        self.ev("fw_rbv", rbv=rbv)
        self.ev("fw_cur_ver", version=version)

    def assert_restarts_from_zero(self) -> None:
        self.assertEqual(self.mgr.state, "SET_RBV")
        self.assertEqual(self.last_cmd(), (1, 22))
        self.assertEqual(parse_frame(self.sent[-1]).ext[-4:], b"\x00" * 4)

    def test_same_image_resumes(self) -> None:
        self.interrupt()
        self.retry()
        self.assertEqual(self.last_cmd(), (2, 17))
        self.ev("fw_ota_start_resp", packet_size=1000, offset=2000)
        data = b"".join(parse_frame(f).ext[7:] for f in self.sent if parse_frame(f).cmd == 18)
        self.assertEqual(data, self.image[2000:])
        self.ev("fw_ota_packet_resp", packet_size=0, offset=3000)
        self.assertEqual(self.mgr.state, "WAITING_REBOOT")

    def test_resume_offset_beyond_reported_progress_is_refused(self) -> None:
        self.interrupt()
        self.retry()
        self.ev("fw_ota_start_resp", packet_size=500, offset=2500)
        self.assertEqual(self.mgr.last_outcome, "failure")

    def test_different_image_with_same_version_restarts(self) -> None:
        self.interrupt()
        self.fw.write_bytes(make_image(seed=5))
        self.retry()
        self.assert_restarts_from_zero()

    def test_other_reasons_to_restart(self) -> None:
        for label, kwargs in (
            ("autre version sur la platine", {"version": "00.00.55"}),
            ("version illisible", {"version": ""}),
            ("autre platine", {"device": "BB"}),
            ("progression impossible", {"rbv": 9999}),
        ):
            with self.subTest(label):
                self.setUp()
                self.interrupt()
                self.retry(**kwargs)
                self.assert_restarts_from_zero()

    def test_missing_or_corrupted_record_restarts(self) -> None:
        for content in (None, "{pas du json", "[]"):
            with self.subTest(content=content):
                self.setUp()
                self.interrupt()
                self.resume_path.unlink()
                if content is not None:
                    self.resume_path.write_text(content, encoding="utf-8")
                self.retry()
                self.assert_restarts_from_zero()

    def test_record_is_replaced_before_first_byte_and_forgotten_at_the_end(self) -> None:
        self.interrupt()
        self.fw.write_bytes(make_image(seed=5))
        new_md5 = hashlib.md5(self.fw.read_bytes()).hexdigest()
        self.advance_to("START", device_id="AA")
        self.assertIn(new_md5, self.resume_path.read_text(encoding="utf-8"))
        self.assertEqual(self.last_cmd(), (2, 17))
        self.mgr.cancel()
        self.advance_to("VERIFYING", device_id="AA")
        self.assertEqual(list(self.resume_path.parent.iterdir()), [])

    def test_failed_save_removes_stale_record_and_stops(self) -> None:
        self.interrupt()
        self.completed.clear()
        with mock.patch.object(fota.os, "replace", side_effect=OSError("disque plein")):
            self.advance_to("START", device_id="AA")
        self.assertEqual((self.mgr.state, self.mgr.last_outcome), ("IDLE", "failure"))
        self.assertEqual(len(self.completed), 1)
        self.assertIn("disque plein", self.completed[0][1])
        self.assertNotIn((2, 17), [(p.sub, p.cmd) for p in map(parse_frame, self.sent)])  # jamais démarré
        self.assertEqual(list(self.resume_path.parent.iterdir()), [])

    def test_save_reports_the_original_error_even_if_cleanup_fails(self) -> None:
        store = fota.ResumeStore(self.resume_path)
        store.save({"md5": "1"})
        with mock.patch.object(fota.os, "replace", side_effect=OSError("disque plein")), \
                mock.patch.object(Path, "unlink", side_effect=OSError("verrouillé")), \
                self.assertRaisesRegex(OSError, "disque plein"):
            store.save({"md5": "2"})


class OtaChunkTest(OtaTestCase):
    """Découpage de l'image selon le MTU et la taille annoncée par la platine."""

    def transfer(self, mtu: int | None, dev_size: int) -> list[bytes]:
        self.setUp()
        self.mgr = self.make_manager(get_mtu_fn=lambda: mtu)
        self.mgr.start(self.fw, current_version="0.0.55")
        self.ev("fw_update_size", packet_size=dev_size)
        self.ev("fw_rbv", rbv=0)
        self.ev("fw_cur_ver_ack")
        self.ev("fw_ota_start_resp", packet_size=2000, offset=0)
        self.ev("fw_ota_packet_resp", packet_size=1000, offset=2000)
        return [f for f in self.sent if (parse_frame(f).sub, parse_frame(f).cmd) == (2, 18)]

    def test_size_for_every_mtu(self) -> None:
        for mtu, at_489, at_600 in (
            (None, 489, 492), (0, 489, 492), (-5, 20, 20), (23, 20, 20), (43, 20, 20),
            (185, 162, 162), (517, 489, 492), (1000, 489, 492),
        ):
            for dev_size, expected in ((489, at_489), (600, at_600)):
                with self.subTest(mtu=mtu, dev_size=dev_size):
                    frames = self.transfer(mtu, dev_size)
                    chunks = [parse_frame(f).ext[7:] for f in frames]
                    self.assertEqual(b"".join(chunks), self.image)
                    sizes = [
                        min(expected, end - pos)
                        for start, end in ((0, 2000), (2000, 3000))
                        for pos in range(start, end, expected)
                    ]
                    self.assertEqual([len(c) for c in chunks], sizes)
                    self.assertLessEqual(max(map(len, frames)), 512)
                    if mtu and mtu >= 43:
                        self.assertLessEqual(max(map(len, frames)), mtu - 3)
                    self.ev("fw_ota_packet_resp", packet_size=0, offset=3000)
                    self.assertEqual(self.mgr.state, "WAITING_REBOOT")

    def test_zero_announced_size_is_refused_for_every_mtu(self) -> None:
        for mtu in (None, 0, -5, 23, 43, 185, 517, 1000):
            with self.subTest(mtu=mtu):
                self.assertEqual(self.transfer(mtu, 0), [])
                self.assertEqual((self.mgr.state, self.mgr.last_outcome), ("IDLE", "failure"))

    def test_refused_first_packet_stops_cleanly(self) -> None:
        attempts: list[bytes] = []

        def write(frame: bytes) -> None:
            if parse_frame(frame).cmd == 18:
                attempts.append(frame)
                raise RuntimeError("trame trop grande")
            self.sent.append(frame)

        self.mgr = self.make_manager(write_fn=write)
        self.advance_to("TRANSFERRING")
        self.assertEqual(len(attempts), 5)  # cinq essais du même paquet, jamais le suivant
        self.assertEqual(len(set(attempts)), 1)
        self.assertEqual((self.mgr.state, self.mgr.last_outcome), ("IDLE", "failure"))
        self.assertEqual(len(self.completed), 1)
        self.assertIn("trame trop grande", self.completed[0][1])
        self.clock.advance(1000)
        self.assertEqual((len(attempts), self.clock.timers), (5, []))
        self.mgr.start(self.fw)  # rien n'est resté bloqué
        self.assertEqual(self.mgr.state, "GET_SIZE")


class OtaConcurrencyTest(OtaTestCase):
    def call_elsewhere(self, fn) -> None:
        """Appelle fn depuis un autre thread et l'attend, comme une interface qui se synchronise."""
        thread = threading.Thread(target=fn, daemon=True)
        thread.start()
        thread.join(2)
        self.blocked.append(thread.is_alive())

    def setUp(self) -> None:
        super().setUp()
        self.blocked: list[bool] = []

    def test_progress_callback_may_wait_for_another_thread(self) -> None:
        self.mgr = self.make_manager(on_progress=lambda *_a: self.call_elsewhere(self.mgr.cancel))
        self.mgr.start(self.fw)
        self.assertEqual(self.blocked, [False])
        self.assertEqual(self.completed, [(False, "Mise à jour annulée.")])
        self.assertEqual(self.mgr.state, "IDLE")

    def test_completion_from_watchdog_may_wait_for_another_thread(self) -> None:
        for state in ("GET_SIZE", "WAITING_REBOOT", "VERIFYING"):
            with self.subTest(state):
                self.setUp()
                done = []

                def on_complete(ok, msg, done=done):
                    self.call_elsewhere(self.mgr.handle_disconnect)
                    done.append((ok, msg))

                self.mgr = self.make_manager(on_complete=on_complete)
                self.advance_to(state)
                self.clock.advance(1000)
                self.assertEqual((self.blocked, len(done)), ([False], 1))

    def test_no_callback_runs_under_the_lock(self) -> None:
        free: list[bool] = []

        def probe(*_a) -> None:
            def try_lock() -> None:
                if self.mgr._lock.acquire(blocking=False):
                    self.mgr._lock.release()
                    free.append(True)
                else:
                    free.append(False)

            thread = threading.Thread(target=try_lock)
            thread.start()
            thread.join(5)

        self.mgr = self.make_manager(
            on_progress=probe, on_complete=probe, write_fn=probe, get_mtu_fn=lambda: probe() or 517
        )
        self.mgr.set_verify_handler(probe, lambda: probe() or "AA")
        self.advance_to("VERIFYING", device_id="AA")
        self.ev("fw_short_version", version="00.00.56")
        self.assertEqual(self.mgr.last_outcome, "success")
        self.assertGreater(len(free), 10)
        self.assertNotIn(False, free)

    def test_progress_never_follows_the_end(self) -> None:
        order: list[str] = []

        def on_progress(*_a) -> None:
            self.mgr.cancel()
            order.append("progression")  # l'annulation attend la fin de ce rappel pour s'annoncer

        self.mgr = self.make_manager(on_progress=on_progress, on_complete=lambda *_a: order.append("fin"))
        self.mgr.start(self.fw)
        self.assertEqual(order, ["progression", "fin"])
        self.assertEqual(self.sent, [])

    def test_failing_callback_does_not_lose_the_end(self) -> None:
        def on_progress(*_a) -> None:
            self.mgr.cancel()
            raise ValueError("interface")

        self.mgr = self.make_manager(on_progress=on_progress)
        with self.assertRaisesRegex(ValueError, "interface"):
            self.mgr.start(self.fw)
        self.assertEqual(len(self.completed), 1)
        self.mgr._on_progress = lambda *_a: None
        self.mgr.start(self.fw)  # la distribution des rappels n'est pas restée bloquée
        self.assertEqual(self.last_cmd(), (1, 4))

    def test_replaced_session_does_not_ask_for_verification(self) -> None:
        def on_progress(_done, _total, _pct, _text) -> None:
            if self.mgr.is_verifying:
                self.mgr.verification_unavailable("remplacée")
                self.mgr.start(self.fw)

        self.mgr = self.make_manager(on_progress=on_progress)
        self.advance_to("VERIFYING")
        self.assertEqual(self.mgr.state, "GET_SIZE")
        self.assertEqual(self.verify_calls, [])
        self.assertEqual(len(self.completed), 1)

    def test_replaced_session_does_not_forget_the_new_image(self) -> None:
        self.advance_to("TRANSFERRING")
        replaced = threading.Event()

        def replace() -> None:
            self.mgr.cancel()
            self.advance_to("START")
            replaced.set()

        other = threading.Thread(target=replace, daemon=True)

        class SlowEvent(dict):
            """Événement d'échec pendant la lecture duquel un autre thread remplace la session."""

            def get(self, key, default=None):
                if key == "success" and not other.ident:
                    other.start()
                    replaced.wait(0.3)
                return super().get(key, default)

        self.mgr.handle_event(SlowEvent(type="fw_ota_complete_notify", success=False, code=2))
        other.join(5)
        self.assertFalse(other.is_alive())
        self.assertEqual((self.mgr.state, len(self.completed)), ("START", 1))
        self.assertTrue(self.resume_path.exists())

    def test_packet_that_was_not_written_does_not_count(self) -> None:
        """Fin annoncée pendant les nouveaux essais du dernier paquet : l'image n'est pas complète."""
        for etype, fields in (
            ("fw_ota_packet_resp", {"packet_size": 0, "offset": 3000}),
            ("fw_ota_complete_notify", {"success": True, "code": 1}),
        ):
            with self.subTest(etype):
                self.setUp()
                state = {"fail": False}

                def write(frame: bytes, state=state) -> None:
                    if state["fail"] and parse_frame(frame).ext[7:] == self.image[2978:]:
                        raise RuntimeError("bus")
                    self.sent.append(frame)

                self.mgr = self.make_manager(write_fn=write)
                self.advance_to("TRANSFERRING")
                state["fail"] = True
                session = self.mgr._session

                def announce_end(_delay, etype=etype, fields=fields) -> bool:
                    self.ev(etype, **fields)
                    return True

                with mock.patch.object(session.closed, "wait", side_effect=announce_end):
                    self.ev("fw_ota_packet_resp", packet_size=1000, offset=2000)
                self.assertEqual((self.mgr.last_outcome, self.verify_calls), ("failure", []))
                self.assertEqual(len(self.completed), 1)

    def test_end_announced_before_the_last_write_returns(self) -> None:
        def write(frame: bytes) -> None:
            self.sent.append(frame)
            if parse_frame(frame).ext[7:] == self.image[2978:]:
                self.ev("fw_ota_complete_notify", success=True, code=1)

        self.mgr = self.make_manager(write_fn=write)
        self.advance_to("TRANSFERRING")
        self.ev("fw_ota_packet_resp", packet_size=1000, offset=2000)
        self.assertEqual((self.mgr.state, self.completed), ("VERIFYING", []))


class OtaCallbackTest(unittest.TestCase):
    def test_an_unexpected_error_does_not_block_later_callbacks(self) -> None:
        seen: list[str] = []
        mgr = BleOtaManager(mock.Mock(), lambda: 517, mock.Mock(), mock.Mock(), use_threads=False)
        with self.assertRaises(KeyError), mgr._transaction():
            mgr._outbox.append((None, lambda: seen.append("avant l'erreur")))
            raise KeyError("erreur imprévue")
        with mgr._transaction():
            mgr._outbox.append((None, lambda: seen.append("ensuite")))
        self.assertEqual(seen, ["avant l'erreur", "ensuite"])


class OtaVerificationTest(OtaTestCase):
    def report(self, version: str) -> bool:
        return self.ev("fw_short_version", version=version)

    def test_right_version_is_a_success(self) -> None:
        self.advance_to("VERIFYING")
        self.assertEqual((self.verify_calls, self.completed), ([True], []))
        self.assertFalse(self.report("00.00.56"))  # l'interface reçoit aussi l'événement
        self.assertTrue(self.completed[0][0])
        self.assertEqual(self.mgr.last_outcome, "success")

    def test_wrong_version_is_a_failure(self) -> None:
        self.advance_to("VERIFYING")
        self.report("")  # illisible : ignorée
        self.assertEqual(self.completed, [])
        self.report("00.00.55")
        self.assertEqual(self.mgr.last_outcome, "failure")
        self.assertIn("00.00.55", self.completed[0][1])

    def test_never_reconnected_is_unverified(self) -> None:
        self.advance_to("VERIFYING")
        self.mgr.verification_unavailable("la platine n'a pas pu être reconnectée")
        self.mgr.verification_unavailable("encore")
        self.assertEqual(len(self.completed), 1)
        self.assertFalse(self.completed[0][0])
        self.assertEqual(self.mgr.last_outcome, "unverified")

    def test_equality_proves_nothing_for_same_or_unknown_previous_version(self) -> None:
        for current, words in (("0.0.56", "déjà installée"), (None, "inconnue"), ("", "inconnue")):
            for confirmed in (False, True):
                with self.subTest(current=current, confirmed=confirmed):
                    self.setUp()
                    self.advance_to("WAITING_REBOOT", current_version=current)
                    if confirmed:
                        self.ev("fw_ota_complete_notify", success=True, code=1)
                    self.mgr.handle_disconnect()
                    self.report("00.00.56")
                    self.assertEqual(self.mgr.last_outcome, "success" if confirmed else "unverified")
                    self.assertIn(words, self.completed[0][1])

    def test_positive_notify_is_still_verified(self) -> None:
        self.advance_to("WAITING_REBOOT")
        self.ev("fw_ota_complete_notify", success=True, code=1)
        self.assertEqual((self.mgr.state, self.completed), ("VERIFYING", []))
        self.report("00.00.55")  # avant le redémarrage : ancienne version, sans valeur
        self.assertEqual(self.completed, [])
        self.assertTrue(self.mgr.handle_disconnect())
        self.assertEqual(self.verify_calls, [False, True])
        self.assertFalse(self.mgr.handle_disconnect())  # liaison reperdue : interface normale
        self.report("00.00.55")
        self.assertEqual(self.mgr.last_outcome, "failure")

    def test_negative_notify_is_a_failure(self) -> None:
        for _state in self.each_state(("WAITING_REBOOT", "VERIFYING")):
            self.ev("fw_ota_complete_notify", success=False, code=2)
            self.assertEqual(self.mgr.last_outcome, "failure")

    def test_no_reboot_and_old_version_is_unverified(self) -> None:
        self.advance_to("WAITING_REBOOT")
        self.ev("fw_ota_complete_notify", success=True, code=1)
        self.mgr.allow_version_check()
        self.report("00.00.55")
        self.assertEqual(self.mgr.last_outcome, "unverified")

    def test_another_turntable_does_not_count(self) -> None:
        self.mgr.set_verify_handler(self.verify_calls.append, lambda: "BB")
        self.advance_to("VERIFYING", device_id="AA")
        self.report("00.00.56")
        self.assertEqual(self.mgr.last_outcome, "unverified")

    def test_without_reconnection_handler_result_is_unverified(self) -> None:
        self.mgr.set_verify_handler(None)
        self.advance_to("WAITING_REBOOT")
        self.mgr.handle_disconnect()
        self.assertEqual(self.mgr.last_outcome, "unverified")


def _make_zklx_image(
    *,
    fot_chipid: bytes = b"QUEN\x01\x00\x00\x00",
    boot_chipid: bytes = b"QUEN\x01\x00\x00\x00",
    corrupt_fot2: bool = False,
    corrupt_bh_crc: bool = False,
    corrupt_bh_magic: bool = False,
    corrupt_rt_crc: bool = False,
    corrupt_down_sum: bool = False,
    corrupt_down_magic: bool = False,
    corrupt_info_sum: bool = False,
    corrupt_info_magic: bool = False,
    corrupt_bc_crc: bool = False,
    bad_bootsz: bool = False,
    corrupt_xcod_crc: bool = False,
    corrupt_xcod_magic: bool = False,
    corrupt_xres_crc: bool = False,
    corrupt_xres_magic: bool = False,
    model: bytes = b"The Stevie-LE",
) -> bytes:
    """Construit un conteneur zklx minimal valide (ou altéré sur un seul champ)."""
    base = 0x16
    xcod_rel = 0x200
    xcod_hsize, xcod_dsize = 16, 16
    xres_rel = xcod_rel + xcod_hsize + xcod_dsize
    xres_hsize, xres_dsize = 16, 16
    fot2_rel = xres_rel + xres_hsize + xres_dsize
    boot_rel = fot2_rel + 0x200
    bootoff = 0x400
    bootsz = 512

    fot = bytearray(0x200)
    fot[:4] = b"FOT\x00"
    fot[0x10:0x18] = fot_chipid
    struct.pack_into("<IIII", fot, 0x60, xcod_rel, 0, fot2_rel, boot_rel)

    fot2 = bytearray(fot)
    if corrupt_fot2:
        fot2[0x20] ^= 0xFF

    xcod_hdr = bytearray(xcod_hsize)
    xcod_hdr[:4] = b"\x00\x00\x00\x00" if corrupt_xcod_magic else b"\xd8\xc3\xcf\xc4"
    struct.pack_into("<IIH", xcod_hdr, 4, xcod_hsize, xcod_dsize, 0x10)
    xcod_crc = fota._bluetrum_crc16(xcod_hdr[:14]) ^ (1 if corrupt_xcod_crc else 0)
    struct.pack_into("<H", xcod_hdr, 14, xcod_crc)

    xres_hdr = bytearray(xres_hsize)
    xres_hdr[:4] = b"\x00\x00\x00\x00" if corrupt_xres_magic else b"\xd8\xd2\xc5\xd3"
    struct.pack_into("<IIH", xres_hdr, 4, xres_hsize, xres_dsize, 0x10)
    xres_crc = fota._bluetrum_crc16(xres_hdr[:14]) ^ (1 if corrupt_xres_crc else 0)
    struct.pack_into("<H", xres_hdr, 14, xres_crc)

    boot_code_plain = bytearray(bootsz)
    boot_code_plain[:4] = b"\x13\x00\x00\x00"
    bc_crc = fota._bluetrum_crc16(boot_code_plain)
    stored_bc_crc = bc_crc ^ (1 if corrupt_bc_crc else 0)
    bc_seed = 0x474D564C ^ (stored_bc_crc * 0x00010001)
    boot_code_enc = fota._bluetrum_lfsr(bytes(boot_code_plain), bc_seed ^ 1)

    boot_hdr = bytearray(0x40)
    boot_hdr[:4] = b"\x5a\x01\x00\xa4" if corrupt_bh_magic else b"\x5a\x01\x00\xa5"
    boot_hdr[0x04:0x0C] = boot_chipid
    struct.pack_into("<IIH", boot_hdr, 0x14, bootoff, 500 if bad_bootsz else bootsz, stored_bc_crc)
    bh_crc = fota._bluetrum_crc16(boot_hdr[:62]) ^ (1 if corrupt_bh_crc else 0)
    struct.pack_into("<H", boot_hdr, 62, bh_crc)
    boot_hdr_enc = fota._bluetrum_lfsr(bytes(boot_hdr), 0x474D564C)

    region_table = bytearray(0x40)
    struct.pack_into("<II", region_table, 0, 0x2000, xcod_dsize)
    rt_crc = fota._bluetrum_crc16(region_table)
    rt_enc = fota._bluetrum_lfsr(bytes(region_table), 0x50504158 ^ (rt_crc * 0x00010001))
    meta = bytearray(0x40)
    struct.pack_into("<H", meta, 0, rt_crc ^ (1 if corrupt_rt_crc else 0))

    down = bytearray(0x40)
    down[:4] = b"\x00\x00\x00\x00" if corrupt_down_magic else b"\xc4\xcf\xd7\xce"
    down[0x3F] = (-sum(down[:0x3F]) + (1 if corrupt_down_sum else 0)) & 0xFF

    info = bytearray(0x300)
    info[:4] = b"BAD!" if corrupt_info_magic else b"INFO"
    info[0x10 : 0x12 + len(model)] = b"\x00" + model + b"\x00"
    info[0x2FF] = (-sum(info[:0x2FF]) + (1 if corrupt_info_sum else 0)) & 0xFF

    payload = bytearray(b"zklx" + b"\x00" * (base - 4))
    payload += fot
    payload += xcod_hdr + bytes(xcod_dsize)
    payload += xres_hdr + bytes(xres_dsize)
    payload += fot2
    payload += boot_hdr_enc + rt_enc + meta + down + info + boot_code_enc

    total_size = len(payload)
    struct.pack_into("<I", payload, 8, total_size)
    struct.pack_into("<I", payload, 4, zlib.crc32(payload[8:]))
    return bytes(payload)


class BluetrumContainerTest(unittest.TestCase):
    def test_accepts_valid_zklx_container(self) -> None:
        data = _make_zklx_image()
        check = validate_firmware_image(data)
        self.assertEqual(check.warnings, ())
        self.assertFalse(check.md5_verified)
        self.assertEqual(check.size, len(data))

    def test_rejects_corrupted_zklx_sections(self) -> None:
        cases = (
            ("fot2", {"corrupt_fot2": True}),
            ("fot_chipid", {"fot_chipid": b"JLX\x00\x01\x00\x00\x00"}),
            ("boot_chipid", {"boot_chipid": b"JLX\x00\x01\x00\x00\x00"}),
            ("bh_crc", {"corrupt_bh_crc": True}),
            ("bh_magic", {"corrupt_bh_magic": True}),
            ("rt_crc", {"corrupt_rt_crc": True}),
            ("down_sum", {"corrupt_down_sum": True}),
            ("down_magic", {"corrupt_down_magic": True}),
            ("info_sum", {"corrupt_info_sum": True}),
            ("info_magic", {"corrupt_info_magic": True}),
            ("bc_crc", {"corrupt_bc_crc": True}),
            ("bad_bootsz", {"bad_bootsz": True}),
            ("xcod_crc", {"corrupt_xcod_crc": True}),
            ("xcod_magic", {"corrupt_xcod_magic": True}),
            ("xres_crc", {"corrupt_xres_crc": True}),
            ("xres_magic", {"corrupt_xres_magic": True}),
        )
        for label, kwargs in cases:
            with self.subTest(label), self.assertRaises(ValueError):
                validate_firmware_image(_make_zklx_image(**kwargs))

    def test_rejects_truncated_zklx_container_cleanly(self) -> None:
        # En-tête externe cohérent mais contenu interne tronqué.
        body = bytearray(_make_zklx_image()[:1200])
        struct.pack_into("<I", body, 8, len(body))
        struct.pack_into("<I", body, 4, zlib.crc32(body[8:]))
        with self.assertRaises(ValueError):
            validate_firmware_image(bytes(body))

    def test_official_md5_downgrades_zklx_fault_to_warning(self) -> None:
        data = _make_zklx_image(corrupt_xcod_crc=True)
        with self.assertLogs("philips_stevie", level="WARNING") as logs, self.assertRaises(ValueError):
            validate_firmware_image(data)
        self.assertTrue(any("XCOD" in line for line in logs.output))
        md5 = hashlib.md5(data).hexdigest()
        with self.assertLogs("philips_stevie", level="WARNING") as logs:
            check = validate_firmware_image(data, md5)
        self.assertTrue(check.md5_verified)
        self.assertEqual(len(check.warnings), 1)
        self.assertTrue(any("XCOD" in line for line in logs.output))

    def test_corrupted_zklx_magic_cannot_bypass_validation(self) -> None:
        raw = bytearray(_make_zklx_image())
        raw[0] = ord("X")
        tampered = bytes(raw)
        with self.assertLogs("philips_stevie", level="WARNING") as logs, self.assertRaises(ValueError):
            validate_firmware_image(tampered)
        self.assertTrue(any("magic" in line for line in logs.output))
        md5 = hashlib.md5(tampered).hexdigest()
        with self.assertLogs("philips_stevie", level="WARNING") as logs:
            check = validate_firmware_image(tampered, md5)
        self.assertTrue(check.md5_verified)
        self.assertEqual(len(check.warnings), 1)
        self.assertTrue(any("magic" in line for line in logs.output))

    def test_wrong_fot_chip_prefix_rejected_even_when_official(self) -> None:
        data = _make_zklx_image(fot_chipid=b"JLX\x00\x01\x00\x00\x00")
        md5 = hashlib.md5(data).hexdigest()
        with self.assertRaises(ValueError):
            validate_firmware_image(data, md5)

    def test_fot_chip_revision_change_is_ordinary_fault(self) -> None:
        data = _make_zklx_image(fot_chipid=b"QUEN\x02\x00\x00\x00")
        with self.assertRaises(ValueError):
            validate_firmware_image(data)
        md5 = hashlib.md5(data).hexdigest()
        with self.assertLogs("philips_stevie", level="WARNING") as logs:
            check = validate_firmware_image(data, md5)
        self.assertTrue(check.md5_verified)
        self.assertEqual(len(check.warnings), 1)
        self.assertTrue(any("chip ID" in line for line in logs.output))

    def test_open_https_uses_truststore_on_windows_only(self) -> None:
        import types

        created: list[int] = []
        sentinel_ctx = object()

        fake_truststore = types.SimpleNamespace(
            SSLContext=lambda proto: (created.append(proto), sentinel_ctx)[1]
        )
        fake_opener = mock.MagicMock()
        fake_opener.open.return_value = "ok"
        req = urllib.request.Request("https://example.com/test")

        with mock.patch.object(sys, "platform", "win32"), \
                mock.patch.dict(sys.modules, {"truststore": fake_truststore}), \
                mock.patch.object(urllib.request, "build_opener", return_value=fake_opener) as build:
            res = fota._open_https(req, timeout=5.0)
        self.assertEqual(res, "ok")
        self.assertEqual(len(created), 1)
        handlers = build.call_args.args
        self.assertTrue(any(isinstance(h, fota._HttpsOnlyRedirectHandler) for h in handlers))
        https_handlers = [h for h in handlers if isinstance(h, urllib.request.HTTPSHandler)]
        self.assertEqual(len(https_handlers), 1)
        self.assertIs(https_handlers[0]._context, sentinel_ctx)


if __name__ == "__main__":
    unittest.main()
