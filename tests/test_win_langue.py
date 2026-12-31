"""Tests des langues dans la fenêtre Windows : choix, textes longs, droite à gauche, anglais."""

from __future__ import annotations

import gettext
import math
import os
import re
import subprocess
import sys
import unittest
from pathlib import Path
from unittest import mock

os.environ["STEVIE_LANG"] = "fr"
sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_win_reseau import setUpModule, tearDownModule  # noqa: E402, F401
from test_win_app import WindowCase as _WindowCase  # noqa: E402
from test_win_controller import MAC, make_image, pump  # noqa: E402

from PySide6.QtCore import QCoreApplication, QPoint, Qt, QTextBoundaryFinder, QTranslator  # noqa: E402
from PySide6.QtTest import QTest  # noqa: E402
from PySide6.QtWidgets import QLabel, QPushButton, QScrollArea, QWidget  # noqa: E402

from philips_stevie import i18n  # noqa: E402
from philips_stevie.win import app as win_app, language, widgets as w  # noqa: E402


class LongTexts(gettext.NullTranslations):
    """Fausse langue : chaque texte est 40 % plus long que l'anglais."""

    FILLER = "wörter noch länger als gedacht und weiter bis zum allerletzten ende dieser langen zeile "

    def gettext(self, message: str) -> str:
        extra = math.ceil(len(message) * 0.4)
        return message + " " + (self.FILLER * (extra // len(self.FILLER) + 1))[: extra - 1].rstrip()

    def ngettext(self, one: str, many: str, n: int) -> str:
        return self.gettext(one if n == 1 else many)

    def pgettext(self, _context: str, message: str) -> str:
        return self.gettext(message)


class ArabicLetters(LongTexts):
    """Fausse langue écrite de droite à gauche : lettres arabes à la place des lettres latines."""

    LETTERS = dict(zip("abcdefghijklmnopqrstuvwxyz", "ابجدهوزحطيكلمنسعفصقرشتثخذض"))

    def gettext(self, message: str) -> str:
        parts = re.split(r"(\{\w+\}|™)", message)
        return "".join(p if i % 2 else "".join(self.LETTERS.get(c.lower(), c) for c in p) for i, p in enumerate(parts))


def breakable_pieces(text: str) -> list[str]:
    """Morceaux entre lesquels Qt accepte de passer à la ligne (le japonais n'a pas d'espaces)."""
    finder = QTextBoundaryFinder(QTextBoundaryFinder.BoundaryType.Line, text)
    cuts = [0]
    while (position := finder.toNextBoundary()) != -1:
        cuts.append(position)
    raw = text.encode("utf-16-le")  # Qt compte en unités UTF-16
    return [raw[a * 2 : b * 2].decode("utf-16-le").strip() for a, b in zip(cuts, cuts[1:])]


def cut_texts(root: QWidget) -> list[str]:
    """Textes visibles qui débordent de leur place (un texte raccourci par « … » n'en fait pas partie)."""
    found = []
    for widget in [root, *root.findChildren(QWidget)]:
        if not widget.isVisibleTo(root) or widget.width() <= 0:
            continue
        if isinstance(widget, QScrollArea) and widget.widget() is not None:
            if widget.widget().width() > widget.viewport().width():
                found.append(f"page trop large : {widget.widget().width()} > {widget.viewport().width()}")
        if not isinstance(widget, QLabel) or isinstance(widget, w.PlainLabel) or not widget.text():
            continue
        room, metrics = widget.contentsRect().width(), widget.fontMetrics()
        pieces = breakable_pieces(widget.text()) if widget.wordWrap() else widget.text().split("\n")
        if max(map(metrics.horizontalAdvance, pieces)) > room + 1:
            found.append(f"trop large : {widget.text()!r}")
        elif widget.wordWrap() and widget.heightForWidth(widget.width()) > widget.height() + 1:
            found.append(f"trop haut : {widget.text()!r}")
    return found


def shortened_texts(root: QWidget) -> list[str]:
    """Textes raccourcis par « … »."""
    return [
        child.full_text() if isinstance(child, w.PlainLabel) else child.text()
        for child in root.findChildren(QWidget)
        if isinstance(child, (w.PlainLabel, w.FitText)) and child.isVisibleTo(root) and child.is_cut()
    ]


class LanguageCase(_WindowCase):
    """Construit la fenêtre dans une langue donnée, réelle ou fausse, puis remet le français."""

    def setUp(self) -> None:
        self.addCleanup(self.use, "fr")
        self.use(*self.LANGUAGE)
        super().setUp()

    def use(self, code: str, texts: gettext.NullTranslations | None = None) -> None:
        with mock.patch.dict(os.environ, {i18n.ENV_VAR: code}):
            i18n.setup()
        if texts is not None:
            i18n._translation = texts
        for translator in self.app.findChildren(QTranslator):
            self.app.removeTranslator(translator)
            translator.deleteLater()
        language.apply_language(self.app)

    def views(self):
        """Parcourt toutes les vues, puis le mode Mini."""
        for section, *_others in win_app.SECTIONS:
            self.win.select_section(section)
            tabs = [tab for tab, _label in win_app.BROADCAST_TABS] if section == "broadcast" else [""]
            for tab in tabs:
                if tab:
                    self.win.pages[section].show_tab(tab)
                pump(0.05)
                yield f"{section} {tab}"
        self.win.set_compact(True, persist=False)
        pump(0.05)
        yield "mini"
        self.win.set_compact(False, persist=False)
        pump()

    def check_layout(self) -> None:
        self.connect()
        self.ctl.handle_event({"type": "fw_version", "version": "MCU: 00.00.55\nBT: 01.02.03\nDSP: 1.4"})
        for size in (win_app.FULL_SIZE, win_app.FULL_MINIMUM):
            self.win.resize(size)
            for view in self.views():
                with self.subTest(view=view, size=size.toTuple()):
                    self.assertEqual(self.win.size(), win_app.COMPACT_SIZE if view == "mini" else size)
                    self.assertEqual(cut_texts(self.win), [])

    def check_dialogs(self) -> None:
        self.connect()
        path = self.tmp / "TAV3000_V56_.bin"
        path.write_bytes(make_image())
        page = self.win.pages["device"]
        for compact in (False, True):
            self.win.set_compact(compact, persist=False)
            self.win.resize(win_app.COMPACT_SIZE if compact else win_app.FULL_MINIMUM)
            openers = {"aide": self.win.show_help}
            if not compact:  # la section Platine n'existe que dans la vue complète
                openers |= {
                    "vérification": lambda: self._open_check(page),
                    "installation": lambda: page.confirm_and_start(path, None),
                }
            for name, opener in openers.items():
                with self.subTest(name, compact=compact):
                    opener()
                    pump(0.3)
                    dialog = self.win._help if name == "aide" else page._dialog
                    self.assertEqual(cut_texts(dialog.widget), [])
                    self.assertTrue(dialog.rect().contains(dialog.widget.geometry()), dialog.widget.geometry())
                    for button in (dialog.yesButton, dialog.cancelButton):
                        self.assertLessEqual(button.sizeHint().width(), button.width(), button.text())
                    dialog.reject()
                    pump(0.3)

    def _open_check(self, page) -> None:
        self.ctl.handle_event({"type": "fw_short_version", "version": "00.00.55"})
        page.ask_check()


class LongLanguageTest(LanguageCase):
    LANGUAGE = ("de", LongTexts())

    def test_nothing_is_cut(self) -> None:
        self.check_layout()

    def test_dialogs_fit(self) -> None:
        self.check_dialogs()

    def test_long_toast_wraps_inside_the_window(self) -> None:
        self.ctl.toast.emit("Un message vraiment très long qui ne tient pas sur une seule ligne. " * 4, "warning")
        pump(0.4)
        bar = self.win._bars[-1][1]
        self.assertTrue(self.win.rect().contains(bar.geometry()), bar.geometry())
        self.assertGreater(bar.contentLabel.height(), 30)
        self.assertEqual(cut_texts(bar), [])


class RightToLeftTest(LanguageCase):
    LANGUAGE = ("ar", ArabicLetters())

    def test_nothing_is_cut(self) -> None:
        self.check_layout()

    def test_dialogs_fit(self) -> None:
        self.check_dialogs()

    def test_direction(self) -> None:
        self.connect()
        rtl, ltr = Qt.LayoutDirection.RightToLeft, Qt.LayoutDirection.LeftToRight
        pages = self.win.pages
        self.assertEqual(self.win.layoutDirection(), rtl)
        self.assertGreater(self.win.nav_buttons["listen"].mapTo(self.win, QPoint()).x(), 400)
        for widget in (
            pages["remote"].card,
            pages["listen"].transport,
            pages["listen"].volume,
            pages["sound"].curve,
            pages["sound"].bass.slider,
            pages["broadcast"].tx_password,
            self.win.titleBar,
        ):
            self.assertEqual(widget.layoutDirection(), ltr, widget)
        listen = pages["listen"]
        self.assertLess(listen.prev_btn.x(), listen.next_btn.x())
        self.assertLess(pages["remote"].keys["PREV"].x(), pages["remote"].keys["NEXT"].x())
        sound = pages["sound"]
        self.win.select_section("sound")
        pump(0.05)
        first, last = (sound.band_sliders[i].mapTo(sound, QPoint()).x() for i in (0, -1))
        self.assertLess(first, last)
        slider = listen.volume.slider
        slider.setFocus()
        self.win.select_section("listen")
        QTest.keyClick(slider, Qt.Key.Key_Right)
        self.assertEqual(self.ctl.state.volume, 1)

    def test_numbers_keep_their_direction(self) -> None:
        self.assertIn("\u2066+3\u2069", w.format_db(3))
        self.connect()
        self.assertEqual(self.win.pages["device"].mac_label.text(), f"\u2066{MAC}\u2069")


class EnglishTest(LanguageCase):
    LANGUAGE = ("en",)

    def test_texts(self) -> None:
        win = self.win
        self.assertEqual(win.windowTitle(), "Stevie Control")
        self.assertEqual(win.connect_btn.text(), "Connect")
        self.assertEqual([b.text() for b in win.nav_buttons.values()],
                         ["Listen", "Sound & EQ", "Sonic", "Broadcast", "Remote", "Turntable"])
        self.assertEqual(w.format_percent(50), "50%")
        accents = re.compile("[àâçèéêëîïôùûœÀÉÈÊÔ]")
        for widget in win.findChildren(QWidget):
            texts = [widget.accessibleName(), widget.toolTip()]
            if isinstance(widget, (QLabel, QPushButton)):
                texts.append(widget.text())
            for text in texts:
                self.assertIsNone(accents.search(text), text)

    def test_layout_and_dialogs(self) -> None:
        self.check_layout()
        self.check_dialogs()

    def test_context_menu(self) -> None:
        tr = QCoreApplication.translate
        self.assertEqual([tr("EditMenu", t) for t in ("Cut", "Cancel")], ["Cut", "Undo"])
        self.use("fr")
        self.assertEqual([tr("EditMenu", t) for t in ("Cut", "Cancel")], ["Couper", "Annuler la saisie"])
        self.assertEqual(tr("AutreChose", "Cut"), "Cut")
        self.assertIsNotNone(language.qt_translation("fr"))


class LanguageChoiceTest(_WindowCase):
    def test_choice_is_saved_and_applies_after_restart(self) -> None:
        dialog = self.win.open_language_dialog()  # le combo vit dans le dialogue du menu
        self.addCleanup(dialog.deleteLater)
        combo = dialog.combo
        self.assertEqual(combo.count(), len(i18n.LANGUAGES) + 1)
        self.assertEqual(combo.currentData(), "auto")
        combo.setCurrentIndex(combo.findData("de"))
        self.assertEqual(self.config.language, "de")
        self.assertEqual(self.toasts[-1][1], "info")
        self.assertEqual(self.win.connect_btn.text(), "Connecter")  # rien ne change avant le redémarrage
        again = win_app.MainWindow(self.ctl)
        self.addCleanup(again.deleteLater)
        self.addCleanup(self.app.removeEventFilter, again)
        again_dialog = again.open_language_dialog()
        self.addCleanup(again_dialog.deleteLater)
        self.assertEqual(again_dialog.combo.currentData(), "de")

    def test_failure_to_save_is_reported(self) -> None:
        dialog = self.win.open_language_dialog()
        self.addCleanup(dialog.deleteLater)
        with mock.patch.object(type(self.config), "save", side_effect=OSError("disque plein")):
            dialog.combo.setCurrentIndex(1)
        self.assertEqual(self.toasts[-1][1], "error")

    def test_main_uses_the_saved_language(self) -> None:
        self.config.language = "en"
        used = []
        environ = {k: v for k, v in os.environ.items() if k != i18n.ENV_VAR}
        with (
            mock.patch.dict(os.environ, environ, clear=True),
            mock.patch.object(win_app, "DATA_DIR", self.tmp),
            mock.patch.object(win_app, "ConfigStore", return_value=self.config),
            mock.patch.object(win_app, "apply_language", side_effect=lambda _app: used.append(i18n.current_language())),
            mock.patch.object(win_app, "setup_logging"),
            mock.patch.object(win_app, "SingleInstance") as single,
        ):
            single.return_value.acquire.return_value = False  # s'arrête avant d'ouvrir une fenêtre
            single.return_value.blocked = False
            self.assertEqual(win_app.main([]), 0)
        i18n.setup()
        self.assertEqual(used, ["en"])

    def test_unofficial_notice_is_shown(self) -> None:
        dialog = self.win.show_about()  # « À propos » est désormais dans le menu de l'application
        self.addCleanup(dialog.deleteLater)
        text = "\n".join(label.text() for label in self.win.about_labels)
        for part in ("non officielle", "TP Vision", "GPL 3.0"):
            self.assertIn(part, text)


class ScalingTests(unittest.TestCase):
    """Affichage agrandi par Windows (réglage courant sur les ordinateurs portables)."""

    def test_buttons_are_not_cut(self) -> None:
        code = (
            "from PySide6.QtWidgets import QApplication; app = QApplication([])\n"
            "from philips_stevie.win.widgets import MainButton, TextButton\n"
            "for text in ('Start', 'Stop', 'Check', 'Lancer', 'Vérifier', 'Rechercher', 'Aktualisieren'):\n"
            "    for kind in (MainButton, TextButton):\n"
            "        button = kind(text); button.show(); button.adjustSize(); app.processEvents()\n"
            "        assert not button.is_cut(), (text, button.width())\n"
        )
        for scale in ("1.25", "1.5", "2"):
            with self.subTest(scale=scale):
                env = {**os.environ, "QT_SCALE_FACTOR": scale, "PYTHONPATH": os.pathsep.join(sys.path), "PYTHONUTF8": "1"}
                if sys.platform == "win32":
                    env["QT_QPA_PLATFORM"] = "windows"  # l'affichage « offscreen » arrondit les largeurs
                done = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, encoding="utf-8", errors="replace", timeout=60)
                self.assertEqual(done.returncode, 0, done.stderr[-500:])


if __name__ == "__main__":
    unittest.main()
