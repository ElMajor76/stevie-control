"""Tests de la fenêtre Windows et de la section Platine (ignorés sans PySide6 ni qfluentwidgets)."""

from __future__ import annotations

import logging
import os
import subprocess
import sys
import time
import unittest
from pathlib import Path
from unittest import mock

os.environ["STEVIE_LANG"] = "fr"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_win_reseau import setUpModule, tearDownModule  # noqa: E402, F401
from test_win_controller import MAC, ControllerCase, make_image, packet, pump  # noqa: E402

try:
    import qfluentwidgets  # noqa: F401
except ImportError:
    raise unittest.SkipTest("qfluentwidgets n'est pas installé") from None

from PySide6.QtCore import QEvent, Qt, QTimer  # noqa: E402
from PySide6.QtGui import QColor, QKeyEvent  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QApplication, QCheckBox, QLineEdit, QPushButton  # noqa: E402

from philips_stevie import config, fota, i18n, protocol as p  # noqa: E402
from philips_stevie.fota import FotaCheckResult  # noqa: E402
from philips_stevie.i18n import _  # noqa: E402
from philips_stevie.win import app as win_app, widgets as w  # noqa: E402
from philips_stevie.win.ble import DeviceNotFoundError  # noqa: E402
from philips_stevie.win.pages import device as device_mod  # noqa: E402
from philips_stevie.win.pages.remote import LONG_PRESS_MS  # noqa: E402

CTRL = Qt.KeyboardModifier.ControlModifier


class WindowCase(ControllerCase):
    def setUp(self) -> None:
        super().setUp()
        self.win = win_app.MainWindow(self.ctl)
        self.win.show()
        self.win.activateWindow()
        pump()
        self.addCleanup(self._destroy)

    def _destroy(self) -> None:
        self.app.removeEventFilter(self.win)
        self.win.hide()
        self.win.deleteLater()
        pump()

    def key(self, key: Qt.Key, mods=Qt.KeyboardModifier.NoModifier) -> None:
        QTest.keyClick(QApplication.focusWidget() or self.win, key, mods)
        pump()

    def wait(self, condition, seconds: float = 5.0) -> None:
        end = time.monotonic() + seconds
        while not condition() and time.monotonic() < end:
            pump()
        self.assertTrue(condition())


class ShellTest(WindowCase):
    def test_connection_indicators(self) -> None:
        win = self.win
        self.assertTrue(win.connect_btn.isVisible())
        self.assertFalse(win.power_btn.isEnabled())
        QTest.mouseClick(win.connect_btn, Qt.MouseButton.LeftButton)
        self.assertEqual(self.ctl.connection, "connecting")
        self.assertTrue(win.spinner.isVisible())
        self.assertEqual(win.disconnect_btn.text(), "Annuler")
        self.client.connects[-1]["on_status"]("Recherche de la platine…")
        pump()
        self.assertEqual(win.status_label.full_text(), "Recherche de la platine…")
        self.client.accept()
        self.assertEqual(win.disconnect_btn.text(), "Déconnecter")
        self.assertTrue(win.dot.on)
        self.assertFalse(win.spinner.isVisible())
        self.assertTrue(win.power_btn.isEnabled())
        self.client.receive(packet(7, 1, 34, 8))
        self.assertEqual(win.subtitle_label.text(), "The Stevie-LE • Bluetooth")
        self.client.lose_link()
        self.assertFalse(win.dot.on)
        self.assertFalse(win.refresh_btn.isEnabled())
        self.assertEqual(win.subtitle_label.text(), "Non connecté")

    def test_sections_and_compact_mode(self) -> None:
        for digit, (name, title, *_others) in enumerate(win_app.SECTIONS, start=1):
            self.key(Qt.Key(Qt.Key.Key_0 + digit), CTRL)
            self.assertIs(self.win.section_stack.currentWidget(), self.win.pages[name])
            self.assertEqual(self.win.title_label.text(), _(title))
        self.win.resize(900, 610)
        pump()
        self.key(Qt.Key.Key_M, CTRL)
        self.assertIs(self.win.root_stack.currentWidget(), self.win.compact_view)
        self.assertEqual(self.win.size(), win_app.COMPACT_SIZE)
        self.assertTrue(self.config.compact_mode)
        self.win.compact_view.exit_requested.emit()
        self.assertEqual((self.win.width(), self.win.height()), (900, 610))
        self.assertFalse(self.config.compact_mode)
        self.key(Qt.Key.Key_M, CTRL)
        self.key(Qt.Key.Key_2, CTRL)
        self.assertIs(self.win.root_stack.currentWidget(), self.win.full_view)
        self.assertIs(self.win.section_stack.currentWidget(), self.win.pages["sound"])

    def test_starts_compact_then_returns_to_default_size(self) -> None:
        self.config.compact_mode = True
        win = win_app.MainWindow(self.ctl)
        self.addCleanup(win.deleteLater)
        self.addCleanup(self.app.removeEventFilter, win)
        self.assertEqual(win.size(), win_app.COMPACT_SIZE)
        win.set_compact(False)
        self.assertEqual(win.size(), win_app.FULL_SIZE)

    def test_pairing_modal(self) -> None:
        self.connect()
        self.client.receive(packet(3, 3, 88, 2))
        dialog = self.win._pairing_dialog
        self.assertIsNotNone(dialog)
        self.assertTrue(dialog.isVisible())
        self.assertFalse(self.win.banner.isVisible())
        self.assertTrue(self.ctl.pairing)
        self.assertFalse(self.ctl._controls_on)
        # « Renvoyer la demande » relance sans fermer ni déverrouiller.
        self.client.frames.clear()
        QTest.mouseClick(dialog.resend_btn, Qt.MouseButton.LeftButton)
        self.assertEqual(self.client.frames, [p.cmd_connect_permit()])
        self.assertIs(self.win._pairing_dialog, dialog)
        self.assertTrue(self.ctl.pairing)
        # Confirmation de la platine : ferme la modale et déverrouille.
        self.client.receive(packet(3, 3, 85, 1))
        self.assertIsNone(self.win._pairing_dialog)
        self.assertFalse(self.ctl.pairing)
        self.assertTrue(self.ctl._controls_on)
        # « Déconnecter » annule l'association et coupe la liaison.
        self.client.receive(packet(3, 3, 88, 2))
        self.client.frames.clear()
        QTest.mouseClick(self.win._pairing_dialog.disconnect_btn, Qt.MouseButton.LeftButton)
        self.assertIn(p.cmd_connect_cancel(), self.client.frames)
        self.assertEqual(self.ctl.connection, "disconnecting")

    def test_preset_selection_synced_across_views(self) -> None:
        self.config.save_eq_preset("SyncA", [0] * 7, 0, 0)
        self.config.save_eq_preset("SyncB", [1] * 7, 1, 0)
        self.ctl.presets_changed.emit()
        listen_combo = self.win.pages["listen"].presets.combo
        sound_combo = self.win.pages["sound"].presets.combo
        mini_combo = self.win.compact_view.presets.combo
        idx = next(i for i in range(listen_combo.count()) if listen_combo.itemData(i) == "SyncB")
        listen_combo.setCurrentIndex(idx)
        self.assertEqual(sound_combo.currentIndex(), idx)
        self.assertEqual(mini_combo.currentIndex(), idx)

    def test_help_dialog_retries(self) -> None:
        self.ctl.start_connection()
        self.client.refuse(DeviceNotFoundError("introuvable"))
        dialog = self.win._help
        self.assertTrue(dialog.isVisible())
        self.win.show_help()
        self.assertIs(self.win._help, dialog)
        dialog.yesButton.click()
        self.wait(lambda: self.win._help is None)
        self.assertEqual(len(self.client.connects), 2)

    def test_toasts_are_plain_and_not_repeated(self) -> None:
        self.ctl.toast.emit("<b>Nom</b>", "warning")
        self.ctl.toast.emit("<b>Nom</b>", "warning")
        self.assertEqual(len(self.win._bars), 1)
        self.assertEqual(self.win._bars[0][1].contentLabel.textFormat(), Qt.TextFormat.PlainText)

    def test_power_button(self) -> None:
        self.connect()
        QTest.mouseClick(self.win.power_btn, Qt.MouseButton.LeftButton)
        self.assertEqual(self.client.frames, [p.cmd_remote_key(p.REMOTE_KEYS["POWER"])])


class RefreshedUiTest(WindowCase):
    """Les cinq nouveautés de l'interface Windows 11 (v1.0.5)."""

    # ---- 1. Accentuation système + repli bleu + contraste ----

    def test_system_accent_falls_back_to_project_blue(self) -> None:
        # Sans aide de qframelesswindow, sans registre (plateforme non-Windows) et sans palette.
        with (
            mock.patch.dict(sys.modules, {"qframelesswindow.utils": None}),
            mock.patch.object(w.sys, "platform", "linux"),
            mock.patch.object(w.QApplication, "instance", return_value=None),
        ):
            self.assertEqual(w.system_accent().name(), "#0b5ed7")
            self.assertEqual(w.system_accent("#010203").name(), "#010203")

    def test_on_accent_contrast_follows_luminance(self) -> None:
        original = w.themeColor()
        self.addCleanup(win_app.setThemeColor, original)
        win_app.setThemeColor(QColor("#f2f2f2"))  # accent clair → texte noir
        self.assertEqual(w.on_accent(), QColor(0, 0, 0))
        win_app.setThemeColor(QColor("#0b5ed7"))  # accent foncé → texte blanc
        self.assertEqual(w.on_accent(), QColor(255, 255, 255))

    def test_follow_system_theme_applies_the_system_accent(self) -> None:
        original = w.themeColor()
        self.addCleanup(win_app.setThemeColor, original)
        with mock.patch.object(win_app, "system_accent", return_value=QColor("#112233")) as accent:
            win_app.follow_system_theme(self.app)
        accent.assert_called()
        self.assertEqual(w.themeColor().name(), "#112233")

    # ---- 2. Menu latéral rétractable ----

    def test_nav_toggle_collapses_and_expands_the_sidebar(self) -> None:
        win = self.win
        self.assertFalse(win._nav_compacted)
        self.assertEqual(win.sidebar.maximumWidth(), win_app.SIDEBAR_WIDTH)
        QTest.mouseClick(win.nav_toggle_btn, Qt.MouseButton.LeftButton)
        self.assertTrue(win._nav_compacted)
        self.assertEqual(win.sidebar.maximumWidth(), win_app.SIDEBAR_COMPACT)
        self.assertTrue(all(button.isCompacted for button in win.nav_buttons.values()))
        QTest.mouseClick(win.nav_toggle_btn, Qt.MouseButton.LeftButton)
        self.assertFalse(win._nav_compacted)
        self.assertEqual(win.sidebar.maximumWidth(), win_app.SIDEBAR_WIDTH)
        self.assertFalse(any(button.isCompacted for button in win.nav_buttons.values()))

    # ---- 3. Bouton Mini dans l'en-tête du contenu ----

    def test_mini_button_lives_in_the_content_header(self) -> None:
        win = self.win
        self.assertIs(win.mini_btn.parentWidget(), win.content)
        QTest.mouseClick(win.mini_btn, Qt.MouseButton.LeftButton)
        self.assertTrue(win._compact)

    # ---- 4. Connexion/déconnexion dans la barre basse, près de l'état ----

    def test_connection_controls_are_in_the_bottom_bar(self) -> None:
        win = self.win
        bar = win.connect_btn.parentWidget()
        self.assertEqual(bar.objectName(), "bottomBar")
        for widget in (win.disconnect_btn, win.status_label, win.dot, win.spinner):
            self.assertIs(widget.parentWidget(), bar)
        self.connect()
        self.client.receive(packet(7, 1, 34, 8))
        self.assertEqual(win.subtitle_label.text(), "The Stevie-LE • Bluetooth")

    # ---- 5. Menu de l'application (Langue / À propos) et page Platine sans carte « App » ----

    def test_menu_button_opens_language_and_about(self) -> None:
        win = self.win
        recorded: list = []

        class FakeMenu:
            def __init__(self, parent=None) -> None:
                pass

            def addAction(self, action) -> None:
                recorded.append(action)

            def exec(self, *_args, **_kwargs) -> None:
                pass  # on n'ouvre pas de menu modal pendant le test

        with mock.patch.object(win_app, "RoundMenu", FakeMenu):
            QTest.mouseClick(win.menu_btn, Qt.MouseButton.LeftButton)
        self.assertEqual([a.text() for a in recorded], [_("Language…"), _("About Stevie Control")])

        recorded[0].trigger()
        pump()
        self.assertTrue(hasattr(win._menu_dialog, "combo"))
        win._menu_dialog.reject()
        pump()

        recorded[1].trigger()
        pump()
        self.assertEqual(len(win.about_labels), 1)
        win._menu_dialog.reject()
        pump()

    def test_device_page_no_longer_carries_the_app_card(self) -> None:
        page = self.win.pages["device"]
        for attribute in ("language_combo", "about_labels", "_build_app_card", "_on_language"):
            self.assertFalse(hasattr(page, attribute), attribute)


class ShortcutTest(WindowCase):
    def setUp(self) -> None:
        super().setUp()
        self.connect()

    def test_keys(self) -> None:
        self.key(Qt.Key.Key_M)
        self.key(Qt.Key.Key_2)
        self.key(Qt.Key.Key_Space)
        self.assertEqual(
            self.client.frames[:3], [p.cmd_set_mute(True), p.cmd_set_source(8), p.cmd_playback_ctrl(16)]
        )
        self.key(Qt.Key.Key_Plus)
        self.key(Qt.Key.Key_Equal)
        self.key(Qt.Key.Key_Up)
        self.key(Qt.Key.Key_Minus)
        self.assertEqual(self.ctl.state.volume, 2)
        self.client.frames.clear()
        self.key(Qt.Key.Key_R, CTRL)
        self.assertGreaterEqual(len(self.client.frames), 26)

    def test_azerty_digit_row(self) -> None:
        event = QKeyEvent(QEvent.Type.KeyPress, Qt.Key.Key_Eacute, Qt.KeyboardModifier.NoModifier, 3, 0, 0, "é")
        QApplication.sendEvent(QApplication.focusWidget() or self.win, event)
        self.assertEqual(self.client.frames, [p.cmd_set_source(8)])

    def focus_with_tab(self, widget) -> None:
        for _step in range(80):
            self.key(Qt.Key.Key_Tab)
            if QApplication.focusWidget() is widget:
                return
        self.fail("contrôle inaccessible avec Tab")

    def test_space_after_a_mouse_click_is_play_pause(self) -> None:
        clicks: list[int] = []
        button = QPushButton("essai", self.win)
        button.clicked.connect(lambda: clicks.append(1))
        button.show()
        self.key(Qt.Key.Key_Tab)
        QTest.mouseClick(button, Qt.MouseButton.LeftButton)
        pump()
        self.assertIs(QApplication.focusWidget(), button)
        self.key(Qt.Key.Key_Space)
        self.assertEqual(clicks, [1])
        self.assertEqual(self.client.frames, [p.cmd_playback_ctrl(16)])

    def test_space_uses_the_control_chosen_with_tab(self) -> None:
        for control in (QPushButton("essai", self.win), QCheckBox("essai", self.win)):
            with self.subTest(type(control).__name__):
                clicks: list[int] = []
                control.clicked.connect(lambda *_a: clicks.append(1))
                control.show()
                self.focus_with_tab(control)
                self.key(Qt.Key.Key_Space)
                self.assertEqual((clicks, self.client.frames), ([1], []))
                self.key(Qt.Key.Key_M)  # les autres raccourcis restent actifs
                self.assertEqual(len(self.client.frames), 1)
                self.client.frames.clear()
                control.hide()

    def test_space_never_reaches_a_neighbour_of_a_hidden_button(self) -> None:
        self.client.lose_link()
        self.client.frames.clear()
        QTest.mouseClick(self.win.connect_btn, Qt.MouseButton.LeftButton)
        self.client.accept()
        self.client.frames.clear()
        self.assertFalse(self.win.connect_btn.isVisible())
        self.key(Qt.Key.Key_Space)
        self.assertEqual(self.client.frames, [p.cmd_playback_ctrl(16)])
        self.assertEqual((self.ctl.connection, self.client.disconnects), ("connected", []))
        for button in (self.win.disconnect_btn, self.win.power_btn, self.win.refresh_btn):
            button.setFocus()
            self.client.frames.clear()
            self.key(Qt.Key.Key_Space)
            self.assertEqual(self.client.frames, [p.cmd_playback_ctrl(16)])
        self.assertEqual(self.client.disconnects, [])

    def test_long_press_with_the_keyboard(self) -> None:
        self.win.select_section("remote")
        button = self.win.pages["remote"].keys["BT"]
        self.focus_with_tab(button)
        QTest.keyPress(button, Qt.Key.Key_Space)
        pump((LONG_PRESS_MS + 200) / 1000)
        QTest.keyRelease(button, Qt.Key.Key_Space)
        pump()
        self.assertEqual(self.client.frames, [p.cmd_remote_key(p.REMOTE_KEYS["BT"], long_press=True)])

    def test_ignored_in_text_field_and_dialog(self) -> None:
        field = QLineEdit(self.win)
        field.show()
        field.setFocus()
        pump()
        for key in (Qt.Key.Key_1, Qt.Key.Key_Space, Qt.Key.Key_M, Qt.Key.Key_Up):
            self.key(key)
        self.key(Qt.Key.Key_M, CTRL)
        self.assertEqual(field.text(), "1 m")
        field.deleteLater()
        pump()
        self.win.show_help()
        pump()
        self.key(Qt.Key.Key_M)
        self.assertEqual(self.client.frames, [])
        self.assertFalse(self.win._compact)

    def test_ignored_when_disconnected(self) -> None:
        self.client.lose_link()
        self.key(Qt.Key.Key_Up)
        self.key(Qt.Key.Key_M)
        self.assertEqual((self.ctl.state.volume, self.ctl.state.muted), (0, False))


class DevicePageTest(WindowCase):
    def setUp(self) -> None:
        super().setUp()
        self.connect()
        self.page = self.win.pages["device"]
        self.win.select_section("device")

    def accept_risk(self) -> None:
        """Coche la case obligatoire, puis installe."""
        dialog = self.page._dialog
        dialog.yesButton.click()
        self.assertFalse(dialog.yesButton.isEnabled())
        dialog.consent.box.click()
        dialog.yesButton.click()

    def test_warning_is_shown_in_the_confirmation_popup(self) -> None:
        # L'avertissement n'est plus un bloc permanent, mais apparaît dans le pop-up de confirmation.
        self.assertFalse(hasattr(self.page, "warning_label"))
        path = self.tmp / "TAV3000_V56_.bin"
        path.write_bytes(make_image())
        self.page.confirm_and_start(path, None)
        self.assertIn(_(fota.FIRMWARE_WARNING), self.page._dialog.content)
        self.page._dialog.reject()

    def test_check_asks_once_per_session(self) -> None:
        self.ctl.handle_event({"type": "fw_short_version", "version": "00.00.55"})
        with mock.patch.object(device_mod, "check_latest_firmware", side_effect=OSError("réseau")) as check:
            self.page.check_btn.click()
            QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Return)  # Entrée = Annuler
            pump(0.3)
            self.page.check_btn.click()  # refusé : redemandé
            self.page._dialog.yesButton.click()
            self.wait(lambda: check.call_count == 1 and self.page.check_btn.isEnabled())
            self.page._dialog = None
            self.page.check_btn.click()  # accord valable pour la session
            self.wait(lambda: check.call_count == 2 and self.page.check_btn.isEnabled())
        self.assertIsNone(self.page._dialog)

    def test_local_file_needs_the_box_and_enter_cancels(self) -> None:
        path = self.tmp / "TAV3000_V56_.bin"
        path.write_bytes(make_image())
        with mock.patch.object(self.ctl, "start_ota", return_value=True) as start:
            self.page.confirm_and_start(path, None)
            dialog = self.page._dialog
            self.assertFalse(dialog.consent.box.isChecked())
            self.assertFalse(dialog.yesButton.isEnabled())
            dialog.consent.box.setFocus()
            QTest.keyClick(dialog.consent.box, Qt.Key.Key_Space)
            self.assertTrue(dialog.yesButton.isEnabled())
            QTest.keyClick(dialog.consent.box, Qt.Key.Key_Return)
            pump(0.3)
            start.assert_not_called()
            dialog.reject()
            self.wait(lambda: self.page._dialog is None)  # sinon il désignerait un objet Qt détruit
            self.page.confirm_and_start(path, None)
            self.accept_risk()
            start.assert_called_once()

    def test_information(self) -> None:
        self.ctl.handle_event({"type": "fw_version", "version": "MCU: 1\nBT: 2"})
        self.ctl.handle_event({"type": "fw_short_version", "version": "00.00.55"})
        self.assertEqual(self.page.mac_label.text(), MAC)
        self.assertEqual(self.page.fw_label.text(), "MCU: 1  •  BT: 2")
        self.assertEqual(self.page.fw_short_label.text(), "00.00.55")
        self.client.lose_link()
        self.assertEqual(self.page.mac_label.text(), "Non connecté")

    def test_check_download_and_confirm(self) -> None:
        self.ctl.handle_event({"type": "fw_short_version", "version": "00.00.55"})
        path = self.tmp / "TAV3000_V56_.bin"
        path.write_bytes(make_image())
        result = FotaCheckResult(
            update_available=True, current_version="0.0.55", latest_version="0.0.56",
            download_url="https://example.invalid/f.bin", md5_hash=None, whats_new="Corrections",
            force_upgrade=False, message="",
        )
        with mock.patch.object(device_mod, "check_latest_firmware", return_value=result) as check:
            self.page.check_btn.click()
            check.assert_not_called()  # rien ne part vers Internet avant l'accord
            self.assertIn("adresse Bluetooth", self.page._dialog.content)
            self.page._dialog.yesButton.click()
            self.wait(lambda: self.page.notes_row.isVisible())
        self.page._dialog = None
        self.assertEqual(check.call_args.kwargs["current_version"], "00.00.55")
        with mock.patch.object(device_mod, "download_firmware", return_value=path):
            self.page.install_btn.click()
            self.wait(lambda: self.page._dialog is not None)
        self.assertIn("Version cible : 00.00.56", self.page._dialog.content)
        with mock.patch.object(self.ctl, "start_ota") as start:
            QTest.keyClick(QApplication.focusWidget(), Qt.Key.Key_Return)  # Entrée = Annuler
            pump(0.3)
        start.assert_not_called()
        self.page.confirm_and_start(path, "0.0.56")
        with mock.patch.object(self.ctl, "start_ota", return_value=True) as start:
            self.accept_risk()
        self.assertEqual(start.call_args.args[:2], (path, "00.00.56"))

    def test_errors_from_server_and_download(self) -> None:
        self.ctl.handle_event({"type": "fw_short_version", "version": "00.00.55"})
        self.page._check_agreed = True
        with mock.patch.object(device_mod, "check_latest_firmware", side_effect=OSError("réseau")):
            self.page.check_btn.click()
            self.wait(lambda: self.page.check_btn.isEnabled())
        self.assertEqual(self.page.fota_status_label.text(), "Erreur : réseau")
        self.page._downloading = True
        self.page._on_download_done(None, mock.Mock(), OSError("coupé"))
        self.assertEqual(self.toasts[-1], ("Échec du téléchargement : coupé", "error"))
        self.assertFalse(self.page.ota_box.isVisible())

    def test_bad_files_are_refused_before_confirmation(self) -> None:
        good = make_image()
        for name, data in (
            ("TAV3000_V56_.bin", good[:-1]),
            ("TAV3000_V56_.bin", b"\0" * 3000),
            ("firmware.bin", good),
        ):
            with self.subTest(name=name, size=len(data)):
                path = self.tmp / name
                path.write_bytes(data)
                self.page._dialog = None
                self.page.confirm_and_start(path, None)
                self.assertEqual(self.page._dialog.title_label.text(), "Firmware refusé")
                self.assertTrue(self.page._dialog.yesButton.isHidden())
                self.page._dialog.close()
                pump()
        self.assertFalse(self.ctl.ota.is_active)
        self.assertEqual(self.client.ota_frames, [])

    def test_three_outcomes_are_shown(self) -> None:
        for version, outcome, title in (
            ("0.0.56", "success", "Mise à jour réussie"),
            ("0.0.55", "failure", "Échec de la mise à jour"),
            (None, "unverified", "Résultat non vérifié"),
        ):
            with self.subTest(outcome):
                self.finished.clear()
                self.start_ota()
                pump()
                self.assertTrue(self.page.ota_box.isVisible())
                self.assertTrue(self.page.cancel_btn.isVisible())
                self.assertFalse(self.page.local_btn.isEnabled())
                self.assertFalse(self.win.disconnect_btn.isEnabled())
                self.send_whole_image()
                self.assertFalse(self.page.cancel_btn.isVisible())
                self.client.lose_link()
                self.assertEqual(self.page.ota_title.text(), "Vérification")
                self.assertEqual(self.page.mac_label.text(), "Redémarrage…")
                if version:
                    self.reconnect_after_reboot(version)
                else:
                    self.ctl.ota.verification_unavailable("essai")
                    pump()
                self.assertEqual(self.finished[0][0], outcome)
                self.assertEqual(self.page.ota_title.text(), title)
                self.assertEqual(self.page.ota_status_label.text(), self.finished[0][1])
                self.assertFalse(self.page.ota_bar.isVisible())
        self.assertFalse(self.win.banner.isVisible())

    def test_second_update_leaves_first_display_intact(self) -> None:
        path = self.start_ota()
        self.ctl.handle_event({"type": "fw_update_size", "packet_size": 489})
        pump()
        before = (self.page.ota_status_label.text(), self.page.ota_bar.value(), self.page.ota_title.text())
        self.page.start_transfer(path, "0.0.57")
        self.page.confirm_and_start(path, None)
        self.page._on_download_progress(99)
        self.page._on_download_done(path, mock.Mock(latest_version="0.0.57"), None)
        pump()
        self.assertIsNone(self.page._dialog)
        self.assertEqual(
            (self.page.ota_status_label.text(), self.page.ota_bar.value(), self.page.ota_title.text()), before
        )
        self.assertTrue(self.page.cancel_btn.isVisible())
        self.page.cancel_btn.click()
        pump()
        self.assertEqual(self.finished, [("failure", "Mise à jour annulée.")])


class FirmwareOffTest(WindowCase):
    def setUp(self) -> None:
        patch = mock.patch.object(fota, "FIRMWARE_UPDATE_ENABLED", False)
        patch.start()
        self.addCleanup(patch.stop)
        super().setUp()

    def test_card_is_absent_but_versions_remain(self) -> None:
        self.connect()
        self.win.select_section("device")
        page = self.win.pages["device"]
        for name in ("check_btn", "install_btn", "local_btn", "ota_box"):
            self.assertFalse(hasattr(page, name), name)
        self.ctl.handle_event({"type": "fw_short_version", "version": "00.00.55"})
        self.assertEqual(page.fw_short_label.text(), "00.00.55")
        path = self.tmp / "TAV3000_V56_.bin"
        path.write_bytes(make_image())
        page.confirm_and_start(path, None)
        self.assertIsNone(page._dialog)
        self.assertFalse(self.ctl.start_ota(path, "0.0.56"))
        self.assertEqual(self.client.ota_frames, [])


class CloseTest(WindowCase):
    def test_close_is_refused_during_update_then_cuts_link(self) -> None:
        self.connect()
        self.start_ota()
        self.assertFalse(self.win.close())
        self.assertTrue(self.win.isVisible())
        self.assertEqual(self.client.closed, 0)
        self.ctl.cancel_ota()
        pump()
        with mock.patch.object(QApplication, "quit") as leave:
            self.assertTrue(self.win.close())
        self.assertEqual(self.client.closed, 1)
        leave.assert_called_once()

    def test_closing_is_announced_before_the_link_is_cut(self) -> None:
        self.connect()
        seen: list[int] = []
        self.win.closing.connect(lambda: seen.append(self.client.closed))
        with mock.patch.object(QApplication, "quit"):
            self.win.close()
        self.assertEqual((seen, self.client.closed), ([0], 1))

    def test_close_during_connection(self) -> None:
        self.ctl.start_connection()
        with mock.patch.object(QApplication, "quit"):
            self.assertTrue(self.win.close())
        self.assertEqual(self.client.closed, 1)


class StartupTest(ControllerCase):
    def test_single_instance(self) -> None:
        name = f"stevie-essai-{time.monotonic_ns()}"
        first = win_app.SingleInstance(self.tmp, name)
        self.addCleanup(first.release)
        self.assertTrue(first.acquire())
        window = mock.Mock()
        window.windowState.return_value = Qt.WindowState.WindowMinimized
        first.attach(window)
        second = win_app.SingleInstance(self.tmp, name)
        with mock.patch.object(win_app.ctypes, "windll", create=True):
            self.assertFalse(second.acquire())
        pump(0.1)
        window.raise_.assert_called_once()
        first.release()
        third = win_app.SingleInstance(self.tmp, name)
        self.assertTrue(third.acquire())
        third.release()

    def test_launch_waits_while_the_first_instance_closes(self) -> None:
        name = f"stevie-essai-{time.monotonic_ns()}"
        first = win_app.SingleInstance(self.tmp, name)
        self.addCleanup(first.release)
        self.assertTrue(first.acquire())
        first.attach(window := mock.Mock())
        first.stop_answering()  # fenêtre cachée, liaison pas encore coupée
        ticks: list[int] = []
        QTimer.singleShot(50, lambda: ticks.append(1))
        QTimer.singleShot(400, first.release)
        second = win_app.SingleInstance(self.tmp, name)
        self.addCleanup(second.release)
        start = time.monotonic()
        self.assertTrue(second.acquire())
        self.assertGreater(time.monotonic() - start, 0.3)
        self.assertEqual(ticks, [1])  # les événements sont traités pendant l'attente
        window.show.assert_not_called()

    def test_silent_first_instance_is_reported(self) -> None:
        name = f"stevie-essai-{time.monotonic_ns()}"
        first = win_app.SingleInstance(self.tmp, name)
        self.addCleanup(first.release)
        self.assertTrue(first.acquire())
        first.stop_answering()
        second = win_app.SingleInstance(self.tmp, name)
        with mock.patch.object(win_app.SingleInstance, "CLOSING_WAIT_S", 0.3):
            self.assertFalse(second.acquire())
        self.assertTrue(second.blocked)

        blocked = mock.Mock(blocked=True)
        blocked.acquire.return_value = False
        with (
            mock.patch.object(win_app, "SingleInstance", return_value=blocked),
            mock.patch.object(win_app.QMessageBox, "warning") as warning,
        ):
            self.assertEqual(self.run_main()[0], 1)
        self.assertIn("Stevie Control est ouvert", warning.call_args.args[2])

    def test_first_instance_killed_without_releasing(self) -> None:
        name = f"stevie-essai-{time.monotonic_ns()}"
        code = (
            "import os, sys; from pathlib import Path; from PySide6.QtWidgets import QApplication;"
            "from philips_stevie.win.app import SingleInstance; app = QApplication([]);"
            "one = SingleInstance(Path(sys.argv[1]), sys.argv[2]); print(one.acquire(), flush=True); os._exit(9)"
        )
        env = {**os.environ, "PYTHONPATH": str(Path(win_app.__file__).parents[2])}
        res = subprocess.run([sys.executable, "-c", code, str(self.tmp), name], env=env, capture_output=True, timeout=60)
        self.assertIn(b"True", res.stdout, res.stderr)
        self.assertTrue((self.tmp / f"{name}.lock").exists())
        second = win_app.SingleInstance(self.tmp, name)
        self.addCleanup(second.release)
        self.assertTrue(second.acquire())

    def run_main(self, *argv: str) -> tuple[int, str]:
        """Lance main() comme dans le .exe, sans console ; renvoie le code de sortie et app.log."""
        logging.disable(logging.NOTSET)
        logger = logging.getLogger("philips_stevie")
        handlers, hooks = list(logger.handlers), (sys.excepthook, win_app.threading.excepthook)
        folder = self.tmp / "donnees"
        try:
            with (
                mock.patch.object(win_app, "DATA_DIR", folder),
                mock.patch.object(config, "CONFIG_PATH", self.tmp / "config.json"),
                mock.patch.object(sys, "stdout", None), mock.patch.object(sys, "stderr", None),
            ):
                try:
                    code = win_app.main(list(argv))
                except SystemExit as exc:
                    code = exc.code
        finally:
            sys.excepthook, win_app.threading.excepthook = hooks
            for handler in set(logger.handlers) - set(handlers):
                handler.close()
                logger.removeHandler(handler)
        log = folder / "app.log"
        return code, log.read_text(encoding="utf-8") if log.exists() else ""

    def test_command_line_without_console(self) -> None:
        self.config.language = "de"
        self.addCleanup(i18n.setup)
        with mock.patch.dict(os.environ):
            del os.environ["STEVIE_LANG"]
            code, text = self.run_main("--help")
        self.assertEqual((code or 0, i18n.current_language()), (0, "de"))
        self.assertIn("--no-autoconnect", text)
        self.assertIn(_("Do not connect automatically at startup").split()[0], text)
        code, text = self.run_main("--inconnue")
        self.assertEqual(code, 2)
        self.assertIn("unrecognized arguments: --inconnue", text)

    def test_unhandled_exception_is_logged(self) -> None:
        logging.disable(logging.NOTSET)
        logger = logging.getLogger("philips_stevie")
        handlers, hooks = list(logger.handlers), (sys.excepthook, win_app.threading.excepthook)
        try:
            win_app.setup_logging(self.tmp / "journal")
            with mock.patch.object(sys, "stderr", None):
                try:
                    raise ValueError("raté")
                except ValueError as exc:
                    sys.excepthook(ValueError, exc, exc.__traceback__)
        finally:
            sys.excepthook, win_app.threading.excepthook = hooks
            for handler in set(logger.handlers) - set(handlers):
                handler.close()
                logger.removeHandler(handler)
        text = (self.tmp / "journal" / "app.log").read_text(encoding="utf-8")
        self.assertIn("ValueError: raté", text)

    def test_assets_in_pyinstaller_bundle(self) -> None:
        png = win_app.asset_path(win_app.ICON_PNG).read_bytes()
        with mock.patch.object(sys, "_MEIPASS", str(self.tmp), create=True):
            self.assertTrue(win_app.app_icon().isNull())
            (self.tmp / "assets").mkdir()
            (self.tmp / "assets" / win_app.ICON_PNG).write_bytes(png)
            self.assertFalse(win_app.app_icon().isNull())
        self.assertFalse(win_app.app_icon().isNull())


if __name__ == "__main__":
    unittest.main()
