"""Application Windows 11 pour la platine Philips TAV3000 (« The Stevie »)."""

from __future__ import annotations

import argparse
import contextlib
import ctypes
import getpass
import io
import logging
import logging.handlers
import re
import sys
import tempfile
import threading
import time
from pathlib import Path

from PySide6.QtCore import QEvent, QLockFile, QObject, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import QCloseEvent, QColor, QIcon, QKeyEvent, QPainter, QPixmap
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import (
    QAbstractButton,
    QAbstractSlider,
    QAbstractSpinBox,
    QApplication,
    QComboBox,
    QDialog,
    QFrame,
    QHBoxLayout,
    QLineEdit,
    QMessageBox,
    QPlainTextEdit,
    QSizePolicy,
    QStackedWidget,
    QTextEdit,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    Action,
    FluentIcon,
    FluentWidget,
    IconWidget,
    IndeterminateProgressRing,
    InfoBarIcon,
    NavigationPushButton,
    RoundMenu,
    SubtitleLabel,
    Theme,
    isDarkTheme,
    qconfig,
    setTheme,
    setThemeColor,
    themeColor,
)

from .. import __version__, i18n
from ..config import DATA_DIR, ConfigStore, saved_language
from ..i18n import AUTO, LANGUAGES, N_, _, is_rtl
from ..protocol import PLAYBACK_PLAY_PAUSE
from .cli import SHARED_LINK_HINT
from .compact import CompactView
from .controller import Controller
from .language import apply_language, isolate, ltr
from .pages.broadcast import BROADCAST_TABS, BroadcastPage
from .pages.device import DevicePage
from .pages.listen import ListenPage
from .pages.remote import RemotePage
from .pages.sonic import SonicPage
from .pages.sound import SoundPage
from .widgets import (
    AskDialog,
    Combo,
    FitText,
    MainButton,
    PlainLabel,
    TextButton,
    Toast,
    WrapLabel,
    asset_path,
    icon_button,
    set_accessible,
    source_label,
    system_accent,
)

log = logging.getLogger("philips_stevie")

APP_ID = "PhilipsStevie.Control"
APP_TITLE = "Stevie Control"
ICON_PNG = "io.github.philips_stevie.Control.png"
FULL_SIZE = QSize(760, 540)
FULL_MINIMUM = QSize(640, 440)
COMPACT_SIZE = QSize(380, 260)
SIDEBAR_WIDTH = 196  # menu de navigation déployé
SIDEBAR_COMPACT = 56  # menu replié : icônes seules

SECTIONS = (
    ("listen", N_("Listen"), FluentIcon.MUSIC, ListenPage),
    ("sound", N_("Sound & EQ"), FluentIcon.MIX_VOLUMES, SoundPage),
    ("sonic", "Sonic", FluentIcon.QUIET_HOURS, SonicPage),
    ("broadcast", N_("Broadcast"), FluentIcon.BLUETOOTH, BroadcastPage),
    ("remote", N_("Remote"), FluentIcon.GAME, RemotePage),
    ("device", N_("Turntable"), FluentIcon.ALBUM, DevicePage),
)

PLAY_PAUSE_GLYPH = "▶||"
# TRANSLATORS: {key} is the symbol printed on the Play/Pause button
HELP_TEXT = N_(
    "1. Check that the turntable is on (it goes into standby after 15 minutes) and disconnected from the mobile app.\n"
    "2. To pair the turntable with this app, press the Play/Pause button ({key}) on the turntable."
)
HELP_TEXT_SHORT = N_("Turn it on, disconnect the mobile app, then press its Play/Pause button ({key}).")
PAIRING_TEXT = N_(
    "Pairing required: press the Play/Pause button ({key}) on the turntable to allow this computer."
)
PAIRING_TEXT_SHORT = N_("Pairing: press Play/Pause ({key}) on the turntable.")


# ---------------- Environnement ----------------


def app_icon() -> QIcon:
    for name in ("icon.ico", ICON_PNG):
        path = asset_path(name)
        if path.is_file():
            return QIcon(str(path))
    return QIcon()


def setup_logging(folder: Path) -> None:
    """Journalise dans app.log, y compris les exceptions non gérées (le .exe n'a pas de console)."""
    try:
        folder.mkdir(parents=True, exist_ok=True)
        handler: logging.Handler = logging.handlers.RotatingFileHandler(
            folder / "app.log", maxBytes=500_000, backupCount=1, encoding="utf-8", delay=True
        )
    except OSError:
        handler = logging.NullHandler()
    handler.setFormatter(logging.Formatter("%(asctime)s %(levelname)s %(name)s : %(message)s"))
    log.addHandler(handler)
    log.setLevel(logging.INFO)

    def on_error(kind, value, trace) -> None:
        log.critical("Exception non gérée", exc_info=(kind, value, trace))
        if sys.stderr is not None:
            sys.__excepthook__(kind, value, trace)

    sys.excepthook = on_error
    threading.excepthook = lambda args: on_error(args.exc_type, args.exc_value, args.exc_traceback)


class SingleInstance(QObject):
    """Une seule fenêtre par utilisateur ; un second lancement ramène la première au premier plan.

    Une instance qui se ferme garde le verrou jusqu'à la coupure de la liaison Bluetooth, sans plus
    répondre aux appels : un lancement à ce moment attend son tour au lieu de disputer la platine.
    """

    CLOSING_WAIT_S = 10.0  # la fermeture du transport dure au plus 7 s environ

    def __init__(self, folder: Path, name: str = "philips-stevie") -> None:
        super().__init__()
        user = re.sub(r"\W", "_", getpass.getuser())
        self._name = f"{name}-{user}"
        self.blocked = False  # l'autre instance ne répond plus mais garde le verrou
        self._window: QWidget | None = None
        self._server: QLocalServer | None = None
        # Le fichier verrou départage les lancements ; Windows laisse deux serveurs écouter le même nom.
        self._lock = QLockFile(str(folder / f"{name}.lock"))
        self._lock.setStaleLockTime(0)

    def acquire(self) -> bool:
        """Vrai si cette instance est la première ; sinon prévient l'autre, ou attend qu'elle finisse de se fermer."""
        deadline = time.monotonic() + self.CLOSING_WAIT_S
        while not self._lock.tryLock(100) and self._lock.error() == QLockFile.LockError.LockFailedError:
            if self._call_other():
                return False
            if time.monotonic() >= deadline:
                self.blocked = True
                return False
            QApplication.processEvents()  # répond à Windows pendant l'attente
        self._server = QLocalServer(self)
        self._server.setSocketOptions(QLocalServer.SocketOption.UserAccessOption)
        self._server.newConnection.connect(self._on_connection)
        if not self._server.listen(self._name):
            log.warning("Instance unique : %s", self._server.errorString())
        return True

    def _call_other(self) -> bool:
        """Demande à l'autre instance de se montrer ; faux si elle ne répond pas (ou plus)."""
        socket = QLocalSocket()
        socket.connectToServer(self._name)
        if not socket.waitForConnected(1000):
            return False
        if sys.platform == "win32":
            # Sans cette permission, Windows ne ferait que clignoter la fenêtre existante.
            ctypes.windll.user32.AllowSetForegroundWindow(-1)
        socket.write(b"show")
        socket.waitForBytesWritten(1000)
        socket.disconnectFromServer()
        return True

    def attach(self, window: QWidget) -> None:
        self._window = window

    def _on_connection(self) -> None:
        while (socket := self._server.nextPendingConnection()) is not None:
            socket.disconnected.connect(socket.deleteLater)
            if self._window is not None:
                window = self._window
                window.setWindowState(window.windowState() & ~Qt.WindowState.WindowMinimized)
                window.show()
                window.raise_()
                window.activateWindow()

    def stop_answering(self) -> None:
        """Au début de la fermeture ; le verrou reste tenu jusqu'à release()."""
        self._window = None
        if self._server is not None:
            self._server.close()

    def release(self) -> None:
        self.stop_answering()
        self._lock.unlock()


# ---------------- Éléments de la fenêtre ----------------


class StatusDot(QWidget):
    """Voyant de connexion : vert ou gris."""

    def __init__(self, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.on = False
        self.setFixedSize(10, 10)

    def set_on(self, on: bool) -> None:
        self.on = on
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(QColor("#2ec27e") if self.on else QColor(128, 128, 128, 150))
        painter.drawEllipse(1, 1, 8, 8)


def pairing_text(short: bool = False) -> str:
    return _(PAIRING_TEXT_SHORT if short else PAIRING_TEXT).format(key=ltr(PLAY_PAUSE_GLYPH))


class NavButton(FitText, NavigationPushButton):
    """Entrée de la barre latérale ; se dessine de droite à gauche si la langue le demande."""

    def __init__(self, icon, text: str, selectable: bool) -> None:
        super().__init__(icon, text, selectable)
        self.setText(text)

    def _padding(self) -> int:
        return 57  # 44 avant le texte, 13 après

    def _show_text(self, text: str) -> None:
        self._text = text
        self.update()

    def setCompacted(self, compact: bool) -> None:
        super().setCompacted(compact)
        self.updateGeometry()
        self.update()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(40, hint.height()) if self.isCompacted else hint

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        return QSize(36, hint.height()) if self.isCompacted else hint

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.TextAntialiasing)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setOpacity(0.7 if self.isPressed else 1.0 if self.isEnabled() else 0.4)
        width, rtl, compact = self.width(), is_rtl(), self.isCompacted
        shade = 255 if isDarkTheme() else 0
        if self.isSelected or (self.isEnter and self.isEnabled()):
            painter.setBrush(QColor(shade, shade, shade, 6 if self.isSelected and self.isEnter else 10))
            painter.drawRoundedRect(self.rect(), 5, 5)
        if self.isSelected:
            painter.setBrush(themeColor())
            painter.drawRoundedRect(QRectF(width - 3 if rtl else 0, 10, 3, 16), 1.5, 1.5)
        icon_x = (width - 16) / 2 if compact else (width - 27.5 if rtl else 11.5)
        self._icon.render(painter, QRectF(icon_x, 10, 16, 16))
        if compact:
            return  # icône seule, centrée ; le texte est remplacé par l'infobulle
        painter.setFont(self.font())
        painter.setPen(self.textColor())
        side = Qt.AlignmentFlag.AlignRight if rtl else Qt.AlignmentFlag.AlignLeft
        painter.drawText(
            QRectF(13 if rtl else 44, 0, width - 57, self.height()),
            side | Qt.AlignmentFlag.AlignAbsolute | Qt.AlignmentFlag.AlignVCenter,
            self._text,
        )


class PairingBanner(QFrame):
    """Bandeau demandant d'autoriser cet ordinateur sur la platine."""

    def __init__(self, controller: Controller, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("pairingBanner")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)
        icon = IconWidget(InfoBarIcon.WARNING)
        icon.setFixedSize(16, 16)
        layout.addWidget(icon)
        self.label = WrapLabel(pairing_text())
        layout.addWidget(self.label, 1)
        self.button = TextButton(_("I pressed it"))
        self.button.clicked.connect(controller.confirm_pairing)
        layout.addWidget(self.button)
        self.hide()

    def apply_theme(self, dark: bool) -> None:
        colors = ("#433519", "#6b5626") if dark else ("#fff4ce", "#f0dfa8")
        self.setStyleSheet(
            f"#pairingBanner {{ background: {colors[0]}; border: 1px solid {colors[1]}; border-radius: 6px; }}"
        )


class StandbyBanner(QFrame):
    """Bandeau discret indiquant que la platine est en veille, avec un bouton « Réveiller »."""

    def __init__(self, controller: Controller, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("standbyBanner")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 8, 12, 8)
        layout.setSpacing(10)
        icon = IconWidget(InfoBarIcon.INFORMATION)
        icon.setFixedSize(16, 16)
        layout.addWidget(icon)
        self.label = WrapLabel(_("The turntable is in standby."))
        layout.addWidget(self.label, 1)
        self.button = TextButton(_("Wake"))
        self.button.clicked.connect(lambda: controller.remote_key("POWER"))
        layout.addWidget(self.button)
        self.hide()

    def apply_theme(self, dark: bool) -> None:
        colors = ("#1d3344", "#2a4a63") if dark else ("#e5f1fb", "#c2ddf5")
        self.setStyleSheet(
            f"#standbyBanner {{ background: {colors[0]}; border: 1px solid {colors[1]}; border-radius: 6px; }}"
        )


class PairingDialog(QDialog):
    """Modal bloquant : l'association doit être confirmée (ou annulée) sur la platine.

    Présenté par `.show()` (jamais `.exec()`), en modalité fenêtre : il verrouille toute
    l'interface et les raccourcis tant que la platine n'a pas accepté cet ordinateur.
    """

    def __init__(self, controller: Controller, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._allow_close = False
        self.setWindowModality(Qt.WindowModality.WindowModal)
        self.setModal(True)
        self.setWindowTitle(_("Confirm pairing on the turntable"))
        layout = QVBoxLayout(self)
        layout.setContentsMargins(24, 24, 24, 24)
        layout.setSpacing(16)

        spinner = IndeterminateProgressRing()
        spinner.setFixedSize(32, 32)
        layout.addWidget(spinner, 0, Qt.AlignmentFlag.AlignHCenter)

        title = SubtitleLabel(_("Confirm pairing on the turntable"))
        title.setWordWrap(True)
        title.setAlignment(Qt.AlignmentFlag.AlignHCenter)
        layout.addWidget(title)

        text = WrapLabel(
            _("Press the Play/Pause button on the turntable to allow this computer to control it.")
        )
        layout.addWidget(text)

        buttons = QHBoxLayout()
        self.resend_btn = TextButton(_("Resend request"))
        self.resend_btn.clicked.connect(controller.resend_pairing)
        self.disconnect_btn = MainButton(_("Disconnect"))
        self.disconnect_btn.clicked.connect(controller.cancel_pairing)
        buttons.addWidget(self.resend_btn)
        buttons.addStretch(1)
        buttons.addWidget(self.disconnect_btn)
        layout.addLayout(buttons)

    def force_close(self) -> None:
        self._allow_close = True
        self.close()

    def reject(self) -> None:
        pass  # Échap ou le bouton système ne doivent pas fermer le modal

    def closeEvent(self, event: QCloseEvent) -> None:
        if self._allow_close:
            super().closeEvent(event)
        else:
            event.ignore()


class MainWindow(FluentWidget):
    """Fenêtre principale : barre latérale, sections, mode Mini et raccourcis."""

    closing = Signal()  # la fermeture commence ; la liaison Bluetooth n'est pas encore coupée
    _keyboard_nav = False  # le focus a été déplacé avec Tab, et la souris n'a pas servi depuis

    def __init__(self, controller: Controller) -> None:
        self._compact = False
        self._nav_compacted = False  # menu de navigation déployé par défaut
        self._full_size = QSize(FULL_SIZE)
        self._full_maximized = False
        self._section = "listen"
        self._help: AskDialog | None = None
        self._menu_dialog: AskDialog | None = None
        self._pairing_dialog: PairingDialog | None = None
        self._bars: list[tuple[str, Toast]] = []
        super().__init__()
        self.controller = controller
        self.setWindowIcon(app_icon())
        self.setWindowTitle(APP_TITLE)
        self._build_ui()

        controller.connection_changed.connect(self._update_connection)
        controller.controls_enabled.connect(self._update_connection)
        controller.ota_finished.connect(self._on_ota_finished)
        controller.state_changed.connect(self._update_titles)
        controller.status_text.connect(self.status_label.setText)
        controller.toast.connect(self.show_toast)
        controller.pairing_required.connect(self._on_pairing)
        controller.device_not_found.connect(self.show_help)
        qconfig.themeChangedFinished.connect(self._apply_theme)
        qconfig.themeColorChanged.connect(self._on_theme_color)
        QApplication.instance().installEventFilter(self)

        self._apply_theme()
        self._update_connection()
        self.select_section("listen")
        self.setMinimumSize(FULL_MINIMUM)
        self.resize(FULL_SIZE)
        if controller.config.compact_mode:
            self.set_compact(True, persist=False)

    # ---------------- Construction ----------------

    def _build_ui(self) -> None:
        root = QVBoxLayout(self)
        root.setContentsMargins(0, self.titleBar.height(), 0, 0)
        root.setSpacing(0)
        banner_box = QHBoxLayout()
        banner_box.setContentsMargins(8, 0, 8, 0)
        self.banner = PairingBanner(self.controller)
        banner_box.addWidget(self.banner)
        self.standby_banner = StandbyBanner(self.controller)
        banner_box.addWidget(self.standby_banner)
        root.addLayout(banner_box)

        self.root_stack = QStackedWidget()
        root.addWidget(self.root_stack, 1)
        self.full_view = QWidget()
        outer = QVBoxLayout(self.full_view)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        row.addWidget(self._build_sidebar())
        row.addWidget(self._build_content(), 1)
        outer.addLayout(row, 1)
        # Barre pleine largeur sous la rangée : visible même quand le menu de gauche est replié.
        outer.addWidget(self._build_bottom_bar())
        self.root_stack.addWidget(self.full_view)
        self.compact_view = CompactView(self.controller)
        self.compact_view.exit_requested.connect(lambda: self.set_compact(False))
        self.root_stack.addWidget(self.compact_view)
        self.titleBar.setLayoutDirection(Qt.LayoutDirection.LeftToRight)  # la bibliothèque le suppose
        self.titleBar.raise_()

    def _build_sidebar(self) -> QWidget:
        self.sidebar = QWidget()
        self.sidebar.setFixedWidth(SIDEBAR_WIDTH)
        layout = QVBoxLayout(self.sidebar)
        layout.setContentsMargins(8, 4, 8, 8)
        layout.setSpacing(4)

        top = QHBoxLayout()
        top.setSpacing(6)
        self.nav_toggle_btn = icon_button(FluentIcon.MENU, _("Toggle navigation"), _("Toggle navigation"))
        self.nav_toggle_btn.clicked.connect(self._toggle_nav)
        top.addWidget(self.nav_toggle_btn)
        top.addStretch(1)
        layout.addLayout(top)
        layout.addSpacing(6)

        self.nav_buttons: dict[str, NavButton] = {}
        for index, (key, name, icon, _page) in enumerate(SECTIONS, start=1):
            title = _(name)
            button = NavButton(icon, title, True)
            button.EXPAND_WIDTH = 180
            button.setCompacted(False)
            set_accessible(button, title, _("{title} (Ctrl+{number})").format(title=title, number=index))
            button.clicked.connect(lambda _user, k=key: self.select_section(k))
            self.nav_buttons[key] = button
            layout.addWidget(button)
        layout.addStretch(1)
        return self.sidebar

    def _build_content(self) -> QWidget:
        self.content = QFrame()
        self.content.setObjectName("contentCard")
        # Les pages défilent : leur hauteur idéale ne doit pas empêcher de réduire la fenêtre.
        self.content.setSizePolicy(QSizePolicy.Policy.Preferred, QSizePolicy.Policy.Ignored)
        layout = QVBoxLayout(self.content)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        header = QHBoxLayout()
        header.setContentsMargins(16, 8, 12, 4)
        header.setSpacing(4)
        self.title_label = SubtitleLabel(_("Listen"))
        self.subtitle_label = PlainLabel(_("Not connected"), muted=True)
        self.refresh_btn = icon_button(FluentIcon.SYNC, _("Refresh"), _("Refresh status (Ctrl+R)"))
        self.refresh_btn.clicked.connect(self.controller.refresh)
        self.mini_btn = icon_button(FluentIcon.BACK_TO_WINDOW, _("Mini mode"), _("Mini mode (Ctrl+M)"))
        self.mini_btn.clicked.connect(lambda: self.set_compact(True))
        self.power_btn = icon_button(
            FluentIcon.POWER_BUTTON.colored(QColor("#c8102e"), QColor("#ff6b7d")), _("Standby"), _("Standby / Power")
        )
        self.power_btn.clicked.connect(lambda: self.controller.remote_key("POWER"))
        self.menu_btn = icon_button(FluentIcon.MORE, _("Main menu"), _("Main menu"))
        self.menu_btn.clicked.connect(self._open_main_menu)
        header.addWidget(self.title_label)
        header.addSpacing(10)
        header.addWidget(self.subtitle_label, 1, Qt.AlignmentFlag.AlignVCenter)
        header.addWidget(self.refresh_btn)
        header.addWidget(self.mini_btn)
        header.addWidget(self.power_btn)
        header.addWidget(self.menu_btn)
        layout.addLayout(header)

        self.section_stack = QStackedWidget()
        self.pages: dict[str, QWidget] = {}
        for key, _title, _icon, page_class in SECTIONS:
            self.pages[key] = page_class(self.controller)
            self.section_stack.addWidget(self.pages[key])
        layout.addWidget(self.section_stack, 1)
        return self.content

    def _build_bottom_bar(self) -> QWidget:
        bar = QWidget()
        bar.setObjectName("bottomBar")
        row = QHBoxLayout(bar)
        row.setContentsMargins(16, 6, 12, 8)
        row.setSpacing(8)
        self.dot = StatusDot()
        self.spinner = IndeterminateProgressRing(start=False)
        self.spinner.setFixedSize(14, 14)
        self.spinner.setStrokeWidth(2)
        # PlainLabel : le nom/état se raccourcit par « … » quand la fenêtre est étroite,
        # au lieu de repousser les boutons hors de la fenêtre.
        self.status_label = PlainLabel(_("Not connected"), muted=True)
        self.connect_btn = MainButton(_("Connect"))
        self.connect_btn.clicked.connect(self.controller.start_connection)
        self.disconnect_btn = TextButton(_("Disconnect"))
        self.disconnect_btn.clicked.connect(self.controller.disconnect_device)
        # Boutons collés juste à côté du nom (comme Linux) ; l'espace libre reste à droite.
        row.addWidget(self.dot)
        row.addWidget(self.spinner)
        row.addWidget(self.status_label)
        row.addWidget(self.connect_btn)
        row.addWidget(self.disconnect_btn)
        row.addStretch(1)
        return bar

    def _toggle_nav(self) -> None:
        """Replie ou déploie le menu de navigation de gauche (icônes seules ↔ icônes et texte)."""
        self._nav_compacted = not self._nav_compacted
        self.sidebar.setFixedWidth(SIDEBAR_COMPACT if self._nav_compacted else SIDEBAR_WIDTH)
        for button in self.nav_buttons.values():
            button.setCompacted(self._nav_compacted)

    def _open_main_menu(self) -> None:
        """Menu de l'application : choix de la langue et « À propos » (aligné sur Linux)."""
        menu = RoundMenu(parent=self)
        menu.addAction(Action(_("Language…"), triggered=self.open_language_dialog))
        menu.addAction(Action(_("About Stevie Control"), triggered=self.show_about))
        button = self.menu_btn
        menu.exec(button.mapToGlobal(button.rect().bottomRight()))

    def open_language_dialog(self) -> AskDialog:
        """Dialogue Fluent de choix de la langue (appliqué au prochain démarrage)."""
        dialog = AskDialog(_("Language"), _("Applies after restart"), None, self, close=_("Close"))
        codes = [AUTO, *LANGUAGES]
        combo = Combo(_("Language"))
        combo.setMaxVisibleItems(10)
        for code in codes:
            combo.addItem(LANGUAGES.get(code) or _("Automatic (system)"), userData=code)
        combo.setCurrentIndex(codes.index(self.controller.config.language))
        combo.currentIndexChanged.connect(self._on_language_chosen)
        dialog.combo = combo
        dialog.viewLayout.addWidget(combo)
        self._menu_dialog = dialog
        dialog.finished.connect(lambda _r: self._clear_menu_dialog(dialog))
        dialog.open()
        return dialog

    def _on_language_chosen(self) -> None:
        if self._menu_dialog is None:
            return
        try:
            self.controller.config.language = self._menu_dialog.combo.currentData()
        except OSError as exc:
            log.warning("Langue non enregistrée : %s", exc)
            self.controller.toast.emit(_("The language could not be saved."), "error")
            return
        self.controller.toast.emit(_("The new language will be used the next time you start the app."), "info")

    def show_about(self) -> AskDialog:
        """Dialogue Fluent « À propos » : nom, version, mention non officielle et licence."""
        version = _("Version {version}").format(version=ltr(__version__))
        body = "\n".join(
            [
                f"{APP_TITLE}  •  {version}",
                _("Unofficial app for the Philips TAV3000 “The Stevie” turntable"),
                _("This is an independent project. It is not made, approved or supported by Philips or TP Vision."),
                _("GNU GPL 3.0 or later"),
            ]
        )
        dialog = AskDialog(_("About Stevie Control"), body, None, self, close=_("Close"))
        self.about_labels = [dialog.body_label]
        self._menu_dialog = dialog
        dialog.finished.connect(lambda _r: self._clear_menu_dialog(dialog))
        dialog.open()
        return dialog

    def _clear_menu_dialog(self, dialog: AskDialog) -> None:
        if self._menu_dialog is dialog:
            self._menu_dialog = None
        dialog.deleteLater()

    def _on_theme_color(self, *_args) -> None:
        for button in self.nav_buttons.values():
            button.update()

    def _apply_theme(self) -> None:
        dark = isDarkTheme()
        self.banner.apply_theme(dark)
        self.standby_banner.apply_theme(dark)
        fill, line = ("rgba(255,255,255,0.04)", "rgba(255,255,255,0.08)") if dark else (
            "rgba(255,255,255,0.55)", "rgba(0,0,0,0.08)")
        self.content.setStyleSheet(
            f"#contentCard {{ background: {fill}; border-top: 1px solid {line}; "
            f"border-left: 1px solid {line}; border-top-left-radius: 8px; }}"
        )

    # ---------------- Affichage ----------------

    def _update_connection(self, *_args) -> None:
        ctl = self.controller
        linked = ctl.connection == "connected"
        ota = ctl.ota.is_active
        self.connect_btn.setVisible(ctl.connection == "disconnected")
        self.disconnect_btn.setVisible(ctl.connection != "disconnected")
        self.disconnect_btn.setText(_("Cancel") if ctl.connection == "connecting" else _("Disconnect"))
        self.connect_btn.setEnabled(not ota)
        self.disconnect_btn.setEnabled(not ota and ctl.connection != "disconnecting")
        self.dot.set_on(linked)
        self.dot.setVisible(not ctl.busy)
        self.spinner.setVisible(ctl.busy)
        if ctl.busy:
            self.spinner.start()
        else:
            self.spinner.stop()
        self.refresh_btn.setEnabled(ctl.controls_allowed)
        self.power_btn.setEnabled(ctl.controls_allowed)
        self._update_titles()

    def _on_ota_finished(self, outcome: str, message: str) -> None:
        self._update_connection()
        if self._compact or self._section != "device":  # sinon la page affiche déjà le résultat
            self.show_toast(message, {"success": "success", "failure": "error"}.get(outcome, "warning"))

    def _on_pairing(self, needed: bool) -> None:
        if needed:
            if self._pairing_dialog is None:
                self._pairing_dialog = PairingDialog(self.controller, self)
                self._pairing_dialog.show()
        elif self._pairing_dialog is not None:
            self._pairing_dialog.force_close()
            self._pairing_dialog.deleteLater()
            self._pairing_dialog = None
        if self._compact:
            self._fit_compact()

    def _fit_compact(self) -> None:
        """Taille du mode Mini, agrandie de la hauteur du ou des bandeaux affichés."""
        width = COMPACT_SIZE.width() - 16
        extra = 0
        if self.standby_banner.isVisible():
            extra += self.standby_banner.heightForWidth(width)
        self.resize(COMPACT_SIZE.width(), COMPACT_SIZE.height() + max(0, extra))

    def _update_titles(self) -> None:
        st = self.controller.state
        if self.controller.connected:
            label = _("Standby") if st.standby else source_label(st.source)
            text = f"{isolate(st.name or 'The Stevie')} • {isolate(label)}"
        else:
            text = _("Not connected")
        self.subtitle_label.setText(text)
        self.standby_banner.setVisible(self.controller.connected and st.standby and not self.controller.ota.is_active)
        if self._compact:
            self._fit_compact()

    def select_section(self, key: str) -> None:
        if key not in self.pages:
            return
        self._section = key
        for name, button in self.nav_buttons.items():
            button.setSelected(name == key)
        self.title_label.setText(next(_(title) for k, title, *_rest in SECTIONS if k == key))
        self.section_stack.setCurrentWidget(self.pages[key])

    def set_compact(self, compact: bool, persist: bool = True) -> None:
        """Passe en mode Mini, ou revient à la taille précédente de la vue complète."""
        if compact == self._compact:
            return
        self._compact = compact
        self.banner.label.setText(pairing_text(short=compact))
        if compact:
            self._full_maximized = self.isMaximized()
            if self._full_maximized:
                self._full_size = self.normalGeometry().size()
                self.showNormal()
            else:
                self._full_size = self.size()
            self.root_stack.setCurrentWidget(self.compact_view)
            self.setMinimumSize(COMPACT_SIZE.width() - 20, COMPACT_SIZE.height() - 20)
            self._fit_compact()
        else:
            self.root_stack.setCurrentWidget(self.full_view)
            self.resize(self._full_size.expandedTo(FULL_MINIMUM))
            self.setMinimumSize(FULL_MINIMUM)
            if self._full_maximized:
                self.showMaximized()
        self.titleBar.maxBtn.setVisible(not compact)
        self.titleBar.setDoubleClickEnabled(not compact)
        if persist:
            try:
                self.controller.config.compact_mode = compact
            except OSError as exc:
                log.warning("Configuration non enregistrée : %s", exc)

    def show_toast(self, message: str, level: str = "info") -> None:
        self._bars = [(text, bar) for text, bar in self._bars if not bar.isHidden()]
        if any(text == message for text, _bar in self._bars):
            return
        bar = Toast(message, level, self)
        bar.show()
        entry = (message, bar)
        self._bars.append(entry)
        bar.closedSignal.connect(lambda: entry in self._bars and self._bars.remove(entry))

    def show_help(self, _reason: str = "") -> None:
        """Aide affichée quand la platine est introuvable."""
        if self._help is not None:
            return
        if self._compact:
            title, text = _("Turntable not found"), _(HELP_TEXT_SHORT)
        else:
            title, text = _("Turntable not found / Pairing required"), _(HELP_TEXT)
        dialog = AskDialog(title, text.format(key=ltr(PLAY_PAUSE_GLYPH)), _("Try again"), self, close=_("Close"))
        dialog.yesSignal.connect(self.controller.start_connection)
        dialog.finished.connect(self._on_help_closed)
        self._help = dialog
        dialog.open()

    def _on_help_closed(self, _result: int) -> None:
        if self._help is not None:
            self._help.deleteLater()
            self._help = None

    # ---------------- Clavier ----------------

    def eventFilter(self, obj: QObject, event: QEvent) -> bool:
        if event.type() == QEvent.Type.MouseButtonPress:
            self._keyboard_nav = False
        elif event.type() == QEvent.Type.KeyPress and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            self._keyboard_nav = True
        # Filtre de toute l'application : la touche est prise avant le bouton qui a le focus.
        if event.type() in (QEvent.Type.KeyPress, QEvent.Type.KeyRelease) and isinstance(obj, QWidget):
            if obj.window() is self and self._shortcuts_allowed() and self._handle_key(event):
                return True
        return super().eventFilter(obj, event)

    def _shortcuts_allowed(self) -> bool:
        if QApplication.activeModalWidget() is not None or QApplication.activePopupWidget() is not None:
            return False
        # Les dialogues de qfluentwidgets sont des enfants de la fenêtre, pas des fenêtres modales.
        if any(dialog.isVisible() for dialog in self.findChildren(QDialog)):
            return False
        focus = QApplication.focusWidget()
        if isinstance(focus, QComboBox):
            return not focus.isEditable()
        return not isinstance(focus, (QLineEdit, QTextEdit, QPlainTextEdit, QAbstractSpinBox))

    def _space_is_for_focus(self) -> bool:
        """Vrai si Espace doit actionner le contrôle choisi avec Tab.

        Après un clic, le bouton garde le focus (ou le passe à son voisin s'il disparaît) sans que
        l'utilisateur l'ait voulu : Espace reste alors le raccourci de lecture/pause.
        """
        return self._keyboard_nav and isinstance(QApplication.focusWidget(), (QAbstractButton, QComboBox))

    @staticmethod
    def _digit(event: QKeyEvent) -> int:
        """Chiffre de la touche, même sans Maj sur un clavier AZERTY (code physique 2 = touche 1)."""
        if Qt.Key.Key_1 <= event.key() <= Qt.Key.Key_9:
            return event.key() - Qt.Key.Key_0
        shift = event.modifiers() & Qt.KeyboardModifier.ShiftModifier
        code = event.nativeScanCode()
        return code - 1 if not shift and 2 <= code <= 10 else 0

    def _handle_key(self, event: QKeyEvent) -> bool:
        """Exécute le raccourci ; vrai si la touche est consommée (appui et relâchement)."""
        press = event.type() == QEvent.Type.KeyPress
        first = press and not event.isAutoRepeat()
        key, mods = event.key(), event.modifiers()
        ctl = self.controller
        if mods & (Qt.KeyboardModifier.AltModifier | Qt.KeyboardModifier.MetaModifier):
            return False

        if mods & Qt.KeyboardModifier.ControlModifier:
            digit = self._digit(event)
            if key == Qt.Key.Key_M:
                if first:
                    self.set_compact(not self._compact)
            elif key == Qt.Key.Key_R:
                if first:
                    ctl.refresh()
            elif 1 <= digit <= len(SECTIONS):
                if first:
                    self.set_compact(False)
                    self.select_section(SECTIONS[digit - 1][0])
            else:
                return False
            return True

        if not ctl.controls_allowed:
            return False
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down) and isinstance(QApplication.focusWidget(), QAbstractSlider):
            return False  # les flèches règlent le curseur choisi
        if key == Qt.Key.Key_Space and self._space_is_for_focus():
            return False
        if key in (Qt.Key.Key_Plus, Qt.Key.Key_Equal, Qt.Key.Key_Up):
            if press:
                ctl.nudge_volume(+1)
        elif key in (Qt.Key.Key_Minus, Qt.Key.Key_Down):
            if press:
                ctl.nudge_volume(-1)
        elif key == Qt.Key.Key_M:
            if first:
                ctl.toggle_mute()
        elif key == Qt.Key.Key_Space:
            if first:
                ctl.playback(PLAYBACK_PLAY_PAUSE)
        elif 1 <= (digit := self._digit(event)) <= 4:
            if first and digit <= len(ctl.state.sources):
                ctl.set_source(ctl.state.sources[digit - 1])
        else:
            return False
        return True

    # ---------------- Fermeture ----------------

    def closeEvent(self, event: QCloseEvent) -> None:
        if self.controller.ota.is_active:
            self.show_toast(_("A firmware update is in progress. Please wait or cancel it."), "warning")
            event.ignore()
            return
        self.closing.emit()
        QApplication.instance().removeEventFilter(self)
        self.hide()  # la fermeture de la liaison peut durer quelques secondes
        self.controller.shutdown()
        event.accept()
        QApplication.instance().quit()


# ---------------- Lancement ----------------


def follow_system_theme(app: QApplication) -> None:
    hints = app.styleHints()

    def apply() -> None:
        setTheme(Theme.DARK if hints.colorScheme() == Qt.ColorScheme.Dark else Theme.LIGHT)
        setThemeColor(system_accent())  # suit la couleur d'accentuation du système, même si elle change

    hints.colorSchemeChanged.connect(apply)
    apply()


class Capture(QObject):
    """Enregistre une image de chaque section et du mode Mini, en clair puis en sombre, puis quitte."""

    STEP_MS = 450  # laisse finir les animations

    def __init__(self, window: MainWindow, folder: Path) -> None:
        super().__init__(window)
        self._window = window
        self._folder = folder
        self._folder.mkdir(parents=True, exist_ok=True)
        window.setMicaEffectEnabled(False)  # sinon le fond des images serait transparent
        views = [view for section, *_rest in SECTIONS for view in self._views(section)] + ["mini"]
        self._todo = [(theme, view) for theme in (Theme.LIGHT, Theme.DARK) for view in views]
        self._prepare()

    @staticmethod
    def _views(section: str) -> list[str]:
        if section != "broadcast":
            return [section]
        return [f"{section}-{tab}" for tab, _label in BROADCAST_TABS]

    @staticmethod
    def _back(theme: Theme) -> QColor:
        return QColor(32, 32, 32) if theme == Theme.DARK else QColor(240, 244, 249)

    def _prepare(self) -> None:
        if not self._todo:
            self._window.close()
            return
        theme, view = self._todo[0]
        if isDarkTheme() != (theme == Theme.DARK):
            setTheme(theme)
        self._window.setBackgroundColor(self._back(theme))
        section, _dash, tab = view.partition("-")
        self._window.set_compact(section == "mini", persist=False)
        self._window.select_section(section)
        if tab:
            self._window.pages[section].show_tab(tab)
        QTimer.singleShot(self.STEP_MS, self, self._save)

    def _save(self) -> None:
        theme, view = self._todo.pop(0)
        prefix = "sombre" if theme == Theme.DARK else "clair"
        shot = self._window.grab()
        image = QPixmap(shot.size())  # fond opaque : la fenêtre est translucide sous Windows 11
        image.setDevicePixelRatio(shot.devicePixelRatio())
        image.fill(self._back(theme))
        painter = QPainter(image)
        painter.drawPixmap(0, 0, shot)
        painter.end()
        image.save(str(self._folder / f"{prefix}-{view}.png"))
        self._prepare()


def parse_args(parser: argparse.ArgumentParser, argv: list[str] | None) -> argparse.Namespace:
    """Lit les options ; sans console (cas du .exe), l'aide et les erreurs vont dans app.log."""
    if sys.stdout is not None and sys.stderr is not None:
        return parser.parse_args(argv)
    text = io.StringIO()
    try:
        with contextlib.redirect_stdout(text), contextlib.redirect_stderr(text):
            return parser.parse_args(argv)
    except SystemExit:
        log.info("Ligne de commande :\n%s", text.getvalue().rstrip())
        raise


def main(argv: list[str] | None = None) -> int:
    folder = DATA_DIR
    setup_logging(folder)
    i18n.setup(saved_language())
    parser = argparse.ArgumentParser(description=_("Control the Philips TAV3000 “The Stevie” turntable"))
    parser.add_argument("--no-autoconnect", action="store_true", help=_("Do not connect automatically at startup"))
    parser.add_argument("--smoke-test", action="store_true", help=_("Build the window, then quit"))
    parser.add_argument("--capture", metavar=_("FOLDER"), help=_("Save a screenshot of each view, then quit"))
    args = parse_args(parser, argv)
    testing = args.smoke_test or args.capture is not None

    if sys.platform == "win32":
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_ID)
    app = QApplication.instance() or QApplication(sys.argv[:1])
    app.setApplicationName(APP_TITLE)
    app.setWindowIcon(app_icon())
    app.setQuitOnLastWindowClosed(False)  # closeEvent quitte lui-même, une fois la liaison coupée

    # Les vues de contrôle ne doivent pas toucher à la configuration de l'utilisateur.
    scratch = tempfile.TemporaryDirectory(prefix="stevie-") if testing else None
    config = ConfigStore(Path(scratch.name) / "config.json") if scratch else ConfigStore()
    i18n.setup(config.language)
    apply_language(app)

    instance = None
    if not testing:
        instance = SingleInstance(folder)
        if not instance.acquire():
            if not instance.blocked:
                return 0
            log.warning("L'autre instance garde le verrou sans répondre")
            QMessageBox.warning(None, APP_TITLE, _(SHARED_LINK_HINT))
            return 1

    follow_system_theme(app)  # applique aussi la couleur d'accentuation du système
    controller = Controller(config)
    window = MainWindow(controller)
    window.show()
    if instance is not None:
        instance.attach(window)
        window.closing.connect(instance.stop_answering)
    if args.capture is not None:
        QTimer.singleShot(0, window, lambda: Capture(window, Path(args.capture)))
    elif args.smoke_test:
        if sys.stdout is not None:
            print("SMOKE_TEST_ACTIVATED", flush=True)
        QTimer.singleShot(300, window, window.close)
    elif not args.no_autoconnect:
        QTimer.singleShot(0, controller, controller.start_connection)
    log.info("Démarrage (langue : %s)", i18n.current_language())
    try:
        return app.exec()
    finally:
        controller.shutdown()  # sans effet si la fenêtre l'a déjà fait
        if instance is not None:
            instance.release()
        if scratch is not None:
            scratch.cleanup()


if __name__ == "__main__":
    sys.exit(main())
