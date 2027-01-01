"""Automated GTK 4 / Libadwaita UI & event-dispatch test suite for Option B."""

from __future__ import annotations

import gettext
import os

os.environ["STEVIE_LANG"] = "fr"  # avant tout import de philips_stevie
from pathlib import Path
import re
import struct
import sys
import tempfile
import unittest
from unittest import mock
import warnings

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

try:
    import cairo
    import gi

    gi.require_version("Gtk", "4.0")
    gi.require_version("Adw", "1")
    from gi.repository import Adw, Gdk, Gio, GLib, Gtk
except (ImportError, ValueError):  # ValueError : PyGObject présent, mais sans GTK 4 ou Libadwaita
    raise unittest.SkipTest("GTK 4 et Libadwaita ne sont installés que sous Linux")

from philips_stevie import app as stevie_app  # noqa: E402
from philips_stevie import ble_client  # noqa: E402
from philips_stevie import i18n  # noqa: E402
from philips_stevie import fota as stevie_fota  # noqa: E402
from philips_stevie.ui import common as stevie_common  # noqa: E402
from philips_stevie.ui import device as stevie_device  # noqa: E402
from philips_stevie.ui import events as stevie_events  # noqa: E402
from philips_stevie.ble_client import ConfigStore  # noqa: E402
from philips_stevie.ui.connection import ConnectionMixin  # noqa: E402
from test_fota import make_image  # noqa: E402
from philips_stevie.protocol import (  # noqa: E402
    cmd_get_auracast_tx_mode,
    cmd_get_system_value2,
    cmd_reset_bass_treble,
    cmd_reset_eq,
    cmd_set_auracast_tx_mode,
    cmd_set_auracast_tx_start_stop,
    PLAYBACK_PLAY_PAUSE,
    REMOTE_KEYS,
    SOURCE_IDS,
    build_frame,
    cmd_connect_cancel,
    cmd_connect_permit,
    cmd_get_fw_version,
    cmd_get_speakers_status,
    cmd_remote_key,
    cmd_set_bass,
    cmd_set_eq_7band,
    cmd_set_eq_simple,
    cmd_set_speakers,
    cmd_set_treble,
    cmd_set_volume,
    db_to_wire,
    parse_frame,
)

# Trames d'état relevées sur une vraie platine (sources, volume 1/32, PHONO).
LIVE_SYSTEM_FRAMES = {
    "sys4": (
        "55aa8c0010035400008200de"
        + "00" * 132
        + "ad"
    ),
    "sys2": (
        "55aa140110035200000a010300007f18803e9f106666660680102000010002"
        + "00" * 9
        + "060006"
        + "00" * 51
        + "07a0023000004800008041800030c0000c0000000500040000003f"
        + "00" * 18
        + "10"
        + "00" * 110
        + "1300010001"
        + "00" * 25
        + "b2"
    ),
    "sys3": (
        "55aa800010035300007600c8000000000055"
        + "00" * 66
        + "0100000000001c0004000000000002000000010000000000000004"
        + "00" * 11
        + "01"
        + "00" * 9
        + "5e"
    ),
}


class PseudoTranslation(gettext.NullTranslations):
    """Fausse langue : textes 40 % plus longs et accentués, ou en lettres hébraïques. Variables gardées."""

    ACCENTS = str.maketrans("aceiounyACEIOU", "åçéîöüñýÅÇÉÎÖÜ")
    HEBREW = str.maketrans({chr(97 + i): chr(0x5D0 + i % 27) for i in range(26)})

    def __init__(self, kind: str) -> None:
        super().__init__()
        self.kind = kind

    def gettext(self, message: str) -> str:
        parts = re.split(r"(\{\w+\})", message)
        if self.kind == "rtl":
            return "".join(p if p.startswith("{") else p.lower().translate(self.HEBREW) for p in parts)
        words = " ".join(["lörem", "ïpsum", "dölor"] * (len(message) // 40 + 1))
        extra = words[: -(-len(message) * 2 // 5)].strip()
        return "".join(p if p.startswith("{") else p.translate(self.ACCENTS) for p in parts) + extra

    def ngettext(self, singular: str, plural: str, n: int) -> str:
        return self.gettext(singular if n == 1 else plural)


def use_pseudo_language(kind: str) -> str:
    i18n._translation = PseudoTranslation(kind)
    i18n._current = "he" if kind == "rtl" else "en"
    return i18n._current


def _pump_events(iterations: int = 30) -> None:
    ctx = GLib.MainContext.default()
    for _ in range(iterations):
        if not ctx.pending():
            break
        ctx.iteration(False)


def _wait(ms: int) -> None:
    """Laisse tourner la boucle principale pendant ce délai réel."""
    loop = GLib.MainLoop()
    GLib.timeout_add(ms, loop.quit)
    loop.run()


def _contrast(a: Gdk.RGBA, b: Gdk.RGBA) -> float:
    """Rapport de contraste WCAG."""
    def luminance(c: Gdk.RGBA) -> float:
        parts = [v / 12.92 if v <= 0.04045 else ((v + 0.055) / 1.055) ** 2.4 for v in (c.red, c.green, c.blue)]
        return 0.2126 * parts[0] + 0.7152 * parts[1] + 0.0722 * parts[2]

    low, high = sorted((luminance(a), luminance(b)))
    return (high + 0.05) / (low + 0.05)


def _make_bt_out_list_frame(cmd: int, entries: list[tuple[bytes, str]], cur_bt_no: int = 0) -> bytes:
    """Build a valid BT Out paired/discovered list frame (cmd=82 paired, cmd=83 discovered)."""
    body = bytearray()
    for mac, name in entries:
        nb = name.encode("utf-8")
        entry_len = 6 + len(nb)
        body.append(entry_len)
        body.extend(mac)
        body.extend(nb)
    # raw[12:14]=pad, raw[14]=page_byte (0x11 = page 1 of 1), raw[15]=(cur_bt_no << 4)
    ext = b"\x00\x00" + bytes([0x11, (cur_bt_no & 0x0F) << 4]) + bytes(body)
    return build_frame(1, 12, cmd, 2, 0, len(ext) & 0xFF, (len(ext) >> 8) & 0xFF, ext)


def _make_auracast_rx_list_frame(entries: list[tuple[int, str, bool]], cur_index: int = 0) -> bytes:
    """Build a valid Auracast RX list frame (17, 3, 82)."""
    body = bytearray()
    for idx, name, encrypted in entries:
        nb = name.encode("utf-8")
        sta = 0x03 if encrypted else 0x02  # bit0=encrypted, bit1=has_info
        body.append(len(nb))
        body.append(sta)
        body.append(idx & 0xFF)
        body.extend(nb)
    # raw[12:14]=pad, raw[14]=0, raw[15]=0x08 (last page, page 0), raw[16]=cur_index
    ext = b"\x00\x00" + bytes([0x00, 0x08, cur_index & 0x1F]) + bytes(body)
    return build_frame(17, 3, 82, 4, 0, len(ext) & 0xFF, (len(ext) >> 8) & 0xFF, ext)


def _make_auracast_rx_cur_frame(status: int, index: int, name: str) -> bytes:
    nb = name.encode("utf-8")
    dlen = len(nb) + 2
    ext = b"\x00\x00" + bytes([index & 0xFF, len(nb)]) + nb
    return build_frame(17, 3, 81, status, 0, dlen & 0xFF, (dlen >> 8) & 0xFF, ext)


def _make_fw_version_frame(text: str) -> bytes:
    b = text.encode("utf-8")
    ext = b"\x00\x00" + b
    return build_frame(16, 1, 81, 16, 0, len(b) & 0xFF, (len(b) >> 8) & 0xFF, ext)


def _make_fw_short_version_frame(ver: str) -> bytes:
    parts = [int(x) for x in ver.split(".")]
    digits = f"{parts[0]:02d}{parts[1]:02d}{parts[2]:02d}".encode("ascii")
    return build_frame(16, 1, 81, 1, 0, 6, 0, b"\x00\x00" + digits)


def _make_auracast_tx_passwd_frame(password: str) -> bytes:
    pw = password.encode("utf-8")
    ext = bytes([0, 0, len(pw)]) + pw
    return build_frame(17, 3, 91, 2, 0, len(pw) + 1, 0, ext)


def _make_auracast_tx_mode_frame(private: bool, active: bool) -> bytes:
    mode_type = 2 if private else 1
    status = 2 if active else 1
    return build_frame(17, 3, 87, mode_type, 0, 2, 0, b"\x00\x00" + bytes([status, 0]))


def _make_source_frame(src_id: int) -> bytes:
    return build_frame(7, 1, 82, *struct.pack("<I", src_id))


def _make_sys2(volume: int = 1, mute: int = 2, source: str | None = "PHONO") -> bytes:
    # source=None : ctrl_32 vaut 0, c'est-à-dire la veille (FUNC_IDLE).
    raw = bytearray(281)
    list_mask = SOURCE_IDS["PHONO"] | SOURCE_IDS["BLUETOOTH"] | SOURCE_IDS["AUDIO_IN"] | SOURCE_IDS["AURA"]
    lst = list_mask.to_bytes(4, "little")
    ctrl = (SOURCE_IDS[source] if source else 0).to_bytes(4, "little")
    raw[28:30] = bytes([volume, 0])
    raw[30:32] = bytes([mute, 0])
    raw[100:102] = lst[:2]
    raw[102:104] = ctrl[:2]
    raw[114:116] = lst[2:]
    raw[116:118] = ctrl[2:]
    return build_frame(16, 3, 82, ext=bytes(raw[12:-1]))


def _make_fake_client():
    client = mock.MagicMock()
    client.is_connected = False
    client.char_mtu = 517
    return client


@unittest.skipUnless(
    os.environ.get("DISPLAY") or os.environ.get("WAYLAND_DISPLAY"),
    "No display available for GTK 4 UI tests",
)
class StevieWindowCase(unittest.TestCase):
    """Fenêtre réelle, platine et configuration simulées."""

    firmware_enabled = True
    language = "fr"
    _app = None  # une seule application par processus
    pseudo = None  # fausse langue : "long" ou "rtl"

    @classmethod
    def setUpClass(cls) -> None:
        if not Gtk.is_initialized():
            ok = Gtk.init_check()
            if not ok:
                raise unittest.SkipTest("Gtk.init_check() failed")
        if StevieWindowCase._app is not None:
            return
        # NON_UNIQUE : sinon, une autre suite en cours possède déjà ce nom D-Bus, cette instance
        # est « distante », GTK ne l'initialise pas et créer une fenêtre plante (SIGSEGV).
        cls._app = StevieWindowCase._app = Adw.Application(
            application_id="io.github.philips_stevie.UnitTest", flags=Gio.ApplicationFlags.NON_UNIQUE
        )
        cls._app.connect("activate", lambda _a: None)
        cls._app.register(None)
        cls._app.activate()
        _pump_events()

    def setUp(self) -> None:
        self._tmpdir = tempfile.TemporaryDirectory()
        self._cfg_path = Path(self._tmpdir.name) / "config.json"

        # Capture GLib/GTK/Adw/Pango log warnings & criticals
        self._glib_logs: list[str] = []
        self._log_handler_ids: list[tuple[str, int]] = []
        flags = (
            GLib.LogLevelFlags.LEVEL_ERROR
            | GLib.LogLevelFlags.LEVEL_CRITICAL
            | GLib.LogLevelFlags.LEVEL_WARNING
        )

        def _on_glib_log(domain: str | None, level: GLib.LogLevelFlags, message: str) -> None:
            self._glib_logs.append(f"[{domain or 'GLib'}] {message}")

        for domain in ("", "Gtk", "Adwaita", "Pango", "Gdk", "GLib", "GLib-GObject", "GLib-GIO"):
            hid = GLib.log_set_handler(domain or None, flags, _on_glib_log)
            self._log_handler_ids.append((domain, hid))

        # GTK écrit une partie de ses avertissements (g_warning) sans passer par ces fonctions : lire aussi stderr.
        sys.stderr.flush()
        self._stderr_copy = tempfile.TemporaryFile()
        self._stderr_fd = os.dup(2)
        os.dup2(self._stderr_copy.fileno(), 2)
        self.addCleanup(self._restore_stderr)

        # Capture Python warnings
        self._warn_ctx = warnings.catch_warnings(record=True)
        self._py_warnings = self._warn_ctx.__enter__()
        warnings.simplefilter("always")

        # Patch ConfigStore & StevieBleClient so real config.json & BlueZ are untouched
        def _temp_config_store() -> ConfigStore:
            return ConfigStore(path=self._cfg_path)

        # Aucun accès réel : l'erreur arrête l'appel, et la liste le signale même depuis un autre thread.
        self._real_accesses: list[str] = []

        def _refuse(what: str):
            def refused(*args, **_kwargs):
                self._real_accesses.append(f"{what} {args[-1:]}")
                raise AssertionError(f"{what} : accès réel interdit dans un test")
            return refused

        for target, what in (
            ("socket.socket.connect", "réseau"),
            ("socket.socket.connect_ex", "réseau"),
            ("socket.getaddrinfo", "réseau"),
            ("philips_stevie.ble_client._get_bus", "Bluetooth"),
        ):
            guard = mock.patch(target, _refuse(what))
            guard.start()
            self.addCleanup(guard.stop)

        for method, result in (("inhibit", 1), ("uninhibit", None)):  # ne pas bloquer la veille du poste
            patcher = mock.patch.object(self._app, method, return_value=result)
            patcher.start()
            self.addCleanup(patcher.stop)

        self._fake_client = _make_fake_client()
        self._p_cfg = mock.patch.object(stevie_app, "ConfigStore", side_effect=_temp_config_store)
        self._p_ble = mock.patch.object(stevie_app, "StevieBleClient", return_value=self._fake_client)
        self._p_resume = mock.patch.object(
            stevie_fota, "RESUME_STATE_PATH", Path(self._tmpdir.name) / "ota_resume.json"
        )
        self._p_fw = mock.patch.object(stevie_fota, "FIRMWARE_UPDATE_ENABLED", self.firmware_enabled)
        self._p_fw.start()
        self._p_env = mock.patch.dict(os.environ, {"STEVIE_LANG": self.language})
        self._p_env.start()
        if self.pseudo:
            self._p_setup = mock.patch.object(i18n, "setup", side_effect=lambda _lang: use_pseudo_language(self.pseudo))
            self._p_setup.start()
        self._p_cfg.start()
        self._p_ble.start()
        self._p_resume.start()

        self.win = stevie_app.StevieWindow(self._app, auto_connect=False, smoke_test=False)
        self.win.present()
        _pump_events(60)

        # Capture sent frames
        self.sent_frames: list[bytes] = []
        self._p_send = mock.patch.object(self.win, "_send", side_effect=self.sent_frames.append)
        self._p_send.start()

    def _restore_stderr(self) -> str:
        """Rend la vraie sortie d'erreur, y recopie ce qui a été écrit et le renvoie."""
        if self._stderr_fd is None:
            return ""
        sys.stderr.flush()
        os.dup2(self._stderr_fd, 2)
        os.close(self._stderr_fd)
        self._stderr_fd = None
        with self._stderr_copy as copy:
            copy.seek(0)
            data = copy.read()
        os.write(2, data)
        return data.decode("utf-8", "replace")

    def tearDown(self) -> None:
        self._p_send.stop()
        self.win._stop_ota_verify_timer()
        self.win._cancel_timers()
        self.win.close()
        _pump_events(40)
        self.win.destroy()
        _pump_events(40)
        self._p_resume.stop()
        self._p_ble.stop()
        self._p_cfg.stop()
        self._p_fw.stop()
        if self.pseudo:
            self._p_setup.stop()
        self._p_env.stop()
        i18n.setup()
        Gtk.Widget.set_default_direction(Gtk.TextDirection.LTR)

        self._warn_ctx.__exit__(None, None, None)
        for domain, hid in self._log_handler_ids:
            GLib.log_remove_handler(domain, hid)
        self._tmpdir.cleanup()

        # Défaut connu du seul écran virtuel Broadway, sans rapport avec l'application.
        printed = [
            line for line in self._restore_stderr().splitlines()
            if re.search(r"-(WARNING|CRITICAL|ERROR) \*\*", line) and "gdk_frame_timings_submitted" not in line
        ]
        self.assertEqual(printed, [], f"GLib/GTK/Pango warnings printed: {printed}")
        self.assertEqual(self._real_accesses, [])
        # Assert zero GTK/Pango/GLib/Adw/Python warnings (excluding upstream PyGObject gi/events.py asyncio deprecation on Python 3.15)
        self.assertEqual(self._glib_logs, [], f"GLib/GTK/Pango warnings detected: {self._glib_logs}")
        py_warns = [
            f"{w.filename}:{w.lineno} {w.category.__name__}: {w.message}"
            for w in self._py_warnings
            if not (
                issubclass(w.category, DeprecationWarning)
                and str(w.filename).endswith("/gi/events.py")
                and "event_loop_policy" in str(w.message)
            )
        ]
        self.assertEqual(py_warns, [], f"Python warnings detected: {py_warns}")

    def _feed(self, raw: bytes) -> None:
        pkt = parse_frame(raw)
        self.assertTrue(pkt.checksum_ok, f"Bad test frame checksum: {raw.hex(' ')}")
        self.win._on_packet(pkt)
        _pump_events(30)

    def _set_connected(self, connected: bool = True) -> None:
        self._fake_client.is_connected = connected
        self.win._set_controls_sensitive(connected)
        self.win._update_connection_indicators()
        _pump_events(20)

    def _find_widgets(self, root: Gtk.Widget, cls: type) -> list[Gtk.Widget]:
        out: list[Gtk.Widget] = []
        if isinstance(root, cls):
            out.append(root)
        child = root.get_first_child()
        while child is not None:
            out.extend(self._find_widgets(child, cls))
            child = child.get_next_sibling()
        return out

    def _is_descendant(self, widget: Gtk.Widget, ancestor: Gtk.Widget) -> bool:
        node = widget.get_parent()
        while node is not None:
            if node is ancestor:
                return True
            node = node.get_parent()
        return False

    def _enclosing_header(self, widget: Gtk.Widget) -> Adw.HeaderBar | None:
        node = widget.get_parent()
        while node is not None:
            if isinstance(node, Adw.HeaderBar):
                return node
            node = node.get_parent()
        return None


class StevieGtkUiTest(StevieWindowCase):
    def test_sliders_match_their_labels_before_any_connection(self) -> None:
        scales = [self.win.bass_scale, self.win.treble_scale, *self.win._eq7_scales]
        self.assertEqual([s.get_value() for s in scales], [0.0] * 9)
        self._fake_client.write.assert_not_called()

    def test_real_network_and_bluetooth_are_refused(self) -> None:
        """La garde de la classe de base arrête bien les vrais chemins d'accès."""
        with self.assertRaises(Exception):
            stevie_fota.check_latest_firmware(mac="02:00:00:00:00:01", current_version="0.0.55", model_name="TAV3000")
        with self.assertRaises(Exception):
            ble_client.find_cached_philips_device("02:00:00:00:00:01")
        self.assertEqual({entry.split()[0] for entry in self._real_accesses}, {"réseau", "Bluetooth"})
        self._real_accesses.clear()

    # ---------------- 1. Navigation & Responsive ----------------

    def test_navigation_all_sections_and_broadcast_subtabs(self) -> None:
        expected_titles = {
            "listen": "Écoute",
            "sound": "Son & EQ",
            "sonic": "Sonic",
            "broadcast": "Diffusion",
            "remote": "Télécommande",
            "device": "Platine",
        }
        for sid, expected_title in expected_titles.items():
            self.win._select_section(sid, show_content=True)
            _pump_events(20)
            self.assertEqual(self.win._active_section, sid)
            self.assertEqual(self.win.section_stack.get_visible_child_name(), sid)
            self.assertEqual(self.win.content_title.get_title(), expected_title)
            self.assertIs(self.win.sidebar_list.get_selected_row(), self.win._sidebar_rows[sid])

            # Allocation / measure sanity on each section page
            child = self.win.section_stack.get_child_by_name(sid)
            self.assertIsNotNone(child)
            min_w, nat_w, _, _ = child.measure(Gtk.Orientation.HORIZONTAL, -1)
            min_h, nat_h, _, _ = child.measure(Gtk.Orientation.VERTICAL, max(400, nat_w))
            self.assertGreater(nat_w, 0, f"Zero natural width for section {sid}")
            self.assertGreater(nat_h, 0, f"Zero natural height for section {sid}")
            self.assertLessEqual(min_w, 600, f"Min width unexpectedly large for {sid}: {min_w}")

        # Switch through all 4 Diffusion sub-views
        self.win._select_section("broadcast", show_content=True)
        for tab_id in ("aura_rx", "aura_tx", "bt_out", "le_audio"):
            self.win._broadcast_tab_btns[tab_id].set_active(True)
            _pump_events(20)
            self.assertEqual(self.win.broadcast_stack.get_visible_child_name(), tab_id)

        # Toggle compact / Mini mode ON and OFF (via button + direct check)
        self.assertEqual(self.win.root_stack.get_visible_child_name(), "full")
        self.assertFalse(self.win._compact_mode)
        self.win.mini_btn.emit("clicked")
        _pump_events(20)
        self.assertTrue(self.win._compact_mode)
        self.assertEqual(self.win.root_stack.get_visible_child_name(), "compact")
        self.assertTrue(self.win.config.compact_mode)

        self.win._set_compact_mode(False)
        _pump_events(20)
        self.assertFalse(self.win._compact_mode)
        self.assertEqual(self.win.root_stack.get_visible_child_name(), "full")
        self.assertFalse(self.win.config.compact_mode)

        # Verify narrow resize triggers collapsed split view without errors
        self.win.set_default_size(500, 540)
        _pump_events(40)
        self.win.set_default_size(760, 540)
        _pump_events(40)

    # ---------------- 2. Full Packet -> Widget Sync ----------------

    def test_packet_sync_connect_and_system_state(self) -> None:
        self._set_connected(True)

        # connect_access code=2 : modal bloquant + envoi automatique de cmd_connect_permit
        self.sent_frames.clear()
        self._feed(build_frame(3, 3, 88, 2))
        self.assertTrue(self.win._pairing_pending)
        self.assertIsNotNone(self.win._pairing_dialog)
        self.assertIn(cmd_connect_permit(), self.sent_frames)

        # connect_permit code=1 : déverrouille et ferme le modal
        self._feed(build_frame(3, 3, 85, 1))
        self.assertFalse(self.win._pairing_pending)
        self.assertIsNone(self.win._pairing_dialog)

        # connect_access code=1 : rien à associer, modal absent
        self.sent_frames.clear()
        self._feed(build_frame(3, 3, 88, 1))
        self.assertFalse(self.win._pairing_pending)
        self.assertEqual(self.sent_frames, [])

        # Trames réelles sys4/sys2/sys3
        for frame_hex in LIVE_SYSTEM_FRAMES.values():
            self._feed(bytes.fromhex(frame_hex))
        self.assertEqual(self.win._volume_max, 32)
        self.assertEqual(self.win._current_volume, 1)
        self.assertFalse(self.win._muted)
        self.assertEqual(self.win.vol_value_label.get_label(), "1 / 32")
        self.assertEqual(self.win.compact_vol_label.get_label(), "1 / 32")
        self.assertEqual(self.win._current_source, "PHONO")
        self.assertTrue(self.win._source_buttons["PHONO"].get_active())
        self.assertTrue(self.win._compact_source_buttons["PHONO"].get_active())
        self.assertEqual(self.win._eq_target_bit, 0x80)
        self.assertEqual(self.win.eq_curve._values, [0.0] * 7)
        self.assertEqual(int(self.win.bass_scale.get_value()), 0)
        self.assertEqual(int(self.win.treble_scale.get_value()), 0)
        self.assertFalse(self.win._bt_out_enabled)
        self.assertFalse(self.win.le_audio_row.get_active())
        self.assertFalse(self.win._auracast_active)
        self.assertFalse(self.win._auracast_private)
        for expected_src in ("BLUETOOTH", "AUDIO_IN", "AURA", "PHONO"):
            self.assertIn(expected_src, self.win._available_sources)

        # FW version & short version
        self._feed(_make_fw_version_frame("MCU: 26.11.20\nBT OUT: 0.0.36\nBT: 0.0.55"))
        self.assertIn("MCU: 26.11.20", self.win.info_fw_row.get_subtitle())
        self.assertIn("BT: 0.0.55", self.win.info_fw_row.get_subtitle())
        self._feed(_make_fw_short_version_frame("0.0.55"))
        self.assertEqual(self.win.info_fw_short_row.get_subtitle(), "00.00.55")

    def test_packet_sync_volume_mute_source_playback(self) -> None:
        self._set_connected(True)
        self.win._volume_max = 32

        # Volume
        self._feed(build_frame(1, 2, 50, 0, 0, 17, 0))
        self.assertEqual(self.win._current_volume, 17)
        self.assertEqual(int(self.win.vol_scale.get_value()), 17)
        self.assertEqual(int(self.win.compact_vol_scale.get_value()), 17)
        self.assertEqual(self.win.vol_value_label.get_label(), "17 / 32")
        self.assertEqual(self.win.compact_vol_label.get_label(), "17 / 32")

        # Max volume label formatting sanity (check width_chars >= 7 for "32 / 32")
        self._feed(build_frame(1, 2, 50, 0, 0, 32, 0))
        self.assertEqual(self.win.compact_vol_label.get_label(), "32 / 32")
        self.assertGreaterEqual(self.win.compact_vol_label.get_width_chars(), 7)

        # Mute ON
        self._feed(build_frame(1, 2, 84, 1))
        self.assertTrue(self.win._muted)
        self.assertTrue(self.win.mute_btn.get_active())
        self.assertTrue(self.win.compact_mute_btn.get_active())
        self.assertEqual(self.win.mute_btn.get_icon_name(), "audio-volume-muted-symbolic")
        self.assertEqual(self.win.compact_mute_btn.get_icon_name(), "audio-volume-muted-symbolic")

        # Mute OFF
        self._feed(build_frame(1, 2, 84, 2))
        self.assertFalse(self.win._muted)
        self.assertFalse(self.win.mute_btn.get_active())
        self.assertFalse(self.win.compact_mute_btn.get_active())
        self.assertEqual(self.win.mute_btn.get_icon_name(), "audio-volume-high-symbolic")
        self.assertEqual(self.win.compact_mute_btn.get_icon_name(), "audio-volume-high-symbolic")

        # Source
        self._feed(_make_source_frame(SOURCE_IDS["BLUETOOTH"]))
        self.assertEqual(self.win._current_source, "BLUETOOTH")
        self.assertTrue(self.win._source_buttons["BLUETOOTH"].get_active())
        self.assertTrue(self.win._compact_source_buttons["BLUETOOTH"].get_active())
        self.assertIn("Bluetooth", self.win.content_title.get_subtitle())

        # Playback state playing=True -> pause icon
        self._feed(build_frame(1, 8, 81, 1))
        self.assertTrue(self.win._playback_playing)
        self.assertEqual(self.win.play_btn.get_icon_name(), "media-playback-pause-symbolic")
        r_img = self.win.remote_play_btn.get_child().get_first_child()
        self.assertEqual(r_img.get_icon_name(), "media-playback-pause-symbolic")

        # Playback state playing=False -> play icon
        self._feed(build_frame(1, 8, 81, 2))
        self.assertFalse(self.win._playback_playing)
        self.assertEqual(self.win.play_btn.get_icon_name(), "media-playback-start-symbolic")
        self.assertEqual(r_img.get_icon_name(), "media-playback-start-symbolic")

    def test_standby_state_shows_banner_and_clears_source(self) -> None:
        self._set_connected(True)

        # Une source active d'abord.
        self._feed(_make_sys2(source="PHONO"))
        self.assertFalse(self.win._standby)
        self.assertTrue(self.win._source_buttons["PHONO"].get_active())

        # Puis la veille : aucune source cochée, bannière « Réveiller » visible.
        self._feed(_make_sys2(source=None))
        self.assertTrue(self.win._standby)
        self.assertFalse(any(b.get_active() for b in self.win._source_buttons.values()))
        self.assertFalse(any(b.get_active() for b in self.win._compact_source_buttons.values()))
        self.assertIn("Veille", self.win.content_title.get_subtitle())
        self.assertTrue(self.win.standby_banner.get_revealed())
        # Les sources restent cliquables pour réveiller la platine ; le bouton Power aussi.
        self.assertTrue(self.win._src_flow.get_sensitive())
        self.assertTrue(self.win.power_btn.get_sensitive())

        # Réveil : retour à une source active, bannière masquée.
        self._feed(_make_sys2(source="BLUETOOTH"))
        self.assertFalse(self.win._standby)
        self.assertTrue(self.win._source_buttons["BLUETOOTH"].get_active())
        self.assertFalse(self.win.standby_banner.get_revealed())

    def test_packet_sync_eq_tone_and_grey_masks(self) -> None:
        self._set_connected(True)

        # EQ target -> Balanced (0x04), eq_type=1
        self._feed(build_frame(1, 1, 83, 0x04, 0x10))
        self.assertEqual(self.win._eq_target_bit, 0x04)
        self.assertTrue(self.win._eq_buttons[0x04].get_active())

        # 7-band low: dBs [-2, -1, 0, +1] -> wire [4, 5, 6, 7]
        low_dl = (5 << 4) | 4
        low_dh = (7 << 4) | 6
        self._feed(build_frame(1, 1, 82, 1, 0, low_dl, low_dh))
        # 7-band high: dBs [+2, +3, -5] -> wire [8, 9, 1]
        high_dl = (9 << 4) | 8
        high_dh = 1
        self._feed(build_frame(1, 1, 82, 2, 0, high_dl, high_dh))

        expected_dbs = [-2, -1, 0, 1, 2, 3, -5]
        self.assertEqual(self.win.eq_curve._values, [float(v) for v in expected_dbs])
        for i, db in enumerate(expected_dbs):
            self.assertEqual(int(self.win._eq7_scales[i].get_value()), db)
            self.assertEqual(
                self.win._eq7_labels[i].get_label(),
                f"+{db} dB" if db > 0 else f"{db} dB",
            )

        # Bass & treble
        self._feed(build_frame(2, 1, 81, 0, 0, db_to_wire(3), 0))
        self.assertEqual(int(self.win.bass_scale.get_value()), 3)
        self.assertEqual(self.win.bass_label.get_label(), "+3 dB")
        self._feed(build_frame(2, 1, 82, 0, 0, db_to_wire(-2), 0))
        self.assertEqual(int(self.win.treble_scale.get_value()), -2)
        self.assertEqual(self.win.treble_label.get_label(), "-2 dB")

        # Grey bass mask disables bass on target 0x04; grey treble mask enables treble
        self._feed(build_frame(2, 1, 84, 0x04, 0x00))
        self.assertFalse(self.win.bass_row.get_sensitive())
        self.assertTrue(self.win.treble_row.get_sensitive())

        # Switch to grey treble mask for 0x04 and clear grey bass
        self._feed(build_frame(2, 1, 84, 0x00, 0x00))
        self._feed(build_frame(2, 1, 85, 0x04, 0x00))
        self.assertTrue(self.win.bass_row.get_sensitive())
        self.assertFalse(self.win.treble_row.get_sensitive())

        # Switch target to Custom (0x80) -> both sensitive again
        self._feed(build_frame(1, 1, 83, 0x80, 0x10))
        self.assertTrue(self.win.bass_row.get_sensitive())
        self.assertTrue(self.win.treble_row.get_sensitive())

    def test_packet_sync_sonic(self) -> None:
        self._set_connected(True)

        # Pre-seed distinct volume for Pink Noise (type 4) so we verify volume sync on sonic_play
        self.win._sonic_volumes[4] = 72
        self.win._sonic_volumes[1] = 35

        # Alpha waves playing (type=1, code=2)
        self._feed(build_frame(7, 4, 85, 2, 0, 1, 0))
        self.assertEqual(self.win._sonic_playing_type, 1)
        self.assertIn("Relaxation", self.win.sonic_status_label.get_label())
        self.assertTrue(self.win._sonic_mode_buttons[1].get_active())
        self.assertEqual([b.get_label() for _, b in self.win._sonic_timer_buttons], ["5 min", "10 min", "15 min"])
        self.assertEqual(int(self.win.sonic_vol_scale.get_value()), 35)
        self.assertEqual(self.win.sonic_vol_label.get_label(), "35 %")

        # Pink noise playing (type=4, code=2) -> dynamic timer switches to 30 min/1 h/1 h 30
        self._feed(build_frame(7, 4, 85, 2, 0, 4, 0))
        self.assertEqual(self.win._sonic_playing_type, 4)
        self.assertIn("Masquage sonore", self.win.sonic_status_label.get_label())
        self.assertTrue(self.win._sonic_mode_buttons[4].get_active())
        self.assertEqual(
            [b.get_label() for _, b in self.win._sonic_timer_buttons],
            ["30 min", "1 h", "1 h 30"],
        )
        self.assertEqual(int(self.win.sonic_vol_scale.get_value()), 72)
        self.assertEqual(self.win.sonic_vol_label.get_label(), "72 %")

        # Sonic timer update -> 1 h (64)
        self._feed(build_frame(7, 4, 83, 64, 0, 4, 0))
        self.assertEqual(self.win._sonic_timers[4], 64)
        active_timer = [t for t, b in self.win._sonic_timer_buttons if b.get_active()]
        self.assertEqual(active_timer, [64])

        # Sonic volume update -> 80%
        self._feed(build_frame(7, 4, 84, 4, 0, 80, 0))
        self.assertEqual(int(self.win.sonic_vol_scale.get_value()), 80)
        self.assertEqual(self.win.sonic_vol_label.get_label(), "80 %")

        # Sonic stop (type=4, code=1)
        self._feed(build_frame(7, 4, 85, 1, 0, 4, 0))
        self.assertIsNone(self.win._sonic_playing_type)
        self.assertEqual(self.win.sonic_status_label.get_label(), "Arrêté")

    def test_packet_sync_bt_out_and_auracast_special_chars(self) -> None:
        self._set_connected(True)

        # BT Out ON
        self._feed(build_frame(1, 12, 81, 2))
        self.assertTrue(self.win._bt_out_enabled)
        self.assertTrue(self.win.bt_out_switch.get_active())

        # BT Out paired & discovered with Pango-hostile characters
        special_name = "Bang & Olufsen <Test>"
        self._feed(
            _make_bt_out_list_frame(
                82,
                [(b"\xAA\xBB\xCC\xDD\xEE\x01", special_name)],
                cur_bt_no=1,
            )
        )
        self.assertEqual(len(self.win._bt_paired_rows), 1)
        self.assertEqual(self.win._bt_paired_rows[0].get_title(), special_name)

        self._feed(
            _make_bt_out_list_frame(
                83,
                [(b"\x11\x22\x33\x44\x55\x66", "JBL <Clip> & Go")],
                cur_bt_no=0,
            )
        )
        self.assertEqual(len(self.win._bt_disc_rows), 1)
        self.assertEqual(self.win._bt_disc_rows[0].get_title(), "JBL <Clip> & Go")

        # Auracast RX current & list with special chars + encrypted lock icon
        rx_name = "Salon <Hi-Fi> & Jazz"
        self._feed(_make_auracast_rx_cur_frame(4, 1, rx_name))
        self.assertEqual(self.win.aura_rx_cur_row.get_subtitle(), rx_name)

        self._feed(
            _make_auracast_rx_list_frame(
                [(1, rx_name, True), (2, "Public Stream", False)],
                cur_index=1,
            )
        )
        self.assertEqual(len(self.win._aura_rx_rows), 2)
        self.assertEqual(self.win._aura_rx_rows[0].get_title(), rx_name)
        self.assertIn("Protégé", self.win._aura_rx_rows[0].get_subtitle())

        # Scan status notifications
        for status_code in (2, 8, 4, 1):
            self._feed(build_frame(17, 3, 100, status_code))

        # Auracast TX mode & password
        self._feed(_make_auracast_tx_mode_frame(private=True, active=True))
        self.assertTrue(self.win._auracast_active)
        self.assertTrue(self.win._auracast_private)
        self.assertTrue(self.win.aura_switch.get_active())
        self.assertTrue(self.win.aura_private_btn.get_active())
        self.assertFalse(self.win.aura_mode_row.get_sensitive())
        self.assertFalse(self.win.aura_pw_row.get_sensitive())

        self._feed(_make_auracast_tx_passwd_frame("Stevie123"))
        self.assertEqual(self.win.aura_pw_row.get_text(), "Stevie123")

        # Auracast RX password dialog with special characters in broadcast name
        from philips_stevie.protocol import AuracastBroadcastEntry
        enc_entry = AuracastBroadcastEntry(index=1, name=rx_name, encrypted=True, has_info=True, selected=False)
        self.win._on_aura_rx_join_clicked(enc_entry)
        _pump_events(20)
        pw_dlg = self.win.get_visible_dialog()
        self.assertIsInstance(pw_dlg, Adw.AlertDialog)
        pw_dlg.close()
        _pump_events(20)

        # Device firmware PreferencesGroup title renders '&' cleanly (not literal '&amp;')
        def _find_label(w: Gtk.Widget) -> list[str]:
            out: list[str] = []
            if isinstance(w, Gtk.Label) and w.get_text():
                out.append(w.get_text())
            c = w.get_first_child()
            while c is not None:
                out.extend(_find_label(c))
                c = c.get_next_sibling()
            return out

        fw_labels = _find_label(self.win.fw_group)
        self.assertIn("Mises à jour du firmware", fw_labels)

    # ---------------- 3. Custom PC EQ Presets (temp ConfigStore) ----------------

    def test_custom_eq_preset_save_apply_delete(self) -> None:
        self._set_connected(True)
        self.win._select_section("sound", show_content=True)
        _pump_events(20)

        # Configure custom curve + bass + treble
        self.win._eq_7band_wire = [db_to_wire(b) for b in (2, 1, 0, -1, 0, 2, 3)]
        self.win._apply_eq7_sliders()
        self.win._updating_ui = True
        try:
            self.win.bass_scale.set_value(2)
            self.win.treble_scale.set_value(-1)
        finally:
            self.win._updating_ui = False

        preset_name = "Rock & Roll <Live>"
        self.win.preset_popover.popup()
        _pump_events(20)
        self.win.preset_name_entry.set_text(preset_name)
        self.win.preset_name_entry.emit("activate")
        _pump_events(40)

        # Popover closed and preset appears in all 3 combo rows
        self.assertFalse(self.win.preset_popover.get_visible())
        self.assertIn(preset_name, self.win._preset_names)
        idx = self.win._preset_names.index(preset_name)
        for combo in (self.win.quick_preset_row, self.win.preset_combo_row, self.win.compact_preset_row):
            self.assertEqual(combo.get_selected(), idx)
            self.assertEqual(combo.get_selected_item().get_string(), preset_name)

        # Apply preset -> verify 0x80, 7-band, bass, treble frames emitted
        self.sent_frames.clear()
        self.win._apply_selected_preset(self.win.preset_combo_row)
        _pump_events(30)
        expected_frames = [
            cmd_set_eq_simple(0x80, eq_type=self.win._eq_type),
            *cmd_set_eq_7band([db_to_wire(b) for b in (2, 1, 0, -1, 0, 2, 3)]),
            cmd_set_bass(db_to_wire(2)),
            cmd_set_treble(db_to_wire(-1)),
        ]
        self.assertEqual(self.sent_frames, expected_frames)

        # Delete preset and verify removal
        self.win._on_delete_preset_clicked(Gtk.Button())
        _pump_events(30)
        self.assertNotIn(preset_name, self.win._preset_names)

        # Confirm temp config file was used and real config was never targeted
        self.assertTrue(self._cfg_path.exists())
        self.assertEqual(self.win.config.path, self._cfg_path)
        self.assertNotEqual(
            self.win.config.path.resolve(),
            (Path.home() / ".config" / "philips-stevie" / "config.json").resolve(),
        )

    # ---------------- 4. Keyboard Shortcuts ----------------

    def test_keyboard_shortcuts_and_suppression(self) -> None:
        self._set_connected(True)
        self.win._available_sources = ["PHONO", "BLUETOOTH", "AUDIO_IN", "AURA"]
        self.win._rebuild_source_buttons(self.win._available_sources)
        self.win._volume_max = 32
        self.win._set_volume_ui(10)
        self.win._set_muted_ui(False)
        _pump_events(20)

        # Ctrl+1..Ctrl+6 navigation
        for kv, sid in (
            (Gdk.KEY_1, "listen"),
            (Gdk.KEY_2, "sound"),
            (Gdk.KEY_3, "sonic"),
            (Gdk.KEY_4, "broadcast"),
            (Gdk.KEY_5, "remote"),
            (Gdk.KEY_6, "device"),
        ):
            handled = self.win._on_key_pressed(None, kv, 0, Gdk.ModifierType.CONTROL_MASK)
            self.assertTrue(handled)
            self.assertEqual(self.win._active_section, sid)

        # Ctrl+M toggles compact mode ON then OFF
        self.assertTrue(self.win._on_key_pressed(None, Gdk.KEY_m, 0, Gdk.ModifierType.CONTROL_MASK))
        self.assertTrue(self.win._compact_mode)
        self.assertTrue(self.win._on_key_pressed(None, Gdk.KEY_M, 0, Gdk.ModifierType.CONTROL_MASK))
        self.assertFalse(self.win._compact_mode)

        # Volume +, =, Up, -, Down (hors de la liste des sections, qui garde ses flèches)
        self.win.set_focus(None)
        for kv, expected in (
            (Gdk.KEY_plus, 11),
            (Gdk.KEY_equal, 12),
            (Gdk.KEY_Up, 13),
            (Gdk.KEY_minus, 12),
            (Gdk.KEY_Down, 11),
        ):
            self.assertTrue(self.win._on_key_pressed(None, kv, 0, Gdk.ModifierType(0)))
            self.assertEqual(self.win._current_volume, expected)

        # Mute M
        self.assertTrue(self.win._on_key_pressed(None, Gdk.KEY_m, 0, Gdk.ModifierType(0)))
        self.assertTrue(self.win._muted)
        self.assertTrue(self.win._on_key_pressed(None, Gdk.KEY_M, 0, Gdk.ModifierType(0)))
        self.assertFalse(self.win._muted)

        # Sources 1..4
        for kv, expected_src in (
            (Gdk.KEY_1, "PHONO"),
            (Gdk.KEY_2, "BLUETOOTH"),
            (Gdk.KEY_3, "AUDIO_IN"),
            (Gdk.KEY_4, "AURA"),
        ):
            self.assertTrue(self.win._on_key_pressed(None, kv, 0, Gdk.ModifierType(0)))
            self.assertEqual(self.win._current_source, expected_src)
            self._feed(_make_source_frame(SOURCE_IDS[expected_src]))

        # Space -> playback play/pause
        self.sent_frames.clear()
        self.assertTrue(self.win._on_key_pressed(None, Gdk.KEY_space, 0, Gdk.ModifierType(0)))
        self.assertTrue(any(f[4:8] == bytes([1, 8, 17, PLAYBACK_PLAY_PAUSE]) for f in self.sent_frames))

        # Suppressed when preset_popover is visible
        self.win._select_section("sound", show_content=True)
        self.win.preset_popover.popup()
        _pump_events(20)
        self.assertFalse(self.win._on_key_pressed(None, Gdk.KEY_space, 0, Gdk.ModifierType(0)))
        self.assertFalse(self.win._on_key_pressed(None, Gdk.KEY_m, 0, Gdk.ModifierType(0)))
        self.assertFalse(self.win._on_key_pressed(None, Gdk.KEY_1, 0, Gdk.ModifierType.CONTROL_MASK))
        self.win.preset_popover.popdown()
        _pump_events(20)

        # Suppressed when focus is inside Gtk.Entry / Gtk.Text
        self.win._select_section("broadcast", show_content=True)
        self.win._broadcast_tab_btns["aura_tx"].set_active(True)
        self.win._auracast_active = False
        self.win._update_dynamic_sensitivity()
        _pump_events(20)
        self.win.aura_pw_row.grab_focus()
        _pump_events(20)
        focus = self.win.get_focus()
        self.assertIsInstance(focus, (Gtk.Editable, Gtk.Text))
        self.assertFalse(self.win._on_key_pressed(None, Gdk.KEY_space, 0, Gdk.ModifierType(0)))
        self.assertFalse(self.win._on_key_pressed(None, Gdk.KEY_m, 0, Gdk.ModifierType(0)))

    # ---------------- 5. Pairing Dialog & Conflict/Safety ----------------

    def test_auracast_stop_lost_during_start_is_sent_once_more(self) -> None:
        stop = cmd_set_auracast_tx_start_stop(False)
        active = _make_auracast_tx_mode_frame(private=False, active=True)
        with mock.patch.object(self.win, "_send") as send, mock.patch.object(self.win, "_reread_auracast_tx", return_value=False):
            self._feed(active)
            send.assert_not_called()  # diffusion lancée ailleurs : ne pas la couper
            self.win.aura_switch.set_active(False)
            send.reset_mock()
            self._feed(active)
            send.assert_called_once_with(stop)
            self.assertFalse(self.win._auracast_active)
            self._feed(active)
            send.assert_called_once()
            self.assertTrue(self.win._auracast_active)

    def test_pairing_dialog_and_auracast_conflict_dialog(self) -> None:
        # _on_scan_done([]) cleanly opens pairing help dialog without crashing
        self.win._on_scan_done([])
        _pump_events(30)
        self.assertFalse(self.win._busy)

        # Dismiss any presented dialog
        dlg = self.win.get_visible_dialog()
        self.assertIsInstance(dlg, Adw.AlertDialog)
        dlg.close()
        _pump_events(30)

        # Auracast TX conflict dialog when bt_out_enabled=True
        self._set_connected(True)
        self.win._bt_out_enabled = True
        self.win._auracast_active = False
        self.win.aura_switch.set_active(True)
        _pump_events(30)
        conflict_dlg = self.win.get_visible_dialog()
        self.assertIsInstance(conflict_dlg, Adw.AlertDialog)
        conflict_dlg.close()
        _pump_events(30)

    # ---------------- 6. Android-Style Télécommande ----------------

    def test_remote_13_buttons_sensitivity_and_frames(self) -> None:
        self.win._select_section("remote", show_content=True)
        _pump_events(40)

        sw = self.win.section_stack.get_child_by_name("remote")
        self.assertIsNotNone(sw)
        buttons = self._find_widgets(sw, Gtk.Button)
        self.assertEqual(len(buttons), 13, f"Expected 13 remote buttons, got {len(buttons)}")

        expected_by_tooltip = {
            "Marche / Veille": "POWER",
            "Sourdine": "MUTE",
            "Phono (Vinyle)": "PHONO",
            "Bluetooth (appui long : mode association)": "BT",
            "Audio-In (3,5 mm)": "AUDIO_IN",
            "Auracast™": "AURACAST",
            "Volume +": "VOL_UP",
            "Précédent": "PREV",
            "Lecture / Pause": "PLAY_PAUSE",
            "Suivant": "NEXT",
            "Volume −": "VOL_DOWN",
            "Style sonore (EQ)": "EQ",
            "Sortie Bluetooth (BT Out)": "BT_OUT",
        }
        btn_map: dict[str, Gtk.Button] = {}
        for btn in buttons:
            tip = btn.get_tooltip_text()
            self.assertIn(tip, expected_by_tooltip, f"Unexpected remote button tooltip: {tip!r}")
            btn_map[expected_by_tooltip[tip]] = btn
        self.assertEqual(set(btn_map.keys()), set(expected_by_tooltip.values()))

        # Disconnected -> all 13 buttons are effectively insensitive (via ancestor card)
        self._set_connected(False)
        for key_name, btn in btn_map.items():
            self.assertFalse(btn.is_sensitive(), f"Remote button {key_name} should be insensitive when disconnected")

        # Connected -> all 13 buttons are sensitive and emit exact cmd_remote_key frames
        from philips_stevie.source_switch import REMOTE_SOURCE_MAP

        self._set_connected(True)
        for key_name, btn in btn_map.items():
            self.assertTrue(btn.is_sensitive(), f"Remote button {key_name} should be sensitive when connected")
            self.sent_frames.clear()
            btn.emit("clicked")
            _pump_events(15)
            expected_frame = cmd_remote_key(REMOTE_KEYS[key_name])
            self.assertEqual(
                self.sent_frames,
                [expected_frame],
                f"Button {key_name} emitted {self.sent_frames!r}, expected {[expected_frame]!r}",
            )
            if key_name in REMOTE_SOURCE_MAP:
                self._feed(_make_source_frame(SOURCE_IDS[REMOTE_SOURCE_MAP[key_name]]))
            pkt = parse_frame(expected_frame)
            self.assertEqual((pkt.main, pkt.sub, pkt.cmd), (9, 2, 17))
            self.assertEqual(pkt.code_h, REMOTE_KEYS[key_name])
            self.assertEqual((pkt.data_l, pkt.data_h), (1, 0))

    def test_remote_bt_long_press_and_subsequent_short_click(self) -> None:
        self._set_connected(True)
        self.win._select_section("remote", show_content=True)
        _pump_events(40)

        sw = self.win.section_stack.get_child_by_name("remote")
        bt_btn = next(
            b
            for b in self._find_widgets(sw, Gtk.Button)
            if b.get_tooltip_text() == "Bluetooth (appui long : mode association)"
        )
        long_gestures = [
            c for c in bt_btn.observe_controllers() if isinstance(c, Gtk.GestureLongPress)
        ]
        self.assertEqual(len(long_gestures), 1, "BT button must have exactly one Gtk.GestureLongPress")
        bt_long = long_gestures[0]

        # Simulate long press followed by release -> clicked (must NOT send duplicate short click)
        self.sent_frames.clear()
        bt_long.emit("begin", None)
        bt_long.emit("pressed", 25.0, 25.0)
        bt_btn.emit("clicked")
        _pump_events(25)

        expected_long = cmd_remote_key(REMOTE_KEYS["BT"], long_press=True)
        pkt_long = parse_frame(expected_long)
        self.assertEqual((pkt_long.data_l, pkt_long.data_h), (2, 2))
        self.assertEqual(self.sent_frames, [expected_long])

        # Subsequent short click must emit long_press=False (data_l=1, data_h=0)
        self.sent_frames.clear()
        bt_long.emit("begin", None)
        bt_btn.emit("clicked")
        _pump_events(25)

        expected_short = cmd_remote_key(REMOTE_KEYS["BT"], long_press=False)
        pkt_short = parse_frame(expected_short)
        self.assertEqual((pkt_short.data_l, pkt_short.data_h), (1, 0))
        self.assertEqual(self.sent_frames, [expected_short])

    def test_remote_diamond_ring_and_auracast_icon_light_dark(self) -> None:
        self.win._select_section("remote", show_content=True)
        _pump_events(40)

        sw = self.win.section_stack.get_child_by_name("remote")
        rings = self._find_widgets(sw, stevie_app.RemoteDiamondRing)
        self.assertEqual(len(rings), 1)
        ring = rings[0]

        aura_imgs = [
            img
            for img in self._find_widgets(sw, Gtk.Image)
            if img.get_icon_name() == "auracast-symbolic"
        ]
        self.assertEqual(len(aura_imgs), 1)

        icon_theme = Gtk.IconTheme.get_for_display(Gdk.Display.get_default())
        self.assertTrue(icon_theme.has_icon("auracast-symbolic"))
        paintable = icon_theme.lookup_icon(
            "auracast-symbolic",
            None,
            24,
            1,
            Gtk.TextDirection.LTR,
            Gtk.IconLookupFlags.NONE,
        )
        self.assertIsNotNone(paintable)
        self.assertIsInstance(paintable, Gtk.SymbolicPaintable)
        icon_file = paintable.get_file()
        self.assertIsNotNone(icon_file)
        self.assertTrue(icon_file.get_path().endswith("/assets/auracast-symbolic.svg"))

        sm = Adw.StyleManager.get_default()
        orig_scheme = sm.get_color_scheme()
        try:
            renders: dict[str, bytes] = {}
            for label, scheme, fg_hex in (
                ("light", Adw.ColorScheme.FORCE_LIGHT, "#222222"),
                ("dark", Adw.ColorScheme.FORCE_DARK, "#ffffff"),
            ):
                sm.set_color_scheme(scheme)
                _pump_events(40)

                # Verify RemoteDiamondRing renders non-empty pixels
                surf = cairo.ImageSurface(cairo.FORMAT_ARGB32, 268, 204)
                cr = cairo.Context(surf)
                ring._on_draw(ring, cr, 268, 204)
                raw = bytes(surf.get_data())
                self.assertGreater(sum(1 for b in raw if b != 0), 1000)
                renders[label] = raw

                # Verify auracast-symbolic snapshots cleanly with theme foreground color
                snap = Gtk.Snapshot()
                fg = Gdk.RGBA()
                self.assertTrue(fg.parse(fg_hex))
                paintable.snapshot_symbolic(snap, 24, 24, [fg])
                self.assertIsNotNone(snap.to_node())

            # Light and dark strokes must differ visually
            self.assertNotEqual(renders["light"], renders["dark"])
        finally:
            sm.set_color_scheme(orig_scheme)
            _pump_events(20)

    def test_remote_page_fits_without_scrolling_and_play_icon_syncs(self) -> None:
        self._set_connected(True)
        self.win.set_default_size(760, 540)
        self.win._select_section("remote", show_content=True)
        _pump_events(60)

        sw = self.win.section_stack.get_child_by_name("remote")
        self.assertIsInstance(sw, Gtk.ScrolledWindow)
        viewport = sw.get_child()
        wrapper = viewport.get_child()
        mw, nw, _, _ = wrapper.measure(Gtk.Orientation.HORIZONTAL, -1)
        _mh, nat_h, _, _ = wrapper.measure(Gtk.Orientation.VERTICAL, max(320, nw))
        self.assertLessEqual(nat_h, 485, f"Remote page natural height {nat_h}px exceeds 485px")
        self.assertLessEqual(mw, 500, f"Remote page min width {mw}px unexpectedly wide")

        vadj = sw.get_vadjustment()
        self.assertLessEqual(
            vadj.get_upper(),
            vadj.get_page_size() + 0.5,
            f"Remote page requires vertical scrolling: upper={vadj.get_upper()} > page={vadj.get_page_size()}",
        )

        # Verify remote_play_btn icon tracks playback_state True -> pause, False -> play
        r_imgs = self._find_widgets(self.win.remote_play_btn, Gtk.Image)
        self.assertEqual(len(r_imgs), 1)
        r_img = r_imgs[0]

        self._feed(build_frame(1, 8, 81, 1))
        self.assertTrue(self.win._playback_playing)
        self.assertEqual(r_img.get_icon_name(), "media-playback-pause-symbolic")

        self._feed(build_frame(1, 8, 81, 2))
        self.assertFalse(self.win._playback_playing)
        self.assertEqual(r_img.get_icon_name(), "media-playback-start-symbolic")

    # ---------------- Diffusion Auracast TX ----------------

    def test_auracast_privacy_click_sends_one_command(self) -> None:
        self._set_connected(True)
        self.sent_frames.clear()
        for button, private in (
            (self.win.aura_private_btn, True),
            (self.win.aura_public_btn, False),
            (self.win.aura_private_btn, True),
        ):
            button.emit("clicked")
            _pump_events()
            self.assertTrue(button.get_active())
            self.assertEqual(self.sent_frames, [cmd_set_auracast_tx_mode(private)])
            self.assertEqual(self.win._auracast_private, private)
            button.emit("clicked")  # déjà choisi : rien à envoyer
            self.assertEqual(len(self.sent_frames), 1)
            self.sent_frames.clear()
        for private in (False, True, False):  # état annoncé par la platine
            self._feed(_make_auracast_tx_mode_frame(private=private, active=False))
            self.assertEqual(self.win.aura_private_btn.get_active(), private)
        self.assertEqual(self.sent_frames, [])

    # ---------------- Actions différées ----------------

    def _start_sound_timers(self) -> None:
        self.win.bass_scale.set_value(3)
        self.win.treble_scale.set_value(-3)
        self.win._eq7_scales[0].set_value(4)
        self.assertLessEqual({"bass", "treble", "eq7"}, set(self.win._timers))

    def _start_all_timers(self) -> None:
        self.win._auracast_stopped_at = None
        self._feed(_make_auracast_tx_mode_frame(private=False, active=True))
        self.win.aura_switch.set_active(False)
        self.win.bt_out_switch.set_active(True)
        self.win.vol_scale.set_value(9)
        self.win.sonic_vol_scale.set_value(70)
        self.win._send_playback(PLAYBACK_PLAY_PAUSE)
        self._start_sound_timers()
        self.assertEqual(
            set(self.win._timers),
            {"volume", "bass", "treble", "eq7", "sonic_volume", "playback_read", "bt_paired_read",
             "auracast_read_2000", "auracast_read_9000"},
        )

    def test_disconnect_and_close_cancel_every_timer(self) -> None:
        for leave in (self._drop_link, self.win.do_close_request):
            with self.subTest(leave=leave.__name__):
                self._set_connected(True)
                self._start_all_timers()
                self.sent_frames.clear()
                leave()
                self.assertEqual(self.win._timers, {})
                _wait(450)
                self.assertEqual(self.sent_frames, [])
                for scale in (self.win.vol_scale, self.win.sonic_vol_scale, self.win._eq7_scales[0],
                              self.win.bass_scale, self.win.treble_scale):
                    self.win._updating_ui = True
                    scale.set_value(0)
                    self.win._updating_ui = False
                self._feed(build_frame(1, 12, 81, 1))

    def test_close_stops_the_verification_timer(self) -> None:
        self._start_ota()
        self._finish_transfer()
        self._drop_link()
        self.assertIsNotNone(self.win._ota_verify_timer)
        self.assertFalse(self.win.do_close_request())
        self.assertIsNone(self.win._ota_verify_timer)

    def test_new_ack_events_ignored_cleanly(self) -> None:
        self._set_connected(True)
        for frame in (
            build_frame(1, 1, 100, 3),
            build_frame(2, 1, 99, 2),
            build_frame(1, 2, 99, 1),
            build_frame(17, 3, 85, 4, 0, 1),
        ):
            self._feed(frame)

    def test_source_switch_locks_and_error_rereads_sys2(self) -> None:
        self._set_connected(True)
        self._feed(_make_source_frame(SOURCE_IDS["PHONO"]))
        self.sent_frames.clear()
        aura_btn = self.win._source_buttons["AURA"]
        aura_btn.set_active(True)
        self.assertTrue(self.win._source_switch.pending)
        self.assertFalse(self.win._src_flow.get_sensitive())
        self.assertFalse(self.win._compact_src_flow.get_sensitive())
        self.assertTrue(all(not b.get_sensitive() for b in self.win._remote_source_buttons))
        self.assertFalse(self.win.le_audio_row.get_sensitive())
        self.assertTrue(self.win.power_btn.get_sensitive())
        # ACK (7, 1, 98) does not unlock.
        self._feed(build_frame(7, 1, 98, *SOURCE_IDS["AURA"].to_bytes(4, "little")))
        self.assertTrue(self.win._source_switch.pending)
        self.assertFalse(self.win._src_flow.get_sensitive())
        # Source error unlocks, reverts to confirmed source, and rereads sys2.
        self.sent_frames.clear()
        self._feed(build_frame(7, 1, 66, 8))
        self.assertFalse(self.win._source_switch.pending)
        self.assertEqual(self.win._current_source, "PHONO")
        self.assertTrue(self.win._src_flow.get_sensitive())
        self.assertEqual(self.sent_frames, [cmd_get_system_value2()])

    def test_le_audio_ignores_ack_and_confirms_on_real_state(self) -> None:
        self._set_connected(True)
        self._feed(_make_source_frame(SOURCE_IDS["BLUETOOTH"]))
        self.sent_frames.clear()
        self.win.le_audio_row.set_active(True)
        self.assertTrue(self.win._le_audio_switch.pending)
        # ACK (7, 3, 97) does not clear pending.
        self._feed(build_frame(7, 3, 97, 2))
        self.assertTrue(self.win._le_audio_switch.pending)
        # Real state (7, 3, 81) clears pending.
        self._feed(build_frame(7, 3, 81, 2))
        self.assertFalse(self.win._le_audio_switch.pending)
        self.assertTrue(self.win.le_audio_row.get_active())

    def test_start_ota_cancels_pending_switches_on_failure_and_success(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            self._set_connected(True)
            self._feed(_make_source_frame(SOURCE_IDS["PHONO"]))
            self.win._source_buttons["AURA"].set_active(True)
            self.win._le_audio_switch.request(True)
            self.assertTrue(self.win._source_switch.pending)
            self.assertFalse(self.win._src_flow.get_sensitive())
            # Failure path
            bad = Path(td) / "TAV3000_V56_.bin"
            bad.write_bytes(b"\0" * 2000)
            self.sent_frames.clear()
            self.win._start_ota_transfer(bad, "0.0.56")
            self.assertFalse(self.win._source_switch.pending)
            self.assertFalse(self.win._le_audio_switch.pending)
            self.assertEqual(self.win._current_source, "PHONO")
            self.assertTrue(self.win._src_flow.get_sensitive())
            self.assertEqual(self.sent_frames, [cmd_get_system_value2()])
            # Success + cancel path
            good = Path(td) / "Philips_TAV3000_V56.bin"
            good.write_bytes(make_image())
            self.win._source_buttons["AURA"].set_active(True)
            self.assertTrue(self.win._source_switch.pending)
            self.win._start_ota_transfer(good, "0.0.56")
            self.assertFalse(self.win._source_switch.pending)
            self.assertFalse(self.win._le_audio_switch.pending)
            self.win.ota.cancel()
            _pump_events(30)
            self.assertTrue(self.win._src_flow.get_sensitive())

    def test_reset_preset_and_style_replace_pending_sound_changes(self) -> None:
        self._set_connected(True)
        self._feed(build_frame(1, 1, 83, 0x04, 0x10))
        cases = (
            (lambda: self.win._on_reset_tone_clicked(None), {"eq7"}, list(cmd_reset_bass_treble())),
            (lambda: self.win._on_reset_eq_clicked(None), {"bass", "treble"}, [cmd_reset_eq()]),
            (lambda: self.win._eq_buttons[0x02].emit("clicked"), set(),
             [cmd_set_eq_simple(0x02, eq_type=self.win._eq_type)]),
            (lambda: self.win._apply_selected_preset(self.win.preset_combo_row), set(), None),
        )
        for index, (action, kept, frames) in enumerate(cases):
            with self.subTest(case=index):
                self.win._updating_ui = True
                for scale in (self.win.bass_scale, self.win.treble_scale, self.win._eq7_scales[0]):
                    scale.set_value(0)
                self.win._updating_ui = False
                self._start_sound_timers()
                self.sent_frames.clear()
                action()
                self.assertEqual(set(self.win._timers), kept)
                if frames is not None:
                    self.assertEqual(self.sent_frames, frames)
                self.win._cancel_timers()

    def test_sound_changes_keep_the_auracast_stop_checks(self) -> None:
        self._set_connected(True)
        active = _make_auracast_tx_mode_frame(private=False, active=True)
        self._feed(active)
        self.win.aura_switch.set_active(False)
        self.win._on_reset_tone_clicked(None)
        self.win._on_reset_eq_clicked(None)
        self.win._eq_buttons[0x02].emit("clicked")
        self.win._apply_selected_preset(self.win.preset_combo_row)
        self.assertEqual(set(self.win._timers), {"auracast_read_2000", "auracast_read_9000"})
        self.sent_frames.clear()
        _wait(2100)
        self.assertEqual(self.sent_frames, [cmd_get_auracast_tx_mode()])
        self._feed(active)
        self.assertEqual(self.sent_frames[1:], [cmd_set_auracast_tx_start_stop(False)])

    def test_unknown_mute_state_keeps_the_displayed_one(self) -> None:
        self._set_connected(True)
        self.win._set_muted_ui(True)
        self.sent_frames.clear()
        with mock.patch.object(stevie_events, "decode_system_state", return_value={"mute": None}):
            self.win._apply_system_state()
        self.assertTrue(self.win._muted)
        self.assertTrue(self.win.mute_btn.get_active())
        self.assertTrue(self.win.compact_mute_btn.get_active())
        self.assertEqual(self.sent_frames, [])

    # ---------------- Fenêtre étroite, mode Mini, clavier ----------------

    def _icon_of(self, row: Gtk.ListBoxRow) -> Gtk.Widget:
        return row._box.get_first_child()  # type: ignore[attr-defined]

    def test_sidebar_starts_expanded_with_labels_and_icons(self) -> None:
        self.assertFalse(self.win._sidebar_compacted)
        self.assertTrue(self.win.sidebar_title.get_visible())
        for row in self.win._sidebar_rows.values():
            self.assertTrue(row._lbl.get_visible())
            self.assertTrue(self._icon_of(row).get_visible())

    def test_toggle_collapses_to_an_icon_rail(self) -> None:
        self.win.sidebar_toggle_btn.emit("clicked")
        _pump_events()
        self.assertTrue(self.win._sidebar_compacted)
        # Le volet ne disparaît pas : la liste reste visible et sélectionnable.
        self.assertTrue(self.win.sidebar_list.get_visible())
        for row in self.win._sidebar_rows.values():
            self.assertFalse(row._lbl.get_visible())  # libellés masqués
            self.assertTrue(self._icon_of(row).get_visible())  # mais icônes visibles
            self.assertEqual(row.get_tooltip_text(), row._title)  # infobulle de compensation
        self.win._select_section("sound")
        self.assertIs(self.win.sidebar_list.get_selected_row(), self.win._sidebar_rows["sound"])
        # Redéployer restaure les libellés.
        self.win.sidebar_toggle_btn.emit("clicked")
        _pump_events()
        self.assertFalse(self.win._sidebar_compacted)
        self.assertTrue(self.win._sidebar_rows["listen"]._lbl.get_visible())

    def test_f9_toggles_the_icon_rail(self) -> None:
        self.win._set_compact_mode(False)
        self.assertFalse(self.win._sidebar_compacted)
        self.assertTrue(self.win._on_key_pressed(None, Gdk.KEY_F9, 0, Gdk.ModifierType(0)))
        self.assertTrue(self.win._sidebar_compacted)
        self.assertTrue(self.win._on_key_pressed(None, Gdk.KEY_F9, 0, Gdk.ModifierType(0)))
        self.assertFalse(self.win._sidebar_compacted)

    def test_f9_is_ignored_in_mini_mode(self) -> None:
        self.win._set_compact_mode(True)
        self.assertFalse(self.win._on_key_pressed(None, Gdk.KEY_F9, 0, Gdk.ModifierType(0)))

    def test_all_controls_stay_accessible_in_the_icon_rail(self) -> None:
        self.win._set_sidebar_compacted(True, user=True)
        _pump_events()
        full = self.win.root_stack.get_child_by_name("full")
        # spinner : masqué au repos, mais toujours présent dans l'arbre.
        for widget in (self.win.spinner, self.win.status_dot):
            self.assertTrue(self._is_descendant(widget, full), widget)
        for widget in (
            self.win.connect_btn,
            self.win.sidebar_status_label,
            self.win.status_dot,
            self.win.refresh_btn,
            self.win.mini_btn,
            self.win.power_btn,
            self.win.menu_btn,
            self.win.sidebar_toggle_btn,
        ):
            self.assertTrue(widget.get_visible(), widget)

    def test_narrow_breakpoint_respects_the_manual_choice(self) -> None:
        win = self.win
        # Fenêtre large par défaut : volet déployé.
        self.assertFalse(win._sidebar_compacted)
        # Fenêtre étroite (apply) → rail, sans modifier le choix manuel ; large (unapply) → déployé.
        win._set_sidebar_compacted(True)
        self.assertTrue(win._sidebar_compacted)
        win._set_sidebar_compacted(win._user_sidebar_compacted)
        self.assertFalse(win._sidebar_compacted)
        # Choix manuel « rail » : il doit survivre à un passage étroit → large.
        win._set_sidebar_compacted(True, user=True)
        win._set_sidebar_compacted(True)
        win._set_sidebar_compacted(win._user_sidebar_compacted)
        self.assertTrue(win._sidebar_compacted)

    def test_pairing_modal_in_mini_mode(self) -> None:
        self._set_connected(True)
        self.win._set_compact_mode(True)
        self.sent_frames.clear()
        self._feed(build_frame(3, 3, 88, 2))
        # Le modal bloquant s'affiche aussi en mode Mini et verrouille les commandes.
        self.assertTrue(self.win._pairing_pending)
        self.assertIsNotNone(self.win._pairing_dialog)
        self.assertIn(cmd_connect_permit(), self.sent_frames)
        self._feed(build_frame(3, 3, 85, 1))
        self.assertFalse(self.win._pairing_pending)
        self.assertIsNone(self.win._pairing_dialog)

    def test_pairing_modal_locks_controls_and_shortcuts(self) -> None:
        self._set_connected(True)
        self._feed(build_frame(3, 3, 88, 2))
        self.assertTrue(self.win._pairing_pending)
        # Les commandes sont verrouillées pendant l'association.
        self.assertFalse(self.win.power_btn.get_sensitive())
        self.assertFalse(self.win.refresh_btn.get_sensitive())
        self.assertFalse(self.win._src_flow.is_sensitive())
        # Les raccourcis platine (espace, M, flèches, 1-4) sont ignorés.
        self.win.set_focus(None)
        self.sent_frames.clear()
        for key in (Gdk.KEY_space, Gdk.KEY_m, Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_1):
            self.win._on_key_pressed(None, key, 0, Gdk.ModifierType(0))
        self.assertEqual(self.sent_frames, [])

    def test_pairing_modal_resend_does_not_unlock(self) -> None:
        self._set_connected(True)
        self._feed(build_frame(3, 3, 88, 2))
        dialog = self.win._pairing_dialog
        self.sent_frames.clear()
        self.win._on_pairing_resend(None)
        self.assertEqual(self.sent_frames, [cmd_connect_permit()])
        # « Renvoyer la demande » ne ferme pas le modal : l'association reste en cours.
        self.assertTrue(self.win._pairing_pending)
        self.assertIs(self.win._pairing_dialog, dialog)

    def test_pairing_modal_disconnect_cancels(self) -> None:
        self._set_connected(True)
        self._feed(build_frame(3, 3, 88, 2))
        self.sent_frames.clear()
        self.win._on_pairing_disconnect(None)
        self.assertIn(cmd_connect_cancel(), self.sent_frames)
        self.assertFalse(self.win._pairing_pending)
        self.assertIsNone(self.win._pairing_dialog)
        self._fake_client.disconnect.assert_called()

    def test_pairing_modal_closes_on_disconnect(self) -> None:
        self._set_connected(True)
        self._feed(build_frame(3, 3, 88, 2))
        self.assertTrue(self.win._pairing_pending)
        self.win._handle_disconnected("Connexion Bluetooth perdue.")
        _pump_events(20)
        self.assertFalse(self.win._pairing_pending)
        self.assertIsNone(self.win._pairing_dialog)

    def test_shortcuts_ignore_modifiers_and_sidebar_arrows(self) -> None:
        self._set_connected(True)
        self.win._set_volume_ui(10)
        self.win.set_focus(None)
        self.sent_frames.clear()
        none = Gdk.ModifierType(0)
        for modifier in (Gdk.ModifierType.CONTROL_MASK, Gdk.ModifierType.ALT_MASK, Gdk.ModifierType.SUPER_MASK):
            for key in (Gdk.KEY_plus, Gdk.KEY_minus, Gdk.KEY_Up, Gdk.KEY_Down, Gdk.KEY_space):
                self.assertFalse(self.win._on_key_pressed(None, key, 0, modifier))
        for key in (Gdk.KEY_m, Gdk.KEY_1):
            self.assertFalse(self.win._on_key_pressed(None, key, 0, Gdk.ModifierType.ALT_MASK))
        self.win._sidebar_rows["device"].grab_focus()
        self.assertFalse(self.win._on_key_pressed(None, Gdk.KEY_Down, 0, none))
        self.assertFalse(self.win._on_key_pressed(None, Gdk.KEY_Up, 0, none))
        self.assertEqual(self.win._current_volume, 10)
        self.assertEqual(self.sent_frames, [])
        self.assertTrue(self.win._on_key_pressed(None, Gdk.KEY_plus, 0, Gdk.ModifierType.SHIFT_MASK))
        self.assertEqual(self.win._current_volume, 11)

    # ---------------- Apparence ----------------

    def test_power_button_and_curve_are_readable(self) -> None:
        for newer_css in ("var(", "color-mix("):  # absents de GTK 4.14
            self.assertNotIn(newer_css, stevie_common.APP_CSS)
        self._set_connected(True)
        self.win._select_section("remote")
        power = next(b for b in self._find_widgets(self.win, Gtk.Button) if b.has_css_class("remote-power-btn"))
        self.win.eq_curve.set_values([5] * 7)  # loin des repères « 0 » et « −5 »

        def curve() -> tuple[int, int]:
            surface = cairo.ImageSurface(cairo.FORMAT_ARGB32, 300, 64)
            self.win.eq_curve._on_draw(self.win.eq_curve, cairo.Context(surface), 300, 64)
            surface.flush()
            alpha, stride = bytes(surface.get_data())[3::4], surface.get_stride() // 4
            line = max(alpha[y * stride + 60] for y in range(45, 60))
            return max(alpha), line

        sm = Adw.StyleManager.get_default()
        scheme = sm.get_color_scheme()
        try:
            for wanted, card in ((Adw.ColorScheme.FORCE_LIGHT, "#ffffff"), (Adw.ColorScheme.FORCE_DARK, "#36363a")):
                sm.set_color_scheme(wanted)
                _wait(300)
                background = Gdk.RGBA()
                background.parse(card)
                self.assertGreaterEqual(_contrast(power.get_color(), background), 4.5)
                self._set_connected(True)
                strongest, line = curve()
                self.assertGreaterEqual(line, 20)
                self._set_connected(False)
                self.assertLess(curve()[0], strongest * 0.6)
                self._set_connected(True)
        finally:
            sm.set_color_scheme(scheme)
            _pump_events()

    def test_no_row_reads_its_text_as_markup(self) -> None:
        self._feed(_make_bt_out_list_frame(82, []))
        self._feed(_make_bt_out_list_frame(83, []))
        self._feed(_make_auracast_rx_list_frame([]))
        rows = self._find_widgets(self.win.root_stack, Adw.PreferencesRow)
        self.assertGreater(len(rows), 15)
        self.assertEqual([r.get_title() for r in rows if r.get_use_markup()], [])

    # ---------------- Mise à jour firmware ----------------

    def test_ota_inhibits_sleep_exactly_once_until_the_transfer_ends(self) -> None:
        def verified() -> None:
            self._finish_transfer()
            self._drop_link()
            self.assertEqual(uninhibit.call_count, 1)  # dès le début de la vérification
            self._set_connected(True)
            self._feed(_make_fw_short_version_frame("0.0.56"))
            self.assertEqual(self.win.ota.last_outcome, "success")

        def unverified() -> None:
            self._finish_transfer()
            self.win.ota.handle_event({"type": "fw_ota_complete_notify", "success": True, "code": 1})
            self.assertEqual(uninhibit.call_count, 1)
            self.win.ota.verification_unavailable("…")

        def failed() -> None:
            self._finish_transfer()
            self.win.ota.handle_event({"type": "fw_ota_complete_notify", "success": False, "code": 2})

        def closed() -> None:
            self.assertTrue(self.win.do_close_request())  # refusé pendant le transfert
            uninhibit.assert_not_called()
            self.win.ota.cancel()
            self.assertFalse(self.win.do_close_request())
            self.assertEqual(uninhibit.call_count, 1)  # avant même l'annonce du résultat

        flags = Gtk.ApplicationInhibitFlags.SUSPEND | Gtk.ApplicationInhibitFlags.LOGOUT
        for leave in (verified, unverified, failed, self._drop_link, lambda: self.win.ota.cancel(), closed):
            with (
                self.subTest(leave=getattr(leave, "__name__", "?")),
                mock.patch.object(self._app, "inhibit", return_value=7) as inhibit,
                mock.patch.object(self._app, "uninhibit") as uninhibit,
            ):
                self._start_ota()
                inhibit.assert_called_once_with(
                    self.win, flags, i18n._("A firmware update is in progress. Please wait or cancel it.")
                )
                uninhibit.assert_not_called()
                leave()
                _pump_events(60)
                self.assertFalse(self.win._ota_in_progress())
                inhibit.assert_called_once()
                uninhibit.assert_called_once_with(7)

    def test_ota_that_does_not_start_never_inhibits(self) -> None:
        self._set_connected(True)
        with mock.patch.object(self._app, "inhibit") as inhibit:
            self.win._start_ota_transfer(Path(self._tmpdir.name) / "absent_V56.bin", "0.0.56")
        inhibit.assert_not_called()
        self.assertFalse(self.win.ota.is_active)

    def test_no_second_ota_during_verification_and_notes_hidden_after_success(self) -> None:
        self._start_ota()
        self.win.fota_notes_row.set_visible(True)
        self._finish_transfer()
        self._drop_link()
        self._set_connected(True)
        self.assertTrue(self.win.ota.is_verifying)
        self.assertFalse(self.win.local_fw_btn.get_sensitive())
        self.assertFalse(self.win.fota_install_btn.get_sensitive())
        path = Path(self._tmpdir.name) / "Philips_TAV3000_V57.bin"
        path.write_bytes(make_image())
        self.win._last_fota_result = mock.Mock(download_url="https://example.invalid/V57.bin")
        with (
            mock.patch.object(self.win.ota, "start") as start,
            mock.patch.object(stevie_device.threading, "Thread") as thread,
            mock.patch.object(stevie_device.Adw.AlertDialog, "present") as present,
            mock.patch.object(self.win, "_toast") as toast,
        ):
            self.win._confirm_and_start_ota(path, target_version=None)
            self.win._start_ota_transfer(path, "0.0.57")
            self.win._on_fota_download_install_clicked(None)
        self.assertEqual(toast.call_count, 2)
        for used in (start, thread, present):
            used.assert_not_called()
        self.assertTrue(self.win.ota_box.get_visible())
        self._feed(_make_fw_short_version_frame("0.0.56"))
        _pump_events()
        self.assertFalse(self.win.fota_notes_row.get_visible())
        self.assertTrue(self.win.local_fw_btn.get_sensitive())
        self.assertTrue(self.win.fota_install_btn.get_sensitive())

    def test_check_and_download_buttons_stay_off_while_working(self) -> None:
        self._set_connected(True)
        with mock.patch.object(stevie_device.threading, "Thread") as thread:
            self.win._check_firmware("02:00:00:00:00:01", "0.0.55")
            self.win._check_firmware("02:00:00:00:00:01", "0.0.55")
            self.win._set_controls_sensitive(True)
            self.assertFalse(self.win.fw_check_btn.get_sensitive())
            self.win._on_fw_check_done(None, ValueError("x"))
            self.assertTrue(self.win.fw_check_btn.get_sensitive())
            self.assertEqual(thread.call_count, 1)

            self.win._last_fota_result = mock.Mock(download_url="https://example.invalid/V56.bin")
            self.win._on_fota_download_install_clicked(None)
            self.win._on_fota_download_install_clicked(None)
            self.win._set_controls_sensitive(True)
            self.assertFalse(self.win.fota_install_btn.get_sensitive())
            self.assertEqual(thread.call_count, 2)
            self.win._on_fota_download_done(None, None, ValueError("x"))
            self.assertTrue(self.win.fota_install_btn.get_sensitive())

    def test_oversized_file_is_refused_without_reading_it(self) -> None:
        self._set_connected(True)
        path = Path(self._tmpdir.name) / "Philips_TAV3000_V56.bin"
        with path.open("wb") as fh:
            fh.truncate(stevie_fota.MAX_FW_SIZE + 1)
        with (
            mock.patch.object(Path, "read_bytes", side_effect=AssertionError("lecture entière")),
            mock.patch.object(self.win, "_show_firmware_refused") as refused,
        ):
            self.win._confirm_and_start_ota(path, target_version=None)
        refused.assert_called_once()

    def test_firmware_file_filter_is_translated(self) -> None:
        self._set_connected(True)
        with (
            mock.patch.object(stevie_device.Gtk, "FileDialog") as dialog,
            mock.patch.object(stevie_device, "_", side_effect=lambda text: f"<{text}>"),
        ):
            self.win._on_choose_local_fw_clicked(None)
        filters = dialog.return_value.set_filters.call_args.args[0]
        self.assertEqual(filters.get_item(0).get_name(), "<Philips firmware> (*.bin, *.ufw)")

    def _start_ota(self, current: str = "0.0.55") -> None:
        """Démarre une mise à jour V56 sur une platine simulée, sans thread ni délai réel."""
        self.win.ota._use_threads = False
        self.win.ota._schedule = lambda _delay, _cb: lambda: None
        self.win._connected_mac = "AA:BB:CC:00:11:22"
        self._set_connected(True)
        self._feed(_make_fw_short_version_frame(current))
        path = Path(self._tmpdir.name) / "Philips_TAV3000_V56.bin"
        path.write_bytes(make_image())
        self.win._start_ota_transfer(path, "0.0.56")
        self.assertTrue(self.win.ota.is_active)
        _pump_events()

    def _finish_transfer(self) -> None:
        size = len(make_image())
        for ev in (
            {"type": "fw_update_size", "packet_size": 489},
            {"type": "fw_rbv", "rbv": 0},
            {"type": "fw_cur_ver_ack"},
            {"type": "fw_ota_start_resp", "packet_size": size, "offset": 0},
            {"type": "fw_ota_packet_resp", "packet_size": 0, "offset": size},
        ):
            self.assertTrue(self.win.ota.handle_event(ev))
        self.assertEqual(self.win.ota.state, "WAITING_REBOOT")
        _pump_events()

    def _drop_link(self) -> None:
        self._fake_client.is_connected = False
        self.win._handle_disconnected("Connexion Bluetooth perdue.")
        _pump_events(60)

    def _assert_disconnected_ui(self) -> None:
        self.assertEqual(self.win.conn_btn_label.get_label(), "Connecter")
        self.assertTrue(self.win.connect_btn.get_sensitive())
        self.assertTrue(self.win.compact_connect_btn.get_sensitive())
        self.assertFalse(self.win.local_fw_btn.get_sensitive())
        self.assertFalse(self.win.refresh_btn.get_sensitive())

    def test_second_ota_does_not_disturb_the_running_one(self) -> None:
        self._start_ota()
        self._fake_client.set_queue_paused.reset_mock()
        path = Path(self._tmpdir.name) / "autre_V57.bin"
        path.write_bytes(b"x")
        self.win._start_ota_transfer(path, "0.0.57")
        self.win._update_dl_progress_ui(99)
        with mock.patch.object(self.win, "_show_firmware_refused") as refused:
            self.win._on_fota_download_done(path, "0.0.57", None)
        refused.assert_not_called()
        self._fake_client.set_queue_paused.assert_not_called()
        self.assertTrue(self.win.ota.is_active)
        self.assertTrue(self.win.ota_box.get_visible())
        self.assertTrue(self.win.ota_cancel_btn.get_visible())
        self.assertNotEqual(self.win.ota_progress.get_text(), "99 %")
        self.win.ota.cancel()

    def test_ota_disconnect_during_transfer_leaves_consistent_ui(self) -> None:
        self._start_ota()
        self.assertFalse(self.win.connect_btn.get_sensitive())
        self.assertTrue(self.win.ota_cancel_btn.get_visible())
        self.assertTrue(self.win.do_close_request())
        self._drop_link()
        self.assertFalse(self.win.ota.is_active)
        self._assert_disconnected_ui()
        self.assertEqual(self.win.info_mac_row.get_subtitle(), "Non connecté")
        self.assertIn("interrompue", self.win.ota_status_label.get_label())
        self.assertFalse(self.win.ota_cancel_btn.get_visible())
        self._fake_client.set_queue_paused.assert_called_with(False)

    def test_ota_reboot_reconnects_and_checks_version(self) -> None:
        for reported, outcome in (("0.0.56", "success"), ("0.0.55", "failure")):
            with self.subTest(reported=reported):
                self._start_ota()
                self._finish_transfer()
                self.assertFalse(self.win.ota_cancel_btn.get_visible())
                self._drop_link()
                # Rien n'est annoncé avant la relecture de la version
                self.assertTrue(self.win.ota.is_verifying)
                self.assertIsNone(self.win.ota.last_outcome)
                self._assert_disconnected_ui()
                with mock.patch.object(self.win, "_start_connect_flow") as reconnect:
                    self.assertTrue(self.win._on_ota_verify_tick())
                    reconnect.assert_called_once_with()
                self._set_connected(True)
                self._feed(_make_fw_short_version_frame(reported))
                self.assertEqual(self.win.ota.last_outcome, outcome)
                self.assertIsNone(self.win._ota_verify_timer)
                self.assertEqual(self.win.conn_btn_label.get_label(), "Déconnecter")
                self.assertTrue(self.win.local_fw_btn.get_sensitive())
                self.assertFalse(self.win.do_close_request())

    def test_ota_never_reconnected_is_unverified_without_dialogs(self) -> None:
        self._start_ota()
        self._finish_transfer()
        self._drop_link()
        with (
            mock.patch.object(self.win, "_start_connect_flow") as reconnect,
            mock.patch.object(stevie_device.Adw.AlertDialog, "present") as present,
        ):
            for _ in range(stevie_device.OTA_VERIFY_MAX_ATTEMPTS):
                self.assertTrue(self.win._on_ota_verify_tick())
                self.win._show_pairing_help_dialog()
                ConnectionMixin._show_pairing_help_dialog(self.win)  # sans dépendre de l'ordre des mixins
            GLib.source_remove(self.win._ota_verify_timer)
            self.assertFalse(self.win._on_ota_verify_tick())
            self.assertEqual(reconnect.call_count, stevie_device.OTA_VERIFY_MAX_ATTEMPTS)
            present.assert_not_called()
        _pump_events()
        self.assertEqual(self.win.ota.last_outcome, "unverified")
        self.assertIn("Impossible de vérifier", self.win.ota_status_label.get_label())
        self._assert_disconnected_ui()

    def test_ota_confirmed_without_link_loss_asks_version(self) -> None:
        self._start_ota()
        self._finish_transfer()
        self.win.ota.handle_event({"type": "fw_ota_complete_notify", "success": True, "code": 1})
        _pump_events()
        self.assertTrue(self.win.ota.is_verifying)
        self.sent_frames.clear()
        for _ in range(stevie_device.OTA_VERIFY_STILL_LINKED_TICKS - 1):
            self.win._on_ota_verify_tick()
        self.assertEqual(self.sent_frames, [])
        self.win._on_ota_verify_tick()
        self.assertEqual(self.sent_frames, [cmd_get_fw_version()])
        self._feed(_make_fw_short_version_frame("0.0.56"))
        self.assertEqual(self.win.ota.last_outcome, "success")

    def test_manual_disconnect_during_verification_does_not_leave_ui_busy(self) -> None:
        self._start_ota()
        self._finish_transfer()
        self.win.ota.handle_event({"type": "fw_ota_complete_notify", "success": True, "code": 1})
        _pump_events()
        self.win._set_busy(True, "Déconnexion…")
        self._drop_link()
        self.assertFalse(self.win._busy)
        self._assert_disconnected_ui()

    def test_ota_refuses_bad_or_unversioned_file_before_confirmation(self) -> None:
        self._set_connected(True)
        td = Path(self._tmpdir.name)
        (td / "Philips_TAV5000_V56.bin").write_bytes(make_image(model=b"The Stevie Pro-LE"))
        (td / "firmware.bin").write_bytes(make_image())
        (td / "Philips_TAV3000_V56.bin").write_bytes(make_image())
        for name, heading in (
            ("Philips_TAV5000_V56.bin", "Firmware refusé"),
            ("firmware.bin", "Firmware refusé"),
            ("Philips_TAV3000_V56.bin", "Installer cette mise à jour du firmware ?"),
        ):
            with self.subTest(name=name), mock.patch.object(stevie_device.Adw, "AlertDialog") as dialog:
                self.win._confirm_and_start_ota(td / name, target_version=None)
                self.assertEqual(dialog.call_args.kwargs["heading"], heading)
                dialog.return_value.present.assert_called_once_with(self.win)
        self.assertFalse(self.win.ota.is_active)


class LanguageUiTest(StevieWindowCase):
    language = "en"

    def _texts(self, root: Gtk.Widget) -> set[str]:
        found = {label.get_text() for label in self._find_widgets(root, Gtk.Label)}
        return found | {w.get_tooltip_text() for w in self._find_widgets(root, Gtk.Widget) if w.get_tooltip_text()}

    def test_english_interface_has_no_french(self) -> None:
        self.assertEqual(self.win.get_title(), "Stevie Control")
        self.assertEqual(self.win.content_title.get_title(), "Listen")
        self.assertEqual(self.win.sidebar_status_label.get_label(), "Not connected")
        self.assertEqual(self.win._source_buttons["PHONO"].get_label(), "Phono (Vinyl)")
        self._set_connected(True)
        self._feed(build_frame(7, 4, 85, 2, 0, 4, 0))
        self.assertEqual(self.win.sonic_status_label.get_label(), "Playing: Sound masking")
        self.assertEqual(self.win.sonic_vol_label.get_label(), "50%")
        native = set(i18n.LANGUAGES.values())
        accented = {t for t in self._texts(self.win) - native if re.search("[à-ÿÀ-Ý«»]", t)}
        self.assertEqual(accented, set())

    def test_language_choice_is_saved_and_applies_after_restart(self) -> None:
        self.win._open_language_dialog()  # le combo est créé dans le dialogue du menu
        row = self.win.language_row
        names = [row.get_model().get_string(i) for i in range(row.get_model().get_n_items())]
        self.assertEqual(names, ["Automatic (system)", *i18n.LANGUAGES.values()])
        self.assertEqual(row.get_selected(), 0)
        with mock.patch.object(self.win, "_toast") as toast:
            row.set_selected(names.index("Deutsch"))
        toast.assert_called_once()
        self.assertEqual(ConfigStore(path=self._cfg_path).language, "de")
        self.assertEqual(self.win.content_title.get_title(), "Listen")  # rien ne change avant le redémarrage
        self.win.get_visible_dialog().force_close()

        with mock.patch.object(i18n, "setup", wraps=i18n.setup) as setup:
            again = stevie_app.StevieWindow(self._app, auto_connect=False)
        setup.assert_called_with("de")
        again._open_language_dialog()
        self.assertEqual(again.language_row.get_selected(), names.index("Deutsch"))
        again.destroy()

    def test_menu_language_and_about(self) -> None:
        # Le menu hamburger expose les actions de fenêtre « langue » et « à propos ».
        language = self.win.lookup_action("language")
        about_action = self.win.lookup_action("about")
        self.assertIsNotNone(language)
        self.assertIsNotNone(about_action)

        language.activate(None)
        _pump_events(20)
        dlg = self.win.get_visible_dialog()
        self.assertIsNotNone(dlg)
        self.assertEqual(self.win.language_row.get_model().get_n_items(), 1 + len(i18n.LANGUAGES))
        dlg.force_close()

        about_action.activate(None)
        _pump_events(20)
        about = self.win.get_visible_dialog()
        self.assertIsInstance(about, Adw.AboutDialog)
        self.assertEqual(about.get_application_name(), "Stevie Control")
        self.assertEqual(about.get_license_type(), Gtk.License.GPL_3_0)
        self.assertIn("independent project", about.get_comments())
        self.assertIn("Unofficial app", about.get_comments())
        about.force_close()

    def test_device_page_has_no_app_group(self) -> None:
        # La page Platine reste dédiée à la platine : plus de groupe « App » ni de combo de langue.
        texts = self._texts(self.win.section_stack.get_child_by_name("device"))
        self.assertNotIn("Automatic (system)", texts)
        self.assertFalse(any("not made, approved or supported by Philips" in t for t in texts))

    def test_mini_button_is_in_the_content_header(self) -> None:
        self.assertIs(self._enclosing_header(self.win.mini_btn), self.win.content_header)

    def test_action_buttons_are_in_the_content_header(self) -> None:
        for button in (self.win.refresh_btn, self.win.mini_btn, self.win.power_btn, self.win.menu_btn):
            self.assertIs(self._enclosing_header(button), self.win.content_header, button)

    def test_connection_controls_stay_outside_the_sidebar_pane(self) -> None:
        win = self.win
        full = win.root_stack.get_child_by_name("full")
        for widget in (win.connect_btn, win.sidebar_status_label, win.status_dot, win.spinner):
            self.assertTrue(self._is_descendant(widget, full), widget)
            self.assertFalse(self._is_descendant(widget, win.sidebar_pane), widget)
        # Replier le volet en rail ne doit pas rendre le bouton Connecter inaccessible.
        win._set_sidebar_compacted(True, user=True)
        _pump_events()
        self.assertTrue(win.connect_btn.get_visible())
        self.assertTrue(win.sidebar_status_label.get_visible())

    def test_window_buttons_are_split_between_the_two_headers(self) -> None:
        # Le volet porte les boutons de fenêtre « start », le contenu les « end » : pas de doublon.
        win = self.win
        self.assertFalse(win.content_header.get_show_start_title_buttons())
        self.assertTrue(win.content_header.get_show_end_title_buttons())

    def test_status_dot_and_spinner_reflect_connection_state(self) -> None:
        win = self.win
        # Déconnecté, au repos : voyant « off » visible, pas de spinner.
        self.assertIn("status-dot-off", win.status_dot.get_css_classes())
        self.assertNotIn("status-dot-on", win.status_dot.get_css_classes())
        self.assertFalse(win.spinner.get_visible())
        self.assertTrue(win.status_dot.get_visible())
        # Occupé : le spinner remplace le voyant.
        win._set_busy(True, "Connexion…")
        self.assertTrue(win.spinner.get_visible())
        self.assertFalse(win.status_dot.get_visible())
        # Connecté, au repos : voyant « on » visible, spinner arrêté.
        self._set_connected(True)
        win._set_busy(False)
        self.assertFalse(win.spinner.get_visible())
        self.assertTrue(win.status_dot.get_visible())
        self.assertIn("status-dot-on", win.status_dot.get_css_classes())

    def test_firmware_warning_is_not_a_permanent_row(self) -> None:
        # L'avertissement n'est plus affiché en permanence sur la page Platine.
        self.assertFalse(hasattr(self.win, "fw_warning_row"))
        texts = self._texts(self.win.section_stack.get_child_by_name("device"))
        self.assertNotIn(stevie_fota.FIRMWARE_WARNING, texts)

    def test_firmware_online_check_consent(self) -> None:
        self.win._connected_mac = "02:00:00:00:00:01"
        self.win._fw_short_version = "0.0.55"
        with mock.patch.object(self.win, "_check_firmware") as check:
            for answer, calls in (("cancel", 0), ("continue", 1)):
                self.win.fw_check_btn.emit("clicked")
                dialog = self.win.get_visible_dialog()
                self.assertEqual(dialog.get_body(), stevie_fota.FIRMWARE_CHECK_NOTICE)
                self.assertEqual(dialog.get_close_response(), "cancel")
                dialog.emit("response", answer)
                dialog.force_close()
                _pump_events()
                self.assertEqual(check.call_count, calls)
            self.win.fw_check_btn.emit("clicked")  # accord valable pour la session
            self.assertEqual(check.call_count, 2)

    def test_install_needs_the_checkbox(self) -> None:
        self._set_connected(True)
        path = Path(self._tmpdir.name) / "Philips_TAV3000_V56.bin"
        path.write_bytes(make_image())
        self.win._confirm_and_start_ota(path, target_version=None)
        dialog = self.win.get_visible_dialog()
        self.assertIn(stevie_fota.FIRMWARE_WARNING, dialog.get_body())
        accept = dialog.get_extra_child()
        self.assertEqual(accept.get_child().get_label(), stevie_fota.FIRMWARE_CONFIRM)
        self.assertFalse(accept.get_active())
        self.assertFalse(dialog.get_response_enabled("flash"))
        self.assertEqual(dialog.get_default_response(), "cancel")
        with mock.patch.object(self.win, "_start_ota_transfer") as start:
            dialog.emit("response", "flash")
            start.assert_not_called()
            accept.set_active(True)
            self.assertTrue(dialog.get_response_enabled("flash"))
            dialog.emit("response", "flash")
            start.assert_called_once()
        dialog.force_close()
        _pump_events()


class FirmwareHiddenUiTest(StevieWindowCase):
    firmware_enabled = False

    def test_firmware_card_is_absent_but_versions_stay(self) -> None:
        self.assertIsNone(self.win.fw_group)
        self.assertFalse(hasattr(self.win, "fw_check_btn"))
        self._set_connected(True)
        self._feed(_make_fw_short_version_frame("0.0.55"))
        self.assertEqual(self.win.info_fw_short_row.get_subtitle(), "00.00.55")
        self.win._start_ota_transfer(Path("absent.bin"), "0.0.56")
        self.assertFalse(self.win.ota.is_active)


class LongLanguageUiTest(StevieWindowCase):
    """Textes 40 % plus longs : ni fenêtre élargie, ni texte coupé sans infobulle."""

    language = "en"
    pseudo = "long"

    def test_every_page_fits_the_narrowest_window(self) -> None:
        self._set_connected(True)
        self._feed(build_frame(7, 4, 85, 2, 0, 4, 0))
        self._feed(_make_bt_out_list_frame(82, [(b"\x02\x00\x00\x00\x00\x01", "Casque")], cur_bt_no=1))
        self._feed(_make_auracast_rx_list_frame([(1, "Gare", True), (2, "Salon", False)], cur_index=1))
        pages = {s: self.win.section_stack.get_child_by_name(s) for s in self.win._sidebar_rows}
        widths = {s: page.measure(Gtk.Orientation.HORIZONTAL, -1)[0] for s, page in pages.items()}
        widths["mini"] = self.win.root_stack.get_child_by_name("compact").measure(Gtk.Orientation.HORIZONTAL, -1)[0]
        self.assertLessEqual(max(v for k, v in widths.items() if k != "mini"), 400, widths)
        self.assertLessEqual(widths["mini"], 380, widths)
        for button in self._find_widgets(self.win.section_stack, Gtk.Button):
            if button.get_label() and button.get_can_shrink():
                self.assertTrue(button.get_has_tooltip() or button.get_tooltip_text(), button.get_label())


    def test_sonic_timer_buttons_fill_their_line(self) -> None:
        self.assertNotIsInstance(self.win.sonic_timer_row, Adw.ActionRow)  # boutons sous le titre
        for sonic_type in (4, 1):
            self._feed(build_frame(7, 4, 85, 2, 0, sonic_type, 0))
            self.assertTrue(all(button.get_hexpand() for _, button in self.win._sonic_timer_buttons))

    def test_eq_preset_selection_synced_across_views(self) -> None:
        self._set_connected(True)
        # Ensure at least two presets exist
        self.win.preset_name_entry.set_text("TestSyncA")
        self.win._on_save_preset_clicked(None)
        self.win.preset_name_entry.set_text("TestSyncB")
        self.win._on_save_preset_clicked(None)
        idx_a = self.win._preset_names.index("TestSyncA")
        idx_b = self.win._preset_names.index("TestSyncB")
        # Selecting in Listen updates Sound & EQ and Mini
        self.win.quick_preset_row.set_selected(idx_a)
        _pump_events()
        self.assertEqual(self.win.preset_combo_row.get_selected(), idx_a)
        self.assertEqual(self.win.compact_preset_row.get_selected(), idx_a)
        # Applying from Mini updates Listen and Sound & EQ
        self.win.compact_preset_row.set_selected(idx_b)
        self.win._apply_selected_preset(self.win.compact_preset_row)
        _pump_events()
        self.assertEqual(self.win.quick_preset_row.get_selected(), idx_b)
        self.assertEqual(self.win.preset_combo_row.get_selected(), idx_b)

    def test_volume_stale_echo_ignored_during_debounce_and_settle(self) -> None:
        self._set_connected(True)
        self.win._set_volume_ui(5)
        self.sent_frames.clear()
        self.win.vol_scale.set_value(10)
        self.win.vol_scale.set_value(12)
        # During debounce: stale echo (5) is ignored on both direct event and sys2
        self._feed(build_frame(1, 2, 34, 0, 0, 5))
        self._feed(_make_sys2(volume=5))
        self.assertEqual(self.win._current_volume, 12)
        self.assertEqual(int(round(self.win.vol_scale.get_value())), 12)
        # Commit fires after debounce (80 ms) -> settle window (500 ms) active
        _wait(130)
        self.assertEqual(self.sent_frames, [cmd_set_volume(12)])
        self._feed(build_frame(1, 2, 34, 0, 0, 5))
        self.assertEqual(self.win._current_volume, 12)
        # Matching echo is accepted immediately
        self._feed(build_frame(1, 2, 34, 0, 0, 12))
        self.assertEqual(self.win._current_volume, 12)

    def test_speakers_gating_toggle_jack_and_keep_muted(self) -> None:
        self._set_connected(True)
        # Hidden on older firmware
        self._feed(_make_fw_short_version_frame("0.0.56"))
        self.assertFalse(self.win.speakers_group.get_visible())
        self.assertNotIn(cmd_get_speakers_status(), self.sent_frames)
        # Visible on 00.00.57, queries status once, defaults ON with keep-muted insensitive
        self.sent_frames.clear()
        self._feed(_make_fw_short_version_frame("0.0.57"))
        self.assertTrue(self.win.speakers_group.get_visible())
        self.assertEqual(self.sent_frames.count(cmd_get_speakers_status()), 1)
        self.assertTrue(self.win.speakers_row.get_active())
        self.assertFalse(self.win.speakers_keep_row.get_sensitive())
        # Status 0b000 leaves speakers ON
        self._feed(build_frame(5, 1, 0x52, 0, 0, 0))
        self.assertTrue(self.win.speakers_row.get_active())
        self.assertTrue(self.win.speakers_row.get_sensitive())
        self.assertFalse(self.win.speakers_keep_row.get_sensitive())
        # Toggle OFF sends command and enables keep-muted
        self.sent_frames.clear()
        self.win.speakers_row.set_active(False)
        self.assertEqual(self.sent_frames, [cmd_set_speakers(False)])
        self.assertTrue(self.win.speakers_keep_row.get_sensitive())
        # Headphone inserted disables switch & shows note without forgetting _speakers_on
        self.win._speakers_on = True
        self._feed(build_frame(5, 1, 0x52, 0, 0, 0b001))
        self.assertFalse(self.win.speakers_row.get_active())
        self.assertFalse(self.win.speakers_row.get_sensitive())
        self.assertFalse(self.win.speakers_keep_row.get_sensitive())
        self.assertEqual(self.win.speakers_row.get_subtitle(), i18n._("Headphones connected"))
        # Removing headphone restores prior _speakers_on (True)
        self._feed(build_frame(5, 1, 0x52, 0, 0, 0b000))
        self.assertTrue(self.win.speakers_row.get_active())
        self.assertTrue(self.win.speakers_row.get_sensitive())
        # Keep-muted re-mutes on source change
        self.win.speakers_row.set_active(False)
        self.win.speakers_keep_row.set_active(True)
        self.sent_frames.clear()
        self.win._standby = False
        self.win._current_source = "PHONO"
        self._feed(_make_sys2(volume=1, mute=2, source="BLUETOOTH"))
        _wait(450)
        self.assertIn(cmd_set_speakers(False), self.sent_frames)
        # Disconnecting resets speaker state
        self.win._handle_disconnected("Bye")
        self.assertTrue(self.win._speakers_on)
        self.assertFalse(self.win._speakers_jack)
        self.assertFalse(self.win._speakers_queried)


class RightToLeftUiTest(StevieWindowCase):
    language = "en"
    pseudo = "rtl"

    def test_layout_is_mirrored_except_controls(self) -> None:
        rtl, ltr = Gtk.TextDirection.RTL, Gtk.TextDirection.LTR
        self.assertEqual(self.win.sidebar_list.get_direction(), rtl)
        self.assertEqual(self.win.aura_mode_row.get_direction(), rtl)
        for widget in (
            self.win.vol_scale,
            self.win.compact_vol_scale,
            self.win.vol_value_label,
            self.win.bass_scale,
            self.win.sonic_vol_scale,
            self.win._eq7_scales[0],
            self.win.play_btn,
            self.win.remote_play_btn,
        ):
            self.assertEqual(widget.get_direction(), ltr)


if __name__ == "__main__":
    unittest.main(verbosity=2)
