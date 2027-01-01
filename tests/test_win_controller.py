"""Tests du contrôleur Windows avec un client factice (ignorés sans PySide6)."""

from __future__ import annotations

import logging
import os
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["STEVIE_LANG"] = "fr"
os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
if sys.platform == "win32" and os.environ["QT_QPA_PLATFORM"] == "offscreen":
    # Sans polices, Qt offscreen dessine des rectangles bien plus larges que les vrais textes.
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(os.environ["SystemRoot"], "Fonts"))
sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))
sys.path.insert(0, str(Path(__file__).resolve().parent))

try:
    from PySide6.QtCore import QCoreApplication, QEvent
    from PySide6.QtWidgets import QApplication
except ImportError:
    raise unittest.SkipTest("PySide6 n'est pas installé") from None

from philips_stevie import fota, protocol as p  # noqa: E402
from philips_stevie.ble_errors import format_ble_error  # noqa: E402
from philips_stevie.config import ConfigStore  # noqa: E402
from philips_stevie.win import controller as ctl_mod  # noqa: E402
from philips_stevie.win.ble import ConnectFailedError, DeviceNotFoundError  # noqa: E402
from test_fota import make_image  # noqa: E402
from test_win_reseau import setUpModule, tearDownModule  # noqa: E402, F401

REAL_KEEP_AWAKE = ctl_mod.set_keep_awake
MAC = "02:00:00:00:00:01"


def pump(seconds: float = 0.02) -> None:
    """Traite les événements Qt pendant la durée donnée (un signal en file peut en émettre un autre)."""
    end = time.monotonic() + seconds
    passes = 0
    while True:
        passes += 1
        QCoreApplication.processEvents()
        QCoreApplication.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        if passes >= 5 and time.monotonic() >= end:
            return
        time.sleep(0.005)


def in_thread(func, *args) -> None:
    """Appelle func depuis un autre thread, comme le fait le transport."""
    thread = threading.Thread(target=func, args=args)
    thread.start()
    thread.join(5)


def packet(main: int, sub: int, cmd: int, *fields: int, ext: bytes = b"") -> p.Packet:
    return p.parse_frame(p.build_frame(main, sub, cmd, *fields, ext=ext))


class FakeClient:
    """Même interface que StevieBleakClient, sans Bluetooth."""

    def __init__(self) -> None:
        self.on_packet = self.on_disconnect = self.on_write_error = None
        self.is_connected = False
        self.mtu = 517
        self.frames: list[bytes] = []
        self.ota_frames: list[bytes] = []
        self.connects: list[dict] = []
        self.disconnects: list = []
        self.pauses: list[bool] = []
        self.closed = 0

    def connect(self, **kwargs) -> None:
        self.connects.append(kwargs)

    def disconnect(self, on_done=None) -> None:
        self.is_connected = False
        self.disconnects.append(on_done)

    def close(self) -> None:
        self.is_connected = False
        self.closed += 1

    def enqueue_write(self, frame: bytes) -> None:
        self.frames.append(frame)

    def write(self, frame: bytes) -> None:
        self.ota_frames.append(frame)

    def set_queue_paused(self, paused: bool) -> None:
        self.pauses.append(paused)

    # Actions du transport, depuis un autre thread.

    def accept(self, name: str = "The Stevie-LE", mac: str = MAC) -> None:
        self.is_connected = True
        in_thread(self.connects[-1]["on_connected"], name, mac)
        pump()

    def refuse(self, exc: Exception) -> None:
        in_thread(self.connects[-1]["on_error"], exc)
        pump()

    def lose_link(self) -> None:
        self.is_connected = False
        in_thread(self.on_disconnect)
        pump()

    def receive(self, pkt: p.Packet) -> None:
        in_thread(self.on_packet, pkt)
        pump()


class ControllerCase(unittest.TestCase):
    """Contrôleur connecté à un client factice, configuration et reprise OTA dans un dossier temporaire."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.awake: list[tuple[bool, int]] = []
        for patcher in (
            mock.patch.object(fota, "RESUME_STATE_PATH", self.tmp / "ota_resume.json"),
            mock.patch.object(
                ctl_mod, "set_keep_awake", lambda on: self.awake.append((on, threading.get_ident()))
            ),
        ):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.config = ConfigStore(self.tmp / "config.json")
        self.client = FakeClient()
        self.ctl = ctl_mod.Controller(self.config, self.client)
        self.addCleanup(self.ctl.shutdown)
        self.toasts: list[tuple[str, str]] = []
        self.links: list[str] = []
        self.enabled: list[bool] = []
        self.events: list[dict] = []
        self.finished: list[tuple[str, str]] = []
        self.progress: list[tuple[int, str]] = []
        self.ctl.toast.connect(lambda m, lvl: self.toasts.append((m, lvl)))
        self.ctl.connection_changed.connect(self.links.append)
        self.ctl.controls_enabled.connect(self.enabled.append)
        self.ctl.event.connect(self.events.append)
        self.ctl.ota_finished.connect(lambda o, m: self.finished.append((o, m)))
        self.ctl.ota_progress.connect(lambda n, t: self.progress.append((n, t)))

    def connect(self) -> None:
        self.ctl.start_connection()
        self.client.accept()
        self.client.frames.clear()

    # ---- OTA simulée : sans threads ni délais ----

    def start_ota(self, installed: str = "0.0.55") -> Path:
        self.ctl.ota._use_threads = False
        self.ctl.ota._schedule = lambda _delay, _cb: lambda: None
        self.ctl.handle_event({"type": "fw_short_version", "version": installed})
        path = self.tmp / "TAV3000_V56_.bin"
        path.write_bytes(make_image())
        self.assertTrue(self.ctl.start_ota(path, "0.0.56"))
        return path

    def send_whole_image(self) -> None:
        size = len(make_image())
        for ev in (
            {"type": "fw_update_size", "packet_size": 489},
            {"type": "fw_rbv", "rbv": 0},
            {"type": "fw_cur_ver_ack"},
            {"type": "fw_ota_start_resp", "packet_size": size, "offset": 0},
            {"type": "fw_ota_packet_resp", "packet_size": 0, "offset": size},
        ):
            self.ctl.handle_event(ev)
        pump()
        self.assertEqual(self.ctl.ota.state, "WAITING_REBOOT")

    def reconnect_after_reboot(self, version: str) -> None:
        self.ctl._on_ota_verify_tick()
        self.assertEqual(self.ctl.connection, "connecting")
        self.client.accept()
        self.ctl.handle_event({"type": "fw_short_version", "version": version})
        pump()


class ConnectionTest(ControllerCase):
    def test_connect_reads_full_state_and_remembers_device(self) -> None:
        self.ctl.start_connection()
        self.ctl.start_connection()  # sans effet pendant une connexion
        self.assertEqual(len(self.client.connects), 1)
        self.client.accept()
        self.assertEqual(self.links, ["connecting", "connected"])
        self.assertEqual(self.enabled, [True])
        self.assertEqual((self.config.last_mac, self.config.last_name), (MAC, "The Stevie-LE"))
        self.assertEqual(self.client.frames[0], p.cmd_connect_access(self.config.device_id))
        self.assertEqual(len(self.client.frames), 26)
        self.assertEqual(len(set(self.client.frames)), 26)

    def test_link_loss_then_reconnection(self) -> None:
        self.connect()
        self.client.lose_link()
        self.assertEqual(self.ctl.connection, "disconnected")
        self.assertEqual(self.enabled, [True, False])
        self.assertIn(("Connexion Bluetooth perdue.", "warning"), self.toasts)
        self.ctl.set_volume(5)
        self.ctl.send(b"x")
        self.assertEqual(self.client.frames, [])
        self.connect()
        self.assertTrue(self.ctl.connected)
        self.assertEqual(self.client.connects[-1]["last_mac"], MAC)

    def test_link_already_lost_when_connected_is_handled(self) -> None:
        self.ctl.start_connection()
        report = self.client.connects[-1]["on_connected"]
        in_thread(report, "The Stevie-LE", MAC)  # is_connected est déjà retombé
        in_thread(self.client.on_disconnect)
        pump()
        self.assertEqual(self.links, ["connecting", "disconnected"])
        self.assertEqual(self.toasts, [("Connexion Bluetooth perdue.", "warning")])
        self.assertEqual(self.client.frames, [])
        self.connect()
        self.assertTrue(self.ctl.connected)

    def test_disconnect_waits_for_transport(self) -> None:
        self.connect()
        self.ctl.disconnect_device()
        self.assertEqual(self.ctl.connection, "disconnecting")
        in_thread(self.client.disconnects[0])
        pump()
        self.assertEqual(self.ctl.connection, "disconnected")
        self.assertIn(("Déconnecté de la platine.", "info"), self.toasts)

    def test_disconnect_never_confirmed_does_not_stay_busy(self) -> None:
        self.connect()
        self.ctl._disconnect_guard.setInterval(20)
        self.ctl.disconnect_device()
        pump(0.1)
        self.assertEqual(self.ctl.connection, "disconnected")

    def test_cancelled_connection_ignores_late_answers(self) -> None:
        self.ctl.start_connection()
        self.ctl.disconnect_device()
        in_thread(self.client.disconnects[0])
        self.client.refuse(ConnectFailedError("tard"))
        in_thread(self.client.connects[0]["on_connected"], "The Stevie-LE", MAC)
        pump()
        self.assertEqual(self.ctl.connection, "disconnected")
        self.assertEqual([m for m, _ in self.toasts], ["Déconnecté de la platine."])

    def test_connection_errors(self) -> None:
        missing: list[str] = []
        self.ctl.device_not_found.connect(missing.append)
        self.ctl.start_connection()
        self.client.refuse(DeviceNotFoundError("Platine introuvable"))
        self.assertEqual(missing, ["Platine introuvable"])
        self.ctl.start_connection()
        self.client.refuse(ConnectFailedError("refus"))
        self.assertEqual(self.toasts, [(format_ble_error(ConnectFailedError("refus")), "error")])
        self.assertEqual(self.ctl.connection, "disconnected")

    def test_pairing(self) -> None:
        self.connect()
        pairing: list[bool] = []
        self.ctl.pairing_required.connect(pairing.append)
        self.client.receive(packet(3, 3, 88, 2))
        self.assertEqual(self.client.frames, [p.cmd_connect_permit()])
        self.client.frames.clear()
        self.client.receive(packet(3, 3, 37, 1))
        self.assertEqual(pairing, [True, False])
        # Rien n'avait été lu avant l'autorisation : une relecture, et une seule.
        self.assertEqual(len(self.client.frames), 26)
        self.client.receive(packet(3, 3, 37, 1))
        self.assertEqual(len(self.client.frames), 26)

    def test_shutdown_during_connection(self) -> None:
        self.ctl.start_connection()
        self.ctl.shutdown()
        self.ctl.shutdown()
        self.assertEqual(self.client.closed, 1)
        in_thread(self.client.connects[0]["on_connected"], "The Stevie-LE", MAC)
        pump()
        self.assertFalse(self.ctl.connected)
        self.assertEqual(self.client.frames, [])

    def test_write_error_burst_is_one_message(self) -> None:
        self.connect()
        self.toasts.clear()  # on ignore le toast de connexion réussie
        for _ in range(5):
            in_thread(self.client.on_write_error, OSError("coupé"))
        pump()
        self.assertEqual(self.toasts, [(format_ble_error(OSError("coupé")), "error")])


class StateTest(ControllerCase):
    def setUp(self) -> None:
        super().setUp()
        self.connect()
        self.toasts.clear()

    def test_events_update_state_without_echo(self) -> None:
        cases = [
            (packet(1, 2, 34, 0, 0, 12), "volume", 12),
            (packet(1, 2, 36, 1), "muted", True),
            (packet(7, 1, 34, 8), "source", "BLUETOOTH"),
            (packet(1, 8, 33, 1), "playing", True),
            (packet(2, 1, 33, 0, 0, 9), "bass_db", 3),
            (packet(2, 1, 34, 0, 0, 4), "treble_db", -2),
            (packet(1, 1, 35, 4, 0x10), "eq_target", 4),
            (packet(2, 1, 84, 0x1F), "grey_bass_mask", 0x1F),
            (packet(1, 12, 33, 2), "bt_out_enabled", True),
            (packet(7, 3, 33, 2), "le_audio_enabled", True),
            (packet(7, 4, 37, 2, 0, 4), "sonic_playing", 4),
        ]
        changes = []
        self.ctl.state_changed.connect(lambda: changes.append(1))
        for pkt, name, value in cases:
            with self.subTest(name):
                self.client.receive(pkt)
                self.assertEqual(getattr(self.ctl.state, name), value)
        pump(0.15)
        self.assertEqual(len(changes), len(cases))
        self.assertEqual(len(self.events), len(cases))
        self.assertEqual(self.client.frames, [])

    def test_bad_checksum_is_ignored(self) -> None:
        raw = bytearray(p.build_frame(1, 2, 34, 0, 0, 12))
        raw[-1] ^= 0xFF
        self.client.receive(p.parse_frame(bytes(raw)))
        self.assertEqual(self.ctl.state.volume, 0)

    def test_system_state(self) -> None:
        sys2 = bytearray(260)
        sys2[20:24] = bytes([0x87, 0x66, 0x66, 0x05])
        sys2[24:26] = bytes([0x80, 0x10])
        sys2[26], sys2[28], sys2[30], sys2[40], sys2[42] = 32, 7, 1, 8, 6
        sys2[100:102] = (8 | 64).to_bytes(2, "little")
        sys2[114:116] = bytes([5, 0])
        sys2[102:104] = (0x8000).to_bytes(2, "little")  # PHONO = 0x048000
        sys2[116:118] = bytes([4, 0])
        self.ctl.handle_event({"type": "sys2", "raw": bytes(sys2)})
        st = self.ctl.state
        self.assertEqual((st.volume, st.volume_max, st.muted, st.source), (7, 32, True, "PHONO"))
        self.assertEqual(st.sources, ["PHONO", "BLUETOOTH", "AUDIO_IN", "AURA"])
        self.assertEqual(st.bands, [7, 8, 6, 6, 6, 6, 5])
        self.assertEqual((st.bass_db, st.treble_db), (2, 0))
        sys2[30] = 0  # sourdine inconnue : garder le dernier état
        self.ctl.handle_event({"type": "sys2", "raw": bytes(sys2)})
        self.assertIs(st.muted, True)
        # sys3 ne doit pas ramener le volume, plus ancien, de sys2.
        self.ctl.handle_event({"type": "volume", "volume": 9})
        sys3 = bytearray(130)
        sys3[122] = 2
        self.ctl.handle_event({"type": "sys3", "raw": bytes(sys3)})
        self.assertEqual((st.volume, st.bt_out_enabled), (9, True))

    def test_standby_state(self) -> None:
        def sys2(ctrl_lo: int, ctrl_hi: int) -> bytes:
            raw = bytearray(260)
            raw[26], raw[28], raw[30] = 32, 7, 2
            raw[100:102] = (8 | 64).to_bytes(2, "little")
            raw[114:116] = bytes([5, 0])
            raw[102:104] = ctrl_lo.to_bytes(2, "little")
            raw[116:118] = bytes([ctrl_hi, 0])
            return bytes(raw)

        # Source active (PHONO = 0x048000).
        self.ctl.handle_event({"type": "sys2", "raw": sys2(0x8000, 4)})
        self.assertFalse(self.ctl.state.standby)
        self.assertEqual(self.ctl.state.source, "PHONO")

        # Veille : ctrl_32 == 0. On ne touche pas à la source active mémorisée.
        self.ctl.handle_event({"type": "sys2", "raw": sys2(0, 0)})
        self.assertTrue(self.ctl.state.standby)
        self.assertEqual(self.ctl.state.source, "PHONO")

    def test_volume_is_debounced_and_ignores_old_echo(self) -> None:
        for value in (3, 4, 5):
            self.ctl.set_volume(value)
        self.client.receive(packet(1, 2, 34, 0, 0, 3))
        self.assertEqual(self.ctl.state.volume, 5)
        self.assertEqual(self.client.frames, [])
        pump(0.15)
        self.assertEqual(self.client.frames, [p.cmd_set_volume(5)])
        self.client.receive(packet(1, 2, 34, 0, 0, 5))
        self.ctl.set_volume(5)
        self.ctl.nudge_volume(+50)
        pump(0.15)
        self.assertEqual(self.client.frames, [p.cmd_set_volume(5), p.cmd_set_volume(32)])

    def test_mute_source_playback(self) -> None:
        self.ctl.toggle_mute()
        self.ctl.set_muted(True)
        self.ctl.set_source("BLUETOOTH")
        self.ctl.playback(p.PLAYBACK_PLAY_PAUSE)
        self.assertEqual(
            self.client.frames, [p.cmd_set_mute(True), p.cmd_set_source(8), p.cmd_playback_ctrl(16)]
        )
        pump(0.35)
        self.assertEqual(self.client.frames[3:], [p.cmd_get_playback_ctrl()])

    def test_source_error_rereads_real_source(self) -> None:
        self.ctl.set_source("AURA")
        self.client.frames.clear()
        self.client.receive(packet(7, 1, 66, 1))
        self.assertEqual(self.client.frames, [p.cmd_get_system_value2()])
        self.assertFalse(self.ctl.source_switching)
        self.assertEqual(self.toasts[0][1], "warning")

    def test_source_switch_locks_until_confirmed_and_ignores_ack_and_stale_sys2(self) -> None:
        self.ctl.state.source = "PHONO"
        self.ctl._source_switch.confirmed = "PHONO"
        self.ctl.set_source("AURA")
        self.assertTrue(self.ctl.source_switching)
        self.assertEqual(self.ctl.state.source, "AURA")
        # Another source request or remote source key is blocked while pending.
        self.ctl.set_source("BLUETOOTH")
        self.ctl.remote_key("PHONO")
        # POWER stays available while switching sources.
        self.ctl.remote_key("POWER")
        self.assertEqual(
            self.client.frames,
            [p.cmd_set_source(p.SOURCE_IDS["AURA"]), p.cmd_remote_key(p.REMOTE_KEYS["POWER"])],
        )
        # ACK (7, 1, 98) does not unlock.
        self.client.receive(packet(7, 1, 98, *p.SOURCE_IDS["AURA"].to_bytes(4, "little")))
        self.assertTrue(self.ctl.source_switching)
        # Stale sys2 with PHONO does not revert UI state.
        raw = bytearray(256)
        raw[102:104] = p.SOURCE_IDS["PHONO"].to_bytes(4, "little")[:2]
        raw[116:118] = p.SOURCE_IDS["PHONO"].to_bytes(4, "little")[2:]
        self.client.receive(packet(7, 1, 82, *p.SOURCE_IDS["PHONO"].to_bytes(4, "little")))
        self.assertTrue(self.ctl.source_switching)
        self.assertEqual(self.ctl.state.source, "AURA")
        # Real confirmation unlocks.
        self.client.receive(packet(7, 1, 34, *p.SOURCE_IDS["AURA"].to_bytes(4, "little")))
        self.assertFalse(self.ctl.source_switching)
        self.assertEqual(self.ctl.state.source, "AURA")

    def test_le_audio_ignores_ack_and_rereads_without_resending(self) -> None:
        self.ctl.set_le_audio(True)
        self.assertEqual(self.client.frames, [p.cmd_set_le_audio(True)])
        # ACK (7, 3, 97) does not confirm.
        self.client.receive(packet(7, 3, 97, 2))
        self.assertTrue(self.ctl._le_audio_switch.pending)
        # Real state (7, 3, 81) confirms and stops timers.
        self.client.receive(packet(7, 3, 81, 2))
        self.assertFalse(self.ctl._le_audio_switch.pending)
        self.assertTrue(self.ctl.state.le_audio_enabled)
        self.assertTrue(all(not t.isActive() for t in self.ctl._le_audio_poll_timers))

    def test_bands_switch_to_custom_once(self) -> None:
        self.ctl.state.eq_target = 4
        self.ctl.set_band(0, 5)
        self.ctl.set_band(6, -5)
        self.assertEqual(self.ctl.state.eq_target, 0x80)
        pump(0.2)
        bands = [11, 6, 6, 6, 6, 6, 1]
        self.assertEqual(self.client.frames, [p.cmd_set_eq_simple(0x80), *p.cmd_set_eq_7band(bands)])
        self.client.frames.clear()
        self.ctl.set_bands([6] * 7)
        self.assertEqual(self.client.frames, p.cmd_set_eq_7band([6] * 7))
        pump(0.15)
        self.assertEqual(len(self.client.frames), 2)

    def test_style_after_pending_band_keeps_the_style(self) -> None:
        self.ctl.set_band(0, 5)
        self.ctl.set_eq_style(4)
        pump(0.2)
        self.assertEqual(self.client.frames[-1], p.cmd_set_eq_simple(4))
        self.assertEqual(self.ctl.state.eq_target, 4)

    def test_preset_tone_and_resets(self) -> None:
        self.ctl.set_tone(bass=5)
        self.ctl.apply_preset("Rock")
        pump(0.15)
        rock = [9, 8, 6, 5, 7, 8, 9]
        expected = [p.cmd_set_eq_simple(0x80), *p.cmd_set_eq_7band(rock), p.cmd_set_bass(8), p.cmd_set_treble(8)]
        self.assertEqual(self.client.frames, expected)
        self.client.frames.clear()
        self.ctl.set_tone(bass=-3, treble=2)
        pump(0.15)
        self.assertCountEqual(self.client.frames, [p.cmd_set_bass(3), p.cmd_set_treble(8)])
        self.client.frames.clear()
        self.ctl.reset_tone()
        self.ctl.reset_eq()
        self.assertEqual(self.client.frames, [*p.cmd_reset_bass_treble(), p.cmd_reset_eq()])
        self.assertEqual((self.ctl.state.bass_db, self.ctl.state.bands), (0, [6] * 7))
        self.assertEqual(len(self.toasts), 3)

    def test_send_later_is_dropped_after_reconnection(self) -> None:
        self.ctl.send_later(60, b"ancien")
        self.client.lose_link()
        self.connect()
        pump(0.12)
        self.assertNotIn(b"ancien", self.client.frames)


class OtaTest(ControllerCase):
    def setUp(self) -> None:
        super().setUp()
        self.connect()

    def assert_awake_released(self) -> None:
        self.assertEqual([on for on, _ in self.awake], [True, False])
        self.assertEqual({thread for _, thread in self.awake}, {threading.get_ident()})
        self.assertEqual(self.client.pauses[0], True)
        self.assertEqual(self.client.pauses[-1], False)

    def test_controls_are_locked_during_transfer(self) -> None:
        self.start_ota()
        self.assertEqual(self.enabled, [True, False])
        self.client.frames.clear()
        self.ctl.set_volume(3)
        self.ctl.refresh()
        self.ctl.remote_key("MUTE")
        self.ctl.disconnect_device()
        self.assertEqual((self.client.frames, self.client.disconnects), ([], []))
        self.assertTrue(self.client.ota_frames)
        self.assertTrue(self.ctl.cancel_ota())
        pump()
        self.assertEqual(self.finished, [("failure", "Mise à jour annulée.")])
        self.assertTrue(self.ctl.controls_allowed)
        self.assert_awake_released()

    def test_success_and_wrong_version_after_reboot(self) -> None:
        for version, outcome in (("0.0.56", "success"), ("0.0.55", "failure")):
            with self.subTest(version):
                self.awake.clear()
                self.finished.clear()
                self.client.pauses.clear()
                self.start_ota()
                self.send_whole_image()
                self.assertFalse(self.ctl.cancel_ota())
                self.client.lose_link()
                self.assertTrue(self.ctl.ota.is_verifying)
                self.assertEqual(self.finished, [])
                self.assertEqual([on for on, _ in self.awake], [True])
                self.reconnect_after_reboot(version)
                self.assertEqual([o for o, _ in self.finished], [outcome])
                self.assertFalse(self.ctl._verify_timer.isActive())
                self.assertTrue(self.ctl.controls_allowed)
                self.assert_awake_released()

    def test_never_reconnected_is_unverified_without_messages(self) -> None:
        missing: list[str] = []
        self.ctl.device_not_found.connect(missing.append)
        self.start_ota()
        self.send_whole_image()
        self.client.lose_link()
        self.toasts.clear()
        for attempt in range(1, ctl_mod.OTA_VERIFY_MAX_ATTEMPTS + 1):
            self.ctl._on_ota_verify_tick()
            self.assertIn(f"essai {attempt} sur 6", self.progress[-1][1])
            self.ctl._on_ota_verify_tick()  # connexion en cours : ne compte pas
            self.client.refuse(DeviceNotFoundError("introuvable"))
        self.assertEqual((self.toasts, missing), ([], []))
        self.ctl._on_ota_verify_tick()
        pump()
        self.assertEqual(self.finished[0][0], "unverified")
        self.assertEqual(len(self.client.connects), 1 + 6)
        self.assert_awake_released()

    def test_confirmed_without_link_loss_asks_version(self) -> None:
        self.start_ota()
        self.send_whole_image()
        self.ctl.handle_event({"type": "fw_ota_complete_notify", "success": True, "code": 1})
        pump()
        self.client.frames.clear()
        for _ in range(ctl_mod.OTA_VERIFY_STILL_LINKED_TICKS - 1):
            self.ctl._on_ota_verify_tick()
        self.assertEqual(self.client.frames, [])
        self.ctl._on_ota_verify_tick()
        self.assertEqual(self.client.frames, [p.cmd_get_fw_version()])
        self.ctl.handle_event({"type": "fw_short_version", "version": "0.0.56"})
        pump()
        self.assertEqual(self.finished[0][0], "success")

    def test_second_update_is_refused(self) -> None:
        path = self.start_ota()
        state, sent = self.ctl.ota.state, len(self.client.ota_frames)
        self.assertFalse(self.ctl.start_ota(path, "0.0.57"))
        self.assertEqual((self.ctl.ota.state, len(self.client.ota_frames)), (state, sent))
        self.assertEqual(self.client.pauses, [True])
        self.assertEqual([on for on, _ in self.awake], [True])
        self.assertEqual(self.finished, [])
        self.send_whole_image()
        self.client.lose_link()
        self.assertFalse(self.ctl.start_ota(path, "0.0.57"))  # pendant la vérification aussi
        self.assertEqual(self.client.pauses[-1], False)

    def test_link_loss_during_transfer(self) -> None:
        self.start_ota()
        self.client.lose_link()
        pump()
        self.assertEqual(self.finished[0][0], "failure")
        self.assertIn("interrompue", self.finished[0][1])
        self.assertEqual(self.ctl.connection, "disconnected")
        self.assertFalse(self.ctl.controls_allowed)
        self.assert_awake_released()

    def test_impossible_start_releases_everything(self) -> None:
        bad = self.tmp / "TAV3000_V56_.bin"
        bad.write_bytes(b"\0" * 2000)
        self.assertFalse(self.ctl.start_ota(bad, "0.0.56"))
        self.assertEqual(self.client.pauses, [True, False])
        self.assertTrue(self.ctl.controls_allowed)
        self.assert_awake_released()

    def test_start_ota_cancels_pending_switches_on_failure_and_success(self) -> None:
        # Failure path: pending source switch and LE Audio switch are cleared, confirmed state restored, sys2 reread.
        self.ctl.state.source = "PHONO"
        self.ctl._source_switch.confirmed = "PHONO"
        self.ctl.state.le_audio_enabled = False
        self.ctl._le_audio_switch.confirmed = False
        self.ctl.set_source("AURA")
        self.ctl._le_audio_switch.request(True)
        self.assertTrue(self.ctl.source_switching)
        self.client.frames.clear()
        bad = self.tmp / "TAV3000_V56_.bin"
        bad.write_bytes(b"\0" * 2000)
        self.assertFalse(self.ctl.start_ota(bad, "0.0.56"))
        self.assertFalse(self.ctl.source_switching)
        self.assertFalse(self.ctl._le_audio_switch.pending)
        self.assertEqual(self.ctl.state.source, "PHONO")
        self.assertFalse(self.ctl.state.le_audio_enabled)
        self.assertEqual(self.client.frames, [p.cmd_get_system_value2()])
        # Success path: starting OTA clears pending switch so finishing/cancelling never leaves sources locked.
        self.ctl.set_source("AURA")
        self.assertTrue(self.ctl.source_switching)
        self.start_ota()
        self.assertFalse(self.ctl.source_switching)
        self.assertFalse(self.ctl._le_audio_switch.pending)
        self.ctl.cancel_ota()
        pump()
        self.assertTrue(self.ctl.controls_allowed)
        self.assertFalse(self.ctl.source_switching)

    def test_real_worker_thread(self) -> None:
        """Avec le vrai thread d'envoi : les signaux arrivent bien dans le thread Qt."""
        path = self.tmp / "TAV3000_V56_.bin"
        path.write_bytes(make_image())
        self.client.write = mock.Mock(side_effect=OSError("coupé"))
        threads: list[int] = []
        self.ctl.ota_finished.connect(lambda *_a: threads.append(threading.get_ident()))
        self.assertTrue(self.ctl.start_ota(path, "0.0.56"))
        end = time.monotonic() + 5
        while not self.finished and time.monotonic() < end:
            pump(0.02)
        self.assertEqual(self.finished[0][0], "failure")
        self.assertEqual(threads, [threading.get_ident()])
        self.assert_awake_released()

    def test_keep_awake_flags(self) -> None:
        with mock.patch.object(ctl_mod.sys, "platform", "win32"), mock.patch.object(
            ctl_mod.ctypes, "windll", create=True
        ) as dll:
            REAL_KEEP_AWAKE(True)
            REAL_KEEP_AWAKE(False)
        calls = dll.kernel32.SetThreadExecutionState.call_args_list
        self.assertEqual([c.args[0].value for c in calls], [0x80000001, 0x80000000])


class V57AndPairingTest(ControllerCase):
    def test_speakers_default_gating_jack_and_keep_muted(self) -> None:
        self.connect()
        self.assertTrue(self.ctl.state.speakers_on)
        # Firmware < 00.00.57 does not query speakers
        self.client.frames.clear()
        self.ctl.handle_event({"type": "fw_short_version", "version": "00.00.56"})
        self.assertNotIn(p.cmd_get_speakers_status(), self.client.frames)
        # Firmware 00.00.57 queries status once
        self.ctl.handle_event({"type": "fw_short_version", "version": "00.00.57"})
        self.assertEqual(self.client.frames.count(p.cmd_get_speakers_status()), 1)
        # Headphone inserted does not clobber speakers_on
        self.ctl.handle_event({"type": "speakers_status", "action": 0, "flags": 1, "jack_inserted": True, "on_applied": False, "off_applied": False})
        self.assertTrue(self.ctl.state.speakers_jack)
        self.assertTrue(self.ctl.state.speakers_on)
        self.ctl.handle_event({"type": "speakers_status", "action": 0, "flags": 0, "jack_inserted": False, "on_applied": False, "off_applied": False})
        self.assertFalse(self.ctl.state.speakers_jack)
        self.assertTrue(self.ctl.state.speakers_on)
        # OFF + keep muted re-mutes on source change
        self.client.frames.clear()
        self.ctl.set_speakers(False)
        self.ctl.set_speakers_keep_muted(True)
        self.assertEqual(self.client.frames, [p.cmd_set_speakers(False)])
        self.client.frames.clear()
        self.ctl.state.standby = False
        self.ctl.state.source = "PHONO"
        raw = bytearray(260)
        raw[26], raw[28], raw[30] = 32, 7, 2
        raw[100:102] = (8 | 64).to_bytes(2, "little")
        raw[114:116] = bytes([5, 0])
        raw[102:104] = (p.SOURCE_IDS["BLUETOOTH"] & 0xFFFF).to_bytes(2, "little")
        raw[116:118] = ((p.SOURCE_IDS["BLUETOOTH"] >> 16) & 0xFFFF).to_bytes(2, "little")
        self.ctl.handle_event({"type": "sys2", "raw": bytes(raw)})
        pump(0.48)
        self.assertIn(p.cmd_set_speakers(False), self.client.frames)

    def test_volume_echo_stale_during_settle_window(self) -> None:
        self.connect()
        self.ctl.state.volume = 4
        self.ctl.set_volume(11)
        pump(0.15)
        self.assertIn(p.cmd_set_volume(11), self.client.frames)
        # Stale echo right after send is ignored
        self.ctl.handle_event({"type": "volume", "volume": 4})
        self.assertEqual(self.ctl.state.volume, 11)
        # Matching echo is accepted
        self.ctl.handle_event({"type": "volume", "volume": 11})
        self.assertEqual(self.ctl.state.volume, 11)

    def test_pairing_modal_lifecycle_resend_and_cancel(self) -> None:
        self.connect()
        states: list[bool] = []
        self.ctl.pairing_required.connect(states.append)
        self.client.receive(packet(3, 3, 88, 2))
        self.assertTrue(self.ctl.pairing)
        self.assertFalse(self.ctl._controls_on)
        # Resend keeps pairing active
        self.client.frames.clear()
        self.ctl.resend_pairing()
        self.assertEqual(self.client.frames, [p.cmd_connect_permit()])
        self.assertTrue(self.ctl.pairing)
        # Permit(1) unlocks
        self.client.receive(packet(3, 3, 85, 1))
        self.assertFalse(self.ctl.pairing)
        self.assertTrue(self.ctl._controls_on)
        # Cancel sends cmd_connect_cancel and disconnects
        self.client.receive(packet(3, 3, 88, 2))
        self.client.frames.clear()
        self.ctl.cancel_pairing()
        self.assertIn(p.cmd_connect_cancel(), self.client.frames)
        self.assertEqual(self.ctl.connection, "disconnecting")


if __name__ == "__main__":
    unittest.main()
