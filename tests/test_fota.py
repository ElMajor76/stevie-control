"""Tests des mises à jour firmware : contrôle d'image, sécurité du transfert et vérification."""

from __future__ import annotations

import hashlib
import io
import os
from pathlib import Path
import struct
import subprocess
import sys
import tempfile
import threading
import unittest
from unittest import mock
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
    validate_firmware_image,
)
from philips_stevie.protocol import parse_frame  # noqa: E402


def make_image(size: int = 3000, model: bytes = b"The Stevie-LE", seed: int = 0) -> bytes:
    """Image factice au format de l'officielle : CRC32 à l'offset 4, taille à l'offset 8, nom BLE."""
    body = bytearray((i * 7 + seed) % 31 for i in range(size))  # aucun octet imprimable
    struct.pack_into("<I", body, 8, size)
    body[200 : 202 + len(model)] = b"\x01" + model + b"\x00"
    struct.pack_into("<I", body, 4, zlib.crc32(body[8:]))
    return bytes(body)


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
                mock.patch.object(fota.urllib.request, "urlopen") as urlopen, \
                mock.patch.object(fota, "_open_https") as open_https:
            for action in (
                lambda: self.mgr.start(self.fw, current_version="0.0.55"),
                lambda: fota.check_latest_firmware("02:00:00:00:00:01", "0.0.55"),
                lambda: download_firmware("https://example.com/fw.bin", self.fw.parent),
            ):
                with self.assertRaisesRegex(RuntimeError, "désactivées"):
                    action()
        self.assertEqual((self.sent, self.mgr.state, self.completed), ([], "IDLE", []))
        urlopen.assert_not_called()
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

    def test_failed_save_removes_stale_record(self) -> None:
        self.interrupt()
        with mock.patch.object(fota.os, "replace", side_effect=OSError("disque plein")):
            self.advance_to("START", device_id="AA")
        self.assertEqual(self.mgr.state, "START")
        self.assertEqual(list(self.resume_path.parent.iterdir()), [])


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


if __name__ == "__main__":
    unittest.main()
