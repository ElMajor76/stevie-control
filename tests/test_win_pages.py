"""Tests des pages Windows (Qt offscreen, contrôleur réel, transport factice)."""

from __future__ import annotations

import os
import sys
import tempfile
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
    from PySide6.QtCore import QPoint, Qt
    from PySide6.QtGui import QFont, QFontInfo
    from PySide6.QtTest import QTest
    from PySide6.QtWidgets import QAbstractButton, QApplication, QPushButton, QVBoxLayout, QWidget
    from qfluentwidgets import Theme, setTheme
except ImportError:
    raise unittest.SkipTest("PySide6 et qfluentwidgets ne sont installés que sous Windows")

from test_win_reseau import setUpModule, tearDownModule  # noqa: E402, F401

from philips_stevie import fota, protocol as p
from philips_stevie.config import ConfigStore
from philips_stevie.win import widgets as w
from philips_stevie.win.compact import CompactView
from philips_stevie.win.controller import Controller
from philips_stevie.win.pages import broadcast as bc
from philips_stevie.win.pages.broadcast import BroadcastPage
from philips_stevie.win.pages.listen import ListenPage
from philips_stevie.win.pages.remote import LONG_PRESS_MS, RemotePage
from philips_stevie.win.pages.sonic import SonicPage
from philips_stevie.win.pages.sound import SoundPage

LEFT = Qt.MouseButton.LeftButton
PERSO = [8, 7, 6, 5, 9, 10, 4]
PLAT = [6] * 7


class FakeClient:
    """Transport factice : mémorise les trames, ne parle à aucun appareil."""

    def __init__(self) -> None:
        self.frames: list[bytes] = []
        self.is_connected = False
        self.mtu = 517
        self.on_packet = self.on_disconnect = self.on_write_error = None

    def connect(self, last_mac=None, on_connected=None, on_error=None, on_status=None) -> None:
        self.is_connected = True
        on_connected("The Stevie-LE", "00:11:22:33:44:55")

    def disconnect(self, on_done=None) -> None:
        self.is_connected = False
        if on_done:
            on_done()

    def enqueue_write(self, frame: bytes) -> None:
        self.frames.append(frame)

    def write(self, frame: bytes) -> None:
        raise AssertionError("écriture directe inattendue")

    def set_queue_paused(self, _paused: bool) -> None:
        pass

    def close(self) -> None:
        self.is_connected = False

    def drop(self) -> None:
        self.is_connected = False
        self.on_disconnect()


def sys2_event(bands=PERSO, target=0x80, volume=10, source="PHONO", muted=False) -> dict:
    raw = bytearray(256)
    raw[18:20] = bytes([0xFF, 0x10])
    b = list(bands)
    raw[20:24] = bytes([b[0] | b[1] << 4, b[2] | b[3] << 4, b[4] | b[5] << 4, b[6]])
    raw[24:26] = bytes([target & 0xFF, 0x10])
    raw[26], raw[28], raw[30] = 32, volume, 1 if muted else 2
    raw[40], raw[42] = 6, 6
    listed = 8 | 64 | 65536 | 262144
    current = p.SOURCE_IDS[source].to_bytes(4, "little")
    raw[100:102] = (listed & 0xFFFF).to_bytes(2, "little")
    raw[102:104] = current[:2]
    raw[114:116] = (listed >> 16).to_bytes(2, "little")
    raw[116:118] = current[2:]
    return {"type": "sys2", "raw": bytes(raw)}


def low(bands) -> dict:
    return {"type": "eq_7band_low", "values": list(bands[:4])}


def high(bands) -> dict:
    return {"type": "eq_7band_high", "values": list(bands[4:])}


class PagesCase(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.app = QApplication.instance() or QApplication([])

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.config_path = Path(self._tmp.name) / "config.json"
        # Jamais la reprise de transfert de l'utilisateur.
        patcher = mock.patch.object(fota, "RESUME_STATE_PATH", Path(self._tmp.name) / "ota_resume.json")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.windows: list[QWidget] = []
        self.toasts: list[str] = []
        self.make_controller()

    def tearDown(self) -> None:
        self.ctl.shutdown()
        for win in self.windows:
            win.close()
            win.deleteLater()
        self.app.processEvents()
        setTheme(Theme.LIGHT)
        self._tmp.cleanup()

    def make_controller(self) -> None:
        self.client = FakeClient()
        self.ctl = Controller(ConfigStore(self.config_path), client=self.client)
        w.EqAB.of(self.ctl)  # comme dans l'application : créé avant toute connexion
        self.ctl.toast.connect(lambda msg, _level: self.toasts.append(msg))

    @property
    def frames(self) -> list[bytes]:
        return self.client.frames

    def connect(self, first: dict | None = None) -> None:
        self.ctl.start_connection()
        self.app.processEvents()
        self.assertTrue(self.ctl.connected)
        self.ev(first or sys2_event())
        self.frames.clear()
        self.toasts.clear()

    def ev(self, *events: dict) -> None:
        for event in events:
            self.ctl.handle_event(event)

    def show(self, cls, size=(540, 430)):
        page = cls(self.ctl)
        host = QWidget()
        host.resize(*size)
        box = QVBoxLayout(host)
        box.setContentsMargins(0, 0, 0, 0)
        box.addWidget(page)
        host.show()
        host.activateWindow()
        self.windows.append(host)
        self.app.processEvents()
        return page

    def click(self, widget) -> None:
        self.assertTrue(widget.isEnabled(), "commande grisée")
        QTest.mouseClick(widget, LEFT)

    def sent(self, ms: int = 0) -> list[bytes]:
        QTest.qWait(ms)
        out = list(self.frames)
        self.frames.clear()
        return out

    def wait_for(self, condition, ms: int = 2000) -> None:
        end = time.monotonic() + ms / 1000
        while not condition() and time.monotonic() < end:
            QTest.qWait(10)
        self.assertTrue(condition())

    @staticmethod
    def key(name: str, long: bool = False) -> bytes:
        return p.cmd_remote_key(p.REMOTE_KEYS[name], long_press=long)


class CommonTests(PagesCase):
    ALL = (ListenPage, SoundPage, SonicPage, BroadcastPage, RemotePage, CompactView)

    def test_device_updates_never_send_commands(self) -> None:
        pages = [self.show(cls) for cls in self.ALL]
        self.connect()
        dev = p.BtOutDeviceEntry(b"\x01" * 6, "01:01:01:01:01:01", "Casque", True)
        flux = p.AuracastBroadcastEntry(1, "Gare", True, False, False)
        self.ev(
            sys2_event(PLAT, 0x02, 20, "BLUETOOTH", True),
            {"type": "volume", "volume": 7},
            {"type": "mute", "muted": False},
            {"type": "source", "name": "AURA"},
            {"type": "eq_target", "eq_bit": 0x10, "eq_type": 1},
            low(PERSO), high(PERSO),
            {"type": "bass", "db": 3}, {"type": "treble", "db": -4},
            {"type": "grey_bass", "mask": 0x10}, {"type": "grey_treble", "mask": 0x10},
            {"type": "playback_state", "playing": True, "code": 1},
            {"type": "sonic_play", "sonic_type": 4, "playing": True, "code": 2},
            {"type": "sonic_timer", "sonic_type": 4, "timer_val": 64},
            {"type": "sonic_volume", "sonic_type": 4, "volume": 73},
            {"type": "bt_out_ctrl", "enabled": True, "code": 2},
            {"type": "bt_out_paired", "devices": [dev]},
            {"type": "bt_out_discovered", "devices": [dev]},
            {"type": "le_audio", "enabled": True},
            {"type": "auracast_tx_mode", "active": True, "private": True},
            {"type": "auracast_tx_passwd", "password": "abcd"},
            {"type": "auracast_rx_current", "status": 4, "name": "Gare", "index": 1},
            {"type": "auracast_rx_list", "broadcasts": [flux]},
        )
        self.assertEqual(self.sent(500), [])
        listen, sound, sonic, cast, remote, mini = pages
        for bar in (listen.volume, mini.volume):
            self.assertEqual(bar.slider.value(), 7)
            self.assertEqual(bar.value_label.text(), "7 / 32")
        self.assertEqual(listen.sources.current, "AURA")
        self.assertEqual([s.value() for s in sound.band_sliders], w.bands_to_db(PERSO))
        self.assertEqual((sound.bass.slider.value(), sound.treble.slider.value()), (3, -4))
        self.assertFalse(sound.bass.isEnabled() or sound.treble.isEnabled())
        self.assertEqual((sonic.selected, sonic.volume.value(), sonic.timers.current), (4, 73, 64))
        self.assertEqual(sonic.status_label.full_text(), "En cours : Masquage sonore")
        self.assertTrue(cast.bt_switch.isChecked() and cast.tx_switch.isChecked() and cast.le_switch.isChecked())
        self.assertEqual(cast.tx_password.text(), "abcd")
        self.assertEqual(cast.rx_current.subtitle.full_text(), "Gare")
        self.assertTrue(remote.keys["AURACAST"].is_highlighted())

    def test_controls_follow_connection(self) -> None:
        pages = [self.show(cls) for cls in self.ALL]
        listen, sound, sonic, cast, remote, mini = pages
        groups = [
            listen.sources, listen.volume, listen.transport, listen.presets, sound.styles, sound.presets,
            sound.tone_group, sound.eq_group, sonic.main_card, sonic.volume_card, cast.rx_card, cast.tx_card,
            cast.bt_card, cast.bt_found_card, cast.le_card, remote.card, mini.sources, mini.volume, mini.power_btn,
        ]
        self.assertFalse(any(g.isEnabled() for g in groups))
        self.assertTrue(cast.tabs.isEnabled() and mini.connect_btn.isEnabled())
        self.connect()
        self.assertTrue(all(g.isEnabled() for g in groups))
        self.client.drop()
        self.app.processEvents()
        self.assertFalse(any(g.isEnabled() for g in groups))

    def test_pages_fit_without_scrolling(self) -> None:
        self.connect()
        for cls in (ListenPage, SoundPage, SonicPage, RemotePage):
            page = self.show(cls)
            self.assertEqual(page.scroll.verticalScrollBar().maximum(), 0, cls.__name__)
        cast = self.show(BroadcastPage)
        for tab, _label in bc.BROADCAST_TABS:
            cast.show_tab(tab)
            self.app.processEvents()
            self.assertEqual(cast.stack.currentWidget().verticalScrollBar().maximum(), 0, tab)
        mini = self.show(CompactView, (380, 228))
        self.assertEqual(mini.scroll.verticalScrollBar().maximum(), 0)

    def test_small_window_scrolls_without_clipping(self) -> None:
        self.connect()
        for cls in (ListenPage, SoundPage, SonicPage, RemotePage):
            page = self.show(cls, (360, 220))
            area = page.scroll
            self.assertGreater(area.verticalScrollBar().maximum(), 0, cls.__name__)
            self.assertLessEqual(area.widget().width(), area.viewport().width(), cls.__name__)

    def test_buttons_have_accessible_names(self) -> None:
        self.connect()
        for cls in self.ALL:
            page = self.show(cls)
            for btn in page.findChildren(QAbstractButton):
                if btn.isVisibleTo(page) and not btn.text() and type(btn).__name__ != "LineEditButton":
                    self.assertTrue(btn.accessibleName(), f"{cls.__name__}: {type(btn).__name__}")

    def test_tab_order_follows_layout(self) -> None:
        self.connect()
        dev = p.BtOutDeviceEntry(b"\x01" * 6, "01:01:01:01:01:01", "Casque", False)
        for cls in self.ALL:
            page = self.show(cls)
            if cls is BroadcastPage:
                page.show_tab("bt_out")
                self.ev({"type": "bt_out_paired", "devices": [dev]})
            self.app.processEvents()
            expected = [x for x in w.focus_chain(page) if x.isVisible() and x.isEnabled()]
            expected[0].setFocus()
            seen = [self.app.focusWidget()]
            for _ in expected[1:]:
                page.focusNextChild()
                seen.append(self.app.focusWidget())
            self.assertEqual(seen, expected, cls.__name__)
            if cls is BroadcastPage:
                rows = [page.bt_refresh_btn, page.bt_paired.rows[0].action, page.bt_paired.rows[0].forget, page.bt_scan_btn]
                self.assertEqual([x for x in seen if x in rows], rows)
            if cls is ListenPage:
                self.assertIs(seen[0], page.sources.buttons["PHONO"])

    def test_theme_change_while_running(self) -> None:
        self.connect()
        pages = [self.show(cls) for cls in self.ALL]
        before = [page.grab().toImage() for page in pages]
        setTheme(Theme.DARK)
        self.app.processEvents()
        for page, old in zip(pages, before):
            self.assertNotEqual(page.grab().toImage(), old, type(page).__name__)
        self.assertEqual(self.sent(), [])

    def test_font_given_in_points(self) -> None:
        button = w.TextButton("Un texte plutôt long")
        self.addCleanup(button.deleteLater)
        font = QFont(button.font())
        font.setPointSize(12)
        self.assertEqual(font.pixelSize(), -1)
        button.setFont(font)
        self.assertEqual(button._size, QFontInfo(font).pixelSize())
        self.assertGreater(button.font().pixelSize(), 0)
        self.assertGreater(button.text_width(), 60)

    def test_tooltip_not_created_yet(self) -> None:
        button = QPushButton("essai")
        self.addCleanup(button.deleteLater)
        tip = w.PlainToolTipFilter(button, 500)
        tip.isEnter = True  # survol commencé alors que le bouton était désactivé
        tip.showToolTip()
        self.assertIsNone(tip._tooltip)

    def test_resume_file_is_isolated(self) -> None:
        self.assertEqual(self.ctl.ota._resume.path.parent, self.config_path.parent)

    def test_assets_in_bundle(self) -> None:
        self.assertTrue(w.asset_path("auracast-symbolic.svg").is_file())
        sys._MEIPASS = self._tmp.name
        try:
            self.assertEqual(w.asset_path("x.svg"), Path(self._tmp.name) / "assets" / "x.svg")
        finally:
            del sys._MEIPASS


class ListenTests(PagesCase):
    def test_source_mute_playback(self) -> None:
        self.connect()
        page = self.show(ListenPage)
        self.click(page.sources.buttons["PHONO"])
        self.assertEqual(self.sent(), [])
        self.assertTrue(page.sources.buttons["PHONO"].isChecked())
        self.click(page.sources.buttons["BLUETOOTH"])
        self.assertEqual(self.sent(), [p.cmd_set_source(p.SOURCE_IDS["BLUETOOTH"])])
        self.click(page.volume.mute_btn)
        self.assertEqual(self.sent(), [p.cmd_set_mute(True)])
        self.assertEqual(page.volume.mute_btn.toolTip(), "Rétablir le son (M)")
        self.click(page.prev_btn)
        self.click(page.next_btn)
        self.assertEqual(self.sent(), [p.cmd_playback_ctrl(8), p.cmd_playback_ctrl(4)])
        self.click(page.play_btn)
        self.assertEqual(self.sent(350), [p.cmd_playback_ctrl(16), p.cmd_get_playback_ctrl()])

    def test_volume_is_debounced_and_shared(self) -> None:
        self.connect()
        page, mini = self.show(ListenPage), self.show(CompactView, (380, 228))
        for _ in range(3):
            self.click(page.volume.plus_btn)
        self.assertEqual(mini.volume.slider.value(), 13)
        self.assertEqual(self.sent(150), [p.cmd_set_volume(13)])

    def test_drag_is_not_moved_by_device(self) -> None:
        self.connect()
        slider = self.show(ListenPage).volume.slider
        y = slider.height() // 2
        QTest.mousePress(slider, LEFT, pos=QPoint(int(slider._center()), y))
        self.assertEqual(slider.value(), 10)  # saisir le curseur ne change rien
        QTest.mouseMove(slider, QPoint(int(slider._pos_for(20 / 32)), y))
        self.assertEqual(slider.value(), 20)
        self.assertEqual(self.sent(120), [p.cmd_set_volume(20)])
        self.ev({"type": "volume", "volume": 12})  # écho tardif pendant la fenêtre de 500 ms : ignoré
        self.assertEqual(self.ctl.state.volume, 20)
        self.assertEqual(slider.value(), 20)
        self.assertEqual(self.sent(), [])
        # Une fois la fenêtre expirée pendant le glissement, le curseur ne bouge toujours pas...
        self.ctl._volume_settle_until = 0.0
        self.ev({"type": "volume", "volume": 12})
        self.assertEqual(slider.value(), 20)
        QTest.mouseRelease(slider, LEFT, pos=QPoint(int(slider._pos_for(20 / 32)), y))
        self.wait_for(lambda: slider.value() == 12)  # ...puis l'état réel est affiché au relâchement
        self.assertEqual(self.sent(120), [])

    def test_wheel_needs_focus(self) -> None:
        slider = w.FluentSlider(Qt.Orientation.Horizontal, 0, 10, "x")
        self.assertEqual(slider.focusPolicy(), Qt.FocusPolicy.StrongFocus)
        slider.deleteLater()

    def test_play_icon_follows_device(self) -> None:
        self.connect()
        page, remote = self.show(ListenPage), self.show(RemotePage)
        self.ev({"type": "playback_state", "playing": True, "code": 1})
        self.assertEqual(page.play_btn.accessibleName(), "Pause")
        self.assertIs(remote.keys["PLAY_PAUSE"]._icon, w.FluentIcon.PAUSE_BOLD)


class SoundTests(PagesCase):
    CUSTOM = p.cmd_set_eq_simple(0x80, eq_type=1)

    def test_style_tone_and_bands(self) -> None:
        self.connect()
        page = self.show(SoundPage)
        self.click(page.styles.buttons[0x02])
        self.assertEqual(self.sent(), [p.cmd_set_eq_simple(0x02, eq_type=1)])
        page.bass.slider.setValue(3)
        self.assertEqual(self.sent(130), [p.cmd_set_bass(9)])
        slider = page.band_sliders[0]
        slider.setValue(-5)
        self.assertEqual(self.sent(160), [self.CUSTOM, *p.cmd_set_eq_7band([1, *PERSO[1:]])])
        self.assertLess(slider._pos_for(1.0), slider._pos_for(0.0))  # +5 dB en haut

    def test_grey_masks(self) -> None:
        self.connect()
        page = self.show(SoundPage)
        self.ev({"type": "grey_bass", "mask": 0x02}, {"type": "eq_target", "eq_bit": 0x02, "eq_type": 1})
        self.assertFalse(page.bass.isEnabled())
        self.assertTrue(page.treble.isEnabled())
        self.ev({"type": "eq_target", "eq_bit": 0x80, "eq_type": 1})
        self.assertTrue(page.bass.isEnabled())

    def test_ab_restores_exact_curve_and_style(self) -> None:
        self.connect(sys2_event(PERSO, 0x02))
        page = self.show(SoundPage)
        self.click(page.ab_btn)
        self.assertEqual(self.sent(), [self.CUSTOM, *p.cmd_set_eq_7band(PLAT)])
        self.assertFalse(page.band_sliders[0].isEnabled() or page.reset_eq_btn.isEnabled())
        # Échos dans le désordre, y compris l'ancienne courbe.
        self.ev(low(PERSO), low(PLAT), high(PLAT), sys2_event(PLAT, 0x80))
        self.assertEqual(self.sent(), [])
        self.assertTrue(page.ab_btn.isChecked())
        self.click(page.ab_btn)
        self.assertEqual(
            self.sent(), [*p.cmd_set_eq_7band(PERSO), p.cmd_set_eq_simple(0x02, eq_type=1)]
        )
        self.assertIn(w.EQ_BACKUP_KEY, self.ctl.config.data)  # gardée jusqu'à confirmation
        self.ev(low(PERSO), high(PERSO))
        self.assertNotIn(w.EQ_BACKUP_KEY, self.ctl.config.data)
        self.assertEqual([s.value() for s in page.band_sliders], w.bands_to_db(PERSO))

    def test_ab_fast_toggles_with_late_echoes(self) -> None:
        self.connect()
        page = self.show(SoundPage)
        page._on_ab_clicked()
        page._on_ab_clicked()
        self.ev(low(PLAT), high(PLAT))  # échos tardifs du plat : l'état redevient plat un instant
        page._on_ab_clicked()
        self.ev(low(PERSO), high(PERSO), low(PLAT), high(PLAT))
        self.sent()
        page._on_ab_clicked()
        self.assertEqual(self.sent(), p.cmd_set_eq_7band(PERSO))

    def test_band_edit_after_late_echo_keeps_curve(self) -> None:
        self.connect()
        page = self.show(SoundPage)
        page._on_ab_clicked()
        page._on_ab_clicked()
        self.ev(low(PLAT), high(PLAT))
        self.sent()
        page.band_sliders[6].setValue(5)
        self.assertEqual(self.sent(160), p.cmd_set_eq_7band([*PERSO[:6], 11]))

    def test_ab_never_saves_flat_as_personal(self) -> None:
        self.connect()
        page = self.show(SoundPage)
        self.click(page.ab_btn)
        self.ev(low(PLAT), high(PLAT))
        page._save_preset("Test")
        self.assertEqual(self.ctl.config.get_eq_presets()["Test"]["bands"], w.bands_to_db(PERSO))

    def test_ab_survives_disconnection(self) -> None:
        self.connect()
        page = self.show(SoundPage)
        self.click(page.ab_btn)
        self.client.drop()
        self.app.processEvents()
        self.assertFalse(page.eq_group.isEnabled())
        self.connect(sys2_event(PLAT))
        self.assertEqual(self.sent(50), [])  # rien n'est renvoyé d'office
        self.assertTrue(page.ab_btn.isChecked())
        self.click(page.ab_btn)
        self.assertEqual(self.sent(), p.cmd_set_eq_7band(PERSO))

    def test_ab_lost_return_is_offered_again(self) -> None:
        self.connect()
        page = self.show(SoundPage)
        self.click(page.ab_btn)
        self.click(page.ab_btn)
        self.client.drop()  # retour envoyé mais jamais confirmé
        self.app.processEvents()
        self.connect(sys2_event([8, 7, 6, 5, 6, 6, 6]))
        self.assertEqual(page.ab_btn.text(), "Retrouver ma courbe")
        self.assertTrue(page.band_sliders[0].isEnabled())
        self.click(page.ab_btn)
        self.assertEqual(self.sent(), p.cmd_set_eq_7band(PERSO))

    def test_ab_survives_restart(self) -> None:
        self.connect()
        self.click(self.show(SoundPage).ab_btn)
        self.ctl.shutdown()
        self.make_controller()
        page = self.show(SoundPage)
        self.connect(sys2_event(PLAT))
        self.assertTrue(page.ab_btn.isChecked())
        self.click(page.ab_btn)
        self.assertEqual(self.sent(), p.cmd_set_eq_7band(PERSO))

    def test_ab_style_and_preset_leave_flat(self) -> None:
        self.connect()
        page, mini = self.show(SoundPage), self.show(CompactView, (380, 228))
        self.click(page.ab_btn)
        self.sent()
        self.click(page.styles.buttons[0x08])
        self.assertEqual(self.sent(), [*p.cmd_set_eq_7band(PERSO), p.cmd_set_eq_simple(0x08, eq_type=1)])
        self.ev(low(PERSO), high(PERSO))
        self.click(page.ab_btn)
        mini.presets.combo.setCurrentIndex(3)
        self.click(mini.presets.apply_btn)
        self.assertFalse(page.ab.locked)
        self.assertNotIn(w.EQ_BACKUP_KEY, self.ctl.config.data)
        self.assertEqual(self.toasts[-1], "Profil appliqué : Rock")

    def test_ab_waits_for_known_curve(self) -> None:
        page = self.show(SoundPage)
        self.ctl.start_connection()
        self.app.processEvents()
        self.assertFalse(page.ab_btn.isEnabled())
        self.ev(low(PERSO))
        self.assertFalse(page.ab_btn.isEnabled())
        self.ev(high(PERSO))
        self.assertTrue(page.ab_btn.isEnabled())

    def test_preset_save_delete_and_special_names(self) -> None:
        self.connect()
        page, listen = self.show(SoundPage), self.show(ListenPage)
        self.click(page.add_btn)
        view = page.save_flyout.view
        view.save_btn.click()
        self.assertEqual(self.toasts[-1], "Saisissez un nom pour le profil.")
        view.name_edit.setText("  Rock & <b>Roll</b> ")
        view.save_btn.click()
        name = "Rock & <b>Roll</b>"
        self.assertIsNone(page.save_flyout)
        self.assertEqual(page.presets.combo.current_name(), name)
        self.assertEqual(page.presets.combo.text().replace("&&", "&"), name)
        self.assertIn(name, [i.userData for i in listen.presets.combo.items])
        self.click(page.presets.apply_btn)
        self.assertEqual(len(self.sent()), 5)
        self.click(page.del_btn)
        self.assertNotIn(name, self.ctl.config.get_eq_presets())
        self.assertNotIn(name, [i.userData for i in listen.presets.combo.items])


class SonicTests(PagesCase):
    def test_modes_timers_volume_play(self) -> None:
        self.connect()
        page = self.show(SonicPage)
        self.click(page.modes.buttons[4])
        self.assertEqual(self.sent(), [])
        self.assertEqual([lbl for _, lbl in page.timers._options], ["30 min", "1 h", "1 h 30"])
        self.click(page.timers.buttons[256])
        self.assertEqual(self.sent(), [p.cmd_set_sonic_timer(4, 256)])
        self.click(page.level_btns[4])
        self.assertEqual(self.sent(150), [p.cmd_set_sonic_volume(4, 80)])
        self.click(page.start_btn)
        self.assertEqual(
            self.sent(),
            [p.cmd_set_sonic_timer(4, 256), p.cmd_set_sonic_volume(4, 80), p.cmd_set_sonic_play(4, True)],
        )
        self.ev({"type": "sonic_play", "sonic_type": 4, "playing": True, "code": 2})
        self.click(page.stop_btn)
        self.assertEqual(self.sent(), [p.cmd_set_sonic_play(t, False) for t in (1, 2, 4)])
        self.assertEqual(page.status_label.full_text(), "Arrêté")

    def test_volume_goes_to_the_right_mode(self) -> None:
        self.connect()
        page = self.show(SonicPage)
        page.volume.setValue(30)
        self.click(page.modes.buttons[2])
        self.assertEqual(self.sent(150), [p.cmd_set_sonic_volume(1, 30)])
        self.assertEqual(page.volume.value(), 50)


class BroadcastTests(PagesCase):
    def setUp(self) -> None:
        super().setUp()
        self.connect()
        self.page = self.show(BroadcastPage)

    def answer(self, accept: bool) -> None:
        dialog = self.page.dialog
        QTest.qWait(230)
        (dialog.yesButton if accept else dialog.cancelButton).click()
        self.wait_for(lambda: self.page.dialog is not dialog)

    def toggle(self, switch) -> None:
        QTest.mouseClick(switch.indicator, LEFT)

    def test_rx_scan_and_follow_ups(self) -> None:
        page = self.page
        self.click(page.rx_scan_btn)
        self.assertEqual(self.sent(), [p.cmd_auracast_rx_scan()])
        self.assertEqual(page.rx_current.subtitle.full_text(), "Recherche Auracast™ lancée…")
        self.ev({"type": "auracast_rx_scan_status", "status": 2})
        self.assertEqual(page.rx_current.subtitle.full_text(), "Recherche Auracast™ en cours…")
        self.ev({"type": "auracast_rx_scan_status", "status": 8})
        self.assertEqual(self.sent(), [p.cmd_auracast_rx_list()])
        self.ev({"type": "auracast_rx_scan_status", "status": 4})
        self.assertEqual(page.rx_current.subtitle.full_text(), "Aucun flux trouvé")
        self.click(page.rx_refresh_btn)
        self.assertEqual(self.sent(), [p.cmd_auracast_rx_cur_name(), p.cmd_auracast_rx_list()])

    def test_rx_names_are_plain_and_bounded(self) -> None:
        evil = "<img src=x>\n<b>" + "A" * 200
        self.ev({"type": "auracast_rx_list", "broadcasts": [p.AuracastBroadcastEntry(3, evil, False, False, False)]})
        row = self.page.rx_list.rows[0]
        self.assertEqual(row.title.textFormat(), Qt.TextFormat.PlainText)
        self.assertLessEqual(len(row.title.full_text()), w.NAME_MAX)
        self.assertNotIn("\n", row.title.full_text())
        self.click(row.action)
        self.assertEqual(self.sent(), [p.cmd_auracast_rx_select(3, evil)])  # nom exact renvoyé

    def test_rx_password_dialogs(self) -> None:
        entry = p.AuracastBroadcastEntry(2, "<i>Salon</i>", True, False, False)
        self.ev({"type": "auracast_rx_list", "broadcasts": [entry]})
        self.click(self.page.rx_list.rows[0].action)
        dialog = self.page.dialog
        self.assertEqual(dialog.body_label.textFormat(), Qt.TextFormat.PlainText)
        self.assertIn("« <i>Salon</i> » est protégé", dialog.body_label.text())
        self.assertFalse(dialog.yesButton.isEnabled())
        QTest.qWait(230)
        QTest.keyClicks(dialog.password, "faux")
        QTest.keyClick(dialog.password, Qt.Key.Key_Return)
        self.wait_for(lambda: self.page.dialog is None)
        self.assertEqual(self.sent(), [p.cmd_auracast_rx_select(2, entry.name, "faux")])
        self.ev({"type": "auracast_rx_select", "status": 1})
        self.assertIn("Mot de passe incorrect", self.page.dialog.body_label.text())
        self.answer(False)
        self.assertEqual(self.sent(), [])
        self.ev({"type": "auracast_rx_select", "status": 4})
        self.assertEqual(self.sent(), [p.cmd_auracast_rx_cur_name()])
        self.ev({"type": "auracast_rx_select", "status": 1})  # plus de demande en cours
        self.assertIsNone(self.page.dialog)

    def test_disconnection_closes_dialog(self) -> None:
        entry = p.AuracastBroadcastEntry(2, "Salon", True, False, False)
        self.ev({"type": "auracast_rx_list", "broadcasts": [entry]})
        self.click(self.page.rx_list.rows[0].action)
        self.client.drop()
        self.wait_for(lambda: self.page.dialog is None)

    def test_tx_conflict_and_stop_reread(self) -> None:
        page = self.page
        page.show_tab("aura_tx")
        self.ev({"type": "bt_out_ctrl", "enabled": True, "code": 2})
        self.toggle(page.tx_switch)
        self.assertIn("BT Out", page.dialog.body_label.text())
        self.ev({"type": "volume", "volume": 5})
        self.assertTrue(page.tx_switch.isChecked())
        self.answer(False)
        self.assertFalse(page.tx_switch.isChecked())
        self.assertEqual(self.sent(), [])
        self.toggle(page.tx_switch)
        self.answer(True)
        self.assertEqual(self.sent(), [p.cmd_set_bt_out_ctrl(False), p.cmd_set_auracast_tx_start_stop(True)])
        self.assertTrue(page.tx_switch.isChecked())
        self.assertFalse(page.tx_mode_row.isEnabled() or page.tx_password_row.isEnabled())
        old, bc.TX_STOP_REREAD_MS = bc.TX_STOP_REREAD_MS, (30, 60)
        self.addCleanup(setattr, bc, "TX_STOP_REREAD_MS", old)
        self.assertEqual(old, (2000, 9000))
        self.toggle(page.tx_switch)
        get_mode = p.cmd_get_auracast_tx_mode()
        self.assertEqual(self.sent(150), [p.cmd_set_auracast_tx_start_stop(False), get_mode, get_mode])
        self.assertTrue(page.tx_mode_row.isEnabled())

    def test_tx_stop_lost_during_start_is_sent_once_more(self) -> None:
        stop = p.cmd_set_auracast_tx_start_stop(False)
        self.page._set_tx(True)
        self.page._set_tx(False)
        self.sent()
        self.ev({"type": "auracast_tx_mode", "active": True, "private": False})
        self.assertIn(stop, self.sent())
        self.assertFalse(self.page.tx_switch.isChecked())
        self.ev({"type": "auracast_tx_mode", "active": True, "private": False})
        self.assertNotIn(stop, self.sent())  # pas de boucle : l'état réel est affiché
        self.assertTrue(self.page.tx_switch.isChecked())

    def test_tx_conflict_when_source_is_auracast(self) -> None:
        self.ev({"type": "source", "name": "AURA"})
        self.page.show_tab("aura_tx")
        self.toggle(self.page.tx_switch)
        self.assertIn("source actuelle est Auracast™", self.page.dialog.body_label.text())
        self.answer(True)
        self.assertEqual(self.sent(), [p.cmd_set_auracast_tx_start_stop(True)])

    def test_tx_mode_and_password(self) -> None:
        page = self.page
        page.show_tab("aura_tx")
        self.click(page.tx_mode.buttons[True])
        self.assertEqual(self.sent(), [p.cmd_set_auracast_tx_mode(True)])
        QTest.keyClicks(page.tx_password, "abc")
        self.click(page.tx_password_btn)
        self.assertEqual(self.sent(), [])
        self.assertEqual(self.toasts[-1], "Le mot de passe doit contenir entre 4 et 16 caractères.")
        self.ev({"type": "auracast_tx_passwd", "password": "ancien"})
        self.assertEqual(page.tx_password.text(), "abc")  # saisie en cours préservée
        QTest.keyClicks(page.tx_password, "d")
        self.click(page.tx_password_btn)
        self.assertEqual(self.sent(), [p.cmd_set_auracast_tx_passwd("abcd")])
        self.ev({"type": "auracast_tx_passwd_ack", "code": 1})
        self.assertEqual(self.toasts[-1], "Mot de passe Auracast™ enregistré.")

    def test_bt_out(self) -> None:
        page = self.page
        page.show_tab("bt_out")
        self.toggle(page.bt_switch)
        self.assertEqual(self.sent(500), [p.cmd_set_bt_out_ctrl(True), p.cmd_get_bt_out_paired()])
        a = p.BtOutDeviceEntry(b"\x01" * 6, "01:01:01:01:01:01", "Casque", True)
        b = p.BtOutDeviceEntry(b"\x02" * 6, "02:02:02:02:02:02", "Enceinte", False)
        self.ev({"type": "bt_out_paired", "devices": [a, b]}, {"type": "bt_out_discovered", "devices": [b]})
        first, second = page.bt_paired.rows
        self.assertIn("Connecté", first.subtitle.full_text())
        self.click(first.action)
        self.click(second.action)
        self.click(second.forget)
        self.click(page.bt_found.rows[0].action)
        self.click(page.bt_scan_btn)
        self.assertEqual(
            self.sent(),
            [
                p.cmd_bt_out_disconnect(a.mac), p.cmd_bt_out_connect(b.mac), p.cmd_bt_out_unpair(b.mac),
                p.cmd_bt_out_connect(b.mac), p.cmd_get_bt_out_discover(),
            ],
        )
        for kind in ("bt_out_conn_status", "bt_out_disconnect", "bt_out_unpair"):
            self.ev({"type": kind, "status": 1})
        self.assertEqual(self.sent(), [p.cmd_get_bt_out_paired()] * 3)

    def test_le_audio_conditions(self) -> None:
        page = self.page
        page.show_tab("le_audio")
        self.assertFalse(page.le_row.isEnabled())
        self.ev({"type": "source", "name": "BLUETOOTH"})
        self.assertTrue(page.le_row.isEnabled())
        self.toggle(page.le_switch)
        self.assertEqual(self.sent(), [p.cmd_set_le_audio(True)])
        self.ev({"type": "auracast_tx_mode", "active": True, "private": False})
        self.assertFalse(page.le_row.isEnabled())


class RemoteTests(PagesCase):
    def setUp(self) -> None:
        super().setUp()
        self.connect()
        self.page = self.show(RemotePage)

    def test_every_key_sends_its_frame(self) -> None:
        self.assertEqual(set(self.page.keys), set(p.REMOTE_KEYS))
        for name, btn in self.page.keys.items():
            self.click(btn)
            self.assertEqual(self.sent(), [self.key(name)], name)
            if name in self.page.SOURCE_KEYS:
                self.ev({"type": "source", "name": self.page.SOURCE_KEYS[name]})

    def test_source_keys_locked_while_switching_and_power_stays_enabled(self) -> None:
        self.click(self.page.keys["AURACAST"])
        self.assertTrue(self.ctl.source_switching)
        for key in self.page.SOURCE_KEYS:
            self.assertFalse(self.page.keys[key].isEnabled(), key)
        self.assertTrue(self.page.keys["POWER"].isEnabled())
        self.ev({"type": "source_ack", "name": "AURA"})
        self.assertFalse(self.page.keys["PHONO"].isEnabled())
        self.ev({"type": "source", "name": "AURA"})
        for key in self.page.SOURCE_KEYS:
            self.assertTrue(self.page.keys[key].isEnabled(), key)

    def test_long_press_on_bluetooth(self) -> None:
        btn = self.page.keys["BT"]
        QTest.mousePress(btn, LEFT)
        QTest.qWait(LONG_PRESS_MS + 150)
        self.assertEqual(self.sent(), [self.key("BT", True)])
        self.assertEqual(self.toasts, ["Mode association Bluetooth demandé"])
        QTest.mouseRelease(btn, LEFT)
        self.assertEqual(self.sent(), [])
        self.click(btn)
        self.assertEqual(self.sent(), [self.key("BT")])

    def test_long_press_leaving_and_coming_back(self) -> None:
        btn = self.page.keys["BT"]
        QTest.mousePress(btn, LEFT)
        QTest.qWait(LONG_PRESS_MS + 100)
        QTest.mouseMove(btn, QPoint(-30, -30))
        QTest.mouseMove(btn, QPoint(20, 20))
        QTest.mouseRelease(btn, LEFT, pos=QPoint(20, 20))
        self.assertEqual(self.sent(LONG_PRESS_MS + 100), [self.key("BT", True)])

    def test_leaving_before_delay_sends_nothing(self) -> None:
        btn = self.page.keys["BT"]
        QTest.mousePress(btn, LEFT)
        QTest.mouseMove(btn, QPoint(-30, -30))
        QTest.qWait(LONG_PRESS_MS + 100)
        QTest.mouseRelease(btn, LEFT, pos=QPoint(-30, -30))
        self.assertEqual(self.sent(), [])

    def test_disconnection_cancels_long_press(self) -> None:
        btn = self.page.keys["BT"]
        QTest.mousePress(btn, LEFT)
        self.client.drop()
        self.assertEqual(self.sent(LONG_PRESS_MS + 100), [])
        self.assertNotIn("Mode association Bluetooth demandé", self.toasts)

    def test_highlights(self) -> None:
        keys = self.page.keys
        for source, key in (("PHONO", "PHONO"), ("BLUETOOTH", "BT"), ("AUDIO_IN", "AUDIO_IN"), ("AURA", "AURACAST")):
            self.ev({"type": "source", "name": source})
            self.assertEqual([k for k, b in keys.items() if b.is_highlighted()], [key])
        self.ev({"type": "mute", "muted": True})
        self.assertTrue(keys["MUTE"].is_highlighted())


class CompactTests(PagesCase):
    def test_header(self) -> None:
        page = self.show(CompactView, (380, 228))
        out = []
        page.exit_requested.connect(lambda: out.append(1))
        self.click(page.exit_btn)
        self.assertEqual(out, [1])
        self.assertEqual(page.subtitle.text(), "Non connecté")
        self.click(page.connect_btn)
        self.app.processEvents()
        self.assertTrue(self.ctl.connected)
        self.assertEqual(page.connect_btn.accessibleName(), "Déconnecter")
        self.ev(sys2_event(source="AUDIO_IN"))
        self.assertEqual(page.subtitle.text(), "Audio-In (3,5 mm)")
        self.frames.clear()
        self.click(page.power_btn)
        self.assertEqual(self.sent(), [self.key("POWER")])
        self.click(page.connect_btn)
        self.wait_for(lambda: self.ctl.connection == "disconnected")
        self.assertFalse(page.power_btn.isEnabled())


class SpeakersDeviceTests(PagesCase):
    def test_speakers_card_gating_jack_and_toggle(self) -> None:
        from philips_stevie.win.pages.device import DevicePage

        self.connect()
        page = self.show(DevicePage)
        self.ev({"type": "fw_short_version", "version": "00.00.56"})
        self.assertFalse(page.speakers_wrap.isVisible())
        self.ev({"type": "fw_short_version", "version": "00.00.57"})
        self.assertTrue(page.speakers_wrap.isVisible())
        self.assertTrue(page.speakers_switch.isChecked())
        self.assertFalse(page.speakers_keep_switch.isEnabled())
        self.ev({"type": "speakers_status", "action": 0, "flags": 1, "jack_inserted": True, "on_applied": False, "off_applied": False})
        self.assertFalse(page.speakers_switch.isChecked())
        self.assertFalse(page.speakers_switch.isEnabled())
        self.assertEqual(page.speakers_row.subtitle.text(), "Casque branché")
        self.ev({"type": "speakers_status", "action": 0, "flags": 0, "jack_inserted": False, "on_applied": False, "off_applied": False})
        self.assertTrue(page.speakers_switch.isChecked())
        self.assertTrue(page.speakers_switch.isEnabled())


if __name__ == "__main__":
    unittest.main()
