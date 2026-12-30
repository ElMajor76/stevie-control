"""Section Platine : informations, FOTA et mise à jour OTA."""

from __future__ import annotations

import logging
import threading
from pathlib import Path

from PySide6.QtCore import Qt, Signal
from PySide6.QtWidgets import QFileDialog, QGridLayout, QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    FluentIcon,
    IconWidget,
    InfoBarIcon,
    ProgressBar,
    SimpleCardWidget,
)

from ... import __version__, fota
from ...fota import (
    FotaCheckResult,
    check_latest_firmware,
    download_firmware,
    infer_version_from_filename,
    parse_strict_version,
    read_firmware_file,
    validate_firmware_image,
)
from ...i18n import AUTO, LANGUAGES, N_, _, ngettext
from ..language import isolate, ltr
from ..widgets import (
    AskDialog,
    Card,
    Combo,
    ConsentRow,
    MainButton,
    MutedLabel,
    TextButton,
    WrapLabel,
    format_percent,
    heading,
    scroll_wrap,
)

log = logging.getLogger("philips_stevie")

APP_NAME = "Stevie Control"
UNOFFICIAL_NOTICE = N_("Unofficial app for the Philips TAV3000 “The Stevie” turntable")

DEFAULT_MODEL = "Philips TAV3000 (The Stevie)"
OUTCOMES = {
    "success": (InfoBarIcon.SUCCESS, N_("Update successful")),
    "failure": (InfoBarIcon.ERROR, N_("Update failed")),
    "unverified": (InfoBarIcon.WARNING, N_("Result not verified")),
}


def _plain(label):
    """Les textes viennent parfois de la platine, du serveur ou d'un nom de fichier : jamais de HTML."""
    label.setTextFormat(Qt.TextFormat.PlainText)
    return label


class DevicePage(QWidget):
    """Informations de la platine et mise à jour de son firmware."""

    _check_done = Signal(object, object)  # résultat, exception (depuis un thread)
    _download_progress = Signal(int)
    _download_done = Signal(object, object, object)  # chemin, résultat FOTA, exception

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setObjectName("DevicePage")
        self.controller = controller
        self._last_result: FotaCheckResult | None = None
        self._checking = False
        self._downloading = False
        self._dialog: AskDialog | None = None
        self._check_agreed = False  # accord pour contacter le serveur, valable jusqu'à la fermeture
        self._firmware_ui = fota.FIRMWARE_UPDATE_ENABLED

        self._build_ui()
        self._check_done.connect(self._on_check_done)
        self._download_progress.connect(self._on_download_progress)
        self._download_done.connect(self._on_download_done)
        controller.state_changed.connect(self._show_info)
        controller.connection_changed.connect(self._on_link_changed)
        if self._firmware_ui:
            controller.controls_enabled.connect(self._sync_buttons)
            controller.ota_progress.connect(self._on_ota_progress)
            controller.ota_finished.connect(self._on_ota_finished)
        self._show_info()
        self._sync_buttons()

    # ---------------- Construction ----------------

    def _build_ui(self) -> None:
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        body = QWidget()
        layout = QVBoxLayout(body)
        layout.setContentsMargins(16, 10, 16, 10)
        layout.setSpacing(8)

        layout.addWidget(heading(_("Turntable information")))
        card = SimpleCardWidget()
        grid = QGridLayout(card)
        grid.setContentsMargins(12, 10, 12, 10)
        grid.setHorizontalSpacing(18)
        grid.setVerticalSpacing(6)
        grid.setColumnStretch(0, 2)
        grid.setColumnStretch(1, 5)
        self.model_label = self._info_row(grid, _("Model"), DEFAULT_MODEL)
        self.mac_label = self._info_row(grid, _("Bluetooth address"), _("Not connected"))
        self.fw_label = self._info_row(grid, _("Detailed versions"), "—")
        self.fw_short_label = self._info_row(grid, _("Firmware version"), "—")
        self._info_row(grid, _("Pairing"), _("Press Play/Pause ({key}) on the turntable.").format(key=ltr("▶||")))
        layout.addWidget(card)

        if self._firmware_ui:
            layout.addSpacing(4)
            layout.addWidget(heading(_("Firmware update")))
            layout.addWidget(self._build_firmware_card())
        layout.addSpacing(4)
        layout.addWidget(heading(_("App")))
        layout.addWidget(self._build_app_card())
        outer.addWidget(scroll_wrap(body))

    def _build_app_card(self) -> Card:
        card = Card((12, 10, 12, 10), spacing=10)
        codes = [AUTO, *LANGUAGES]
        self.language_combo = Combo(_("Language"))
        self.language_combo.setFixedWidth(210)
        self.language_combo.setMaxVisibleItems(10)
        for code in codes:
            self.language_combo.addItem(LANGUAGES.get(code) or _("Automatic (system)"), userData=code)
        self.language_combo.setCurrentIndex(codes.index(self.controller.config.language))
        self.language_combo.currentIndexChanged.connect(self._on_language)
        row, _label = self._action_row(_("Language"), _("Applies after restart"), self.language_combo)
        card.add(row)

        about = QWidget()
        texts = QVBoxLayout(about)
        texts.setContentsMargins(0, 0, 0, 0)
        texts.setSpacing(2)
        version = _("Version {version}").format(version=ltr(__version__))
        texts.addWidget(WrapLabel(f"{APP_NAME}  •  {version}", strong=True))
        self.about_labels = [
            MutedLabel(text, wrap=True)
            for text in (
                _(UNOFFICIAL_NOTICE),
                _("This is an independent project. It is not made, approved or supported by Philips or TP Vision."),
                _("GNU GPL 3.0 or later"),
            )
        ]
        for label in self.about_labels:
            texts.addWidget(label)
        card.add(about)
        return card

    def _on_language(self, _index: int) -> None:
        try:
            self.controller.config.language = self.language_combo.currentData()
        except OSError as exc:
            log.warning("Langue non enregistrée : %s", exc)
            self._toast(_("The language could not be saved."), "error")
            return
        self._toast(_("The new language will be used the next time you start the app."), "info")

    def _build_firmware_card(self) -> Card:
        fw_card = Card((12, 10, 12, 10), spacing=10)
        warning = QWidget()
        warning_row = QHBoxLayout(warning)
        warning_row.setContentsMargins(0, 0, 0, 0)
        warning_row.setSpacing(10)
        warning_icon = IconWidget(InfoBarIcon.WARNING)
        warning_icon.setFixedSize(18, 18)
        self.warning_label = WrapLabel(_(fota.FIRMWARE_WARNING))
        warning_row.addWidget(warning_icon, 0, Qt.AlignmentFlag.AlignTop)
        warning_row.addWidget(self.warning_label, 1)
        fw_card.add(warning)

        self.check_btn = TextButton(FluentIcon.SYNC, _("Check"))
        self.check_btn.clicked.connect(self.ask_check)
        row, self.fota_status_label = self._action_row(
            _("Official Philips server"), _("Click “Check” to look for updates."), self.check_btn
        )
        fw_card.add(row)

        self.install_btn = MainButton(FluentIcon.DOWNLOAD, _("Download and install"))
        self.install_btn.clicked.connect(self.download_and_install)
        self.notes_row, self.notes_label = self._action_row(_("What’s new"), "", self.install_btn)
        self.notes_row.hide()
        fw_card.add(self.notes_row)

        self.local_btn = TextButton(FluentIcon.FOLDER, _("Choose…"))
        self.local_btn.clicked.connect(self.choose_local_file)
        row, _label = self._action_row(
            _("Local firmware file"),
            _("Official .bin or .ufw file for TAV3000 (size, CRC32 and model are checked)."),
            self.local_btn,
        )
        fw_card.add(row)

        # Transfert en cours, puis résultat.
        self.ota_box = QWidget()
        ota_layout = QVBoxLayout(self.ota_box)
        ota_layout.setContentsMargins(0, 4, 0, 0)
        ota_layout.setSpacing(6)
        head = QHBoxLayout()
        self.outcome_icon = IconWidget(InfoBarIcon.INFORMATION)
        self.outcome_icon.setFixedSize(16, 16)
        self.ota_title = WrapLabel("", strong=True)
        self.percent_label = BodyLabel(format_percent(0))
        head.addWidget(self.outcome_icon)
        head.addWidget(self.ota_title, 1)
        head.addWidget(self.percent_label)
        ota_layout.addLayout(head)
        self.ota_bar = ProgressBar()
        self.ota_bar.setRange(0, 100)
        ota_layout.addWidget(self.ota_bar)
        self.ota_status_label = _plain(BodyLabel(""))
        self.ota_status_label.setWordWrap(True)
        ota_layout.addWidget(self.ota_status_label)
        self.cancel_btn = TextButton(FluentIcon.CLOSE, _("Cancel update"))
        self.cancel_btn.clicked.connect(self.controller.cancel_ota)
        ota_layout.addWidget(self.cancel_btn, 0, Qt.AlignmentFlag.AlignRight)
        self.ota_box.hide()
        fw_card.add(self.ota_box)
        return fw_card

    def _info_row(self, grid: QGridLayout, title: str, value: str) -> BodyLabel:
        row = grid.rowCount()
        name = MutedLabel(title, wrap=True)
        label = _plain(BodyLabel(value))
        label.setWordWrap(True)
        label.setTextInteractionFlags(Qt.TextInteractionFlag.TextSelectableByMouse)
        grid.addWidget(name, row, 0, Qt.AlignmentFlag.AlignVCenter)
        grid.addWidget(label, row, 1)
        return label

    def _action_row(self, title: str, text: str, button: QWidget) -> tuple[QWidget, MutedLabel]:
        row = QWidget()
        layout = QHBoxLayout(row)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(12)
        texts = QVBoxLayout()
        texts.setSpacing(1)
        texts.addWidget(WrapLabel(title))
        label = MutedLabel(text, wrap=True)
        texts.addWidget(label)
        layout.addLayout(texts, 1)
        layout.addWidget(button, 0, Qt.AlignmentFlag.AlignVCenter)
        return row, label

    # ---------------- Affichage ----------------

    @property
    def _ota_busy(self) -> bool:
        ota = self.controller.ota
        return ota.is_active or ota.is_verifying

    def _show_info(self) -> None:
        st = self.controller.state
        self.model_label.setText(isolate(st.name or DEFAULT_MODEL))
        if self.controller.connected:
            mac = ltr(st.mac or "—")
        else:
            mac = _("Restarting…") if self.controller.ota.is_verifying else _("Not connected")
        self.mac_label.setText(mac)
        self.fw_label.setText(ltr(st.fw_all.replace("\n", "  •  ") or "—"))
        self.fw_short_label.setText(ltr(st.fw_short or "—"))

    def _on_link_changed(self, _value: str) -> None:
        self._show_info()
        self._sync_buttons()

    def _sync_buttons(self, *_args) -> None:
        if not self._firmware_ui:
            return
        idle = not self._ota_busy
        ready = self.controller.connected and idle and not self._downloading
        self.check_btn.setEnabled(idle and not self._checking)
        self.install_btn.setEnabled(ready)
        self.local_btn.setEnabled(ready)
        self.cancel_btn.setVisible(self.controller.ota.can_cancel)

    def _show_transfer(self, title: str, text: str, percent: int) -> None:
        self.ota_box.show()
        self.outcome_icon.hide()
        self.ota_title.setText(title)
        self.ota_status_label.setText(text)
        self.ota_bar.show()
        self.percent_label.show()
        self._set_percent(percent)

    def _set_percent(self, percent: int) -> None:
        percent = max(0, min(100, percent))
        self.ota_bar.setValue(percent)
        self.percent_label.setText(format_percent(percent))

    def _open_dialog(
        self, title: str, text: str, yes: str | None, no: str, consent: str | None = None
    ) -> AskDialog:
        """Question ; avec `consent`, l'action reste grisée tant que la case n'est pas cochée."""
        dialog = AskDialog(title, text, yes, self.window(), close=no)
        dialog.consent = None
        if consent is not None:
            dialog.consent = ConsentRow(consent)
            dialog.viewLayout.addWidget(dialog.consent)
            dialog.yesButton.setEnabled(False)
            dialog.consent.box.toggled.connect(dialog.yesButton.setEnabled)
        dialog.prefer_cancel()  # Entrée ne doit pas lancer une mise à jour
        self._dialog = dialog

        def closed(_result: int) -> None:
            if self._dialog is dialog:
                self._dialog = None
            dialog.deleteLater()

        dialog.finished.connect(closed)
        dialog.open()
        return dialog

    def _toast(self, message: str, level: str = "warning") -> None:
        self.controller.toast.emit(message, level)

    # ---------------- Serveur Philips ----------------

    def ask_check(self) -> None:
        """Bouton « Vérifier » : demande l'accord une fois par session avant de contacter le serveur."""
        st = self.controller.state
        if not (st.mac or self.controller.config.last_mac) or not (st.fw_short or st.fw_all):
            self._toast(_("Connect the turntable first to read its firmware version."))
            return
        if self._check_agreed:
            self.check_firmware()
            return
        dialog = self._open_dialog(_("Check for updates?"), _(fota.FIRMWARE_CHECK_NOTICE), _("Continue"), _("Cancel"))
        dialog.yesSignal.connect(self._on_check_agreed)

    def _on_check_agreed(self) -> None:
        self._check_agreed = True
        self.check_firmware()

    def check_firmware(self) -> None:
        st = self.controller.state
        mac = st.mac or self.controller.config.last_mac
        version = st.fw_short or st.fw_all
        if not mac or not version:
            self._toast(_("Connect the turntable first to read its firmware version."))
            return
        self._checking = True
        self._sync_buttons()
        self.fota_status_label.setText(_("Contacting the official Philips server…"))
        self.notes_row.hide()

        def work() -> None:
            try:
                result, error = check_latest_firmware(mac=mac, current_version=version, model_name="TAV3000"), None
            except Exception as exc:
                result, error = None, exc
            self._emit(self._check_done, result, error)

        threading.Thread(target=work, daemon=True).start()

    @staticmethod
    def _emit(signal, *args) -> None:
        try:
            signal.emit(*args)
        except RuntimeError:
            pass  # la fenêtre a été fermée entre-temps

    def _on_check_done(self, result: FotaCheckResult | None, error: Exception | None) -> None:
        self._checking = False
        self._sync_buttons()
        if result is None:
            self.fota_status_label.setText(_("Error: {error}").format(error=error))
            return
        self._last_result = result
        self.notes_row.setVisible(result.update_available)
        if result.update_available:
            self.fota_status_label.setText(
                _("Update available: {latest} (current: {current})").format(
                    latest=ltr(result.latest_version), current=ltr(result.current_version)
                )
            )
            self.notes_label.setText(result.whats_new or _("Official Philips update."))
        else:
            self.fota_status_label.setText(
                _("Up to date ({version}): {message}").format(
                    version=ltr(result.current_version), message=result.message
                )
            )

    def download_and_install(self) -> None:
        result = self._last_result
        if not result or not result.download_url or self._ota_busy or self._downloading:
            return
        self._downloading = True
        self._show_transfer(_("Download"), _("Downloading the official firmware…"), 0)
        self._sync_buttons()

        def work() -> None:
            try:
                path, error = download_firmware(
                    result.download_url,
                    expected_md5=result.md5_hash,
                    on_progress=lambda _done, _total, pct: self._emit(self._download_progress, pct),
                ), None
            except Exception as exc:
                path, error = None, exc
            self._emit(self._download_done, path, result, error)

        threading.Thread(target=work, daemon=True).start()

    def _on_download_progress(self, percent: int) -> None:
        if self._downloading and not self._ota_busy:  # sinon la barre montre le transfert vers la platine
            self._set_percent(percent)

    def _on_download_done(self, path: Path | None, result: FotaCheckResult, error: Exception | None) -> None:
        self._downloading = False
        self._sync_buttons()
        if self._ota_busy:
            self._toast(_("Download finished. An update is already in progress; start the installation again afterwards."))
            return
        self.ota_box.hide()
        if path is None:
            self._toast(_("Download failed: {error}").format(error=error), "error")
            return
        self.confirm_and_start(path, result.latest_version, result.md5_hash)

    # ---------------- Installation ----------------

    def choose_local_file(self) -> None:
        if not self.controller.connected:
            self._toast(_("Connect the turntable before starting an update."))
            return
        path, _filter = QFileDialog.getOpenFileName(
            self.window(),
            _("Choose a Philips firmware file (.bin / .ufw)"),
            "",
            _("Philips firmware") + " (*.bin *.ufw)",
        )
        if path:
            self.confirm_and_start(Path(path), None)

    def confirm_and_start(self, path: Path, target_version: str | None, official_md5: str | None = None) -> None:
        """Contrôle l'image, puis demande confirmation. Rien n'est envoyé avant l'accord."""
        if not self._firmware_ui:
            return
        if not self.controller.connected:
            self._toast(_("Turntable disconnected."))
            return
        if self._ota_busy:
            self._toast(_("A firmware update is already in progress."))
            return
        try:
            check = validate_firmware_image(read_firmware_file(path), official_md5)
        except OSError as exc:
            self._toast(_("The file could not be read: {error}").format(error=exc), "error")
            return
        except ValueError as exc:
            self._show_refused(str(exc))
            return
        version = parse_strict_version(target_version) if target_version else infer_version_from_filename(path)
        if version is None:
            self._show_refused(
                _("Unknown firmware version. Keep the original name of the official file, which contains it (for example “_V55_”).")
            )
            return
        checksum = (
            _("MD5: {md5} (verified with the Philips server)")
            if check.md5_verified
            else _("MD5: {md5} (not verified by the Philips server)")
        )
        size = f"{check.size:,}".replace(",", "\u202f")
        lines = [
            _("File: {name}").format(name=isolate(path.name)),
            ngettext("Size: {size} byte", "Size: {size} bytes", check.size).format(size=ltr(size)),
            checksum.format(md5=ltr(check.md5)),
            _("Target version: {version}").format(version=ltr(version)),
            *(_("Warning: {message}").format(message=warning) for warning in check.warnings),
        ]
        if version == parse_strict_version(self.controller.state.fw_short):
            lines.append(
                _(
                    "This version is already installed, so comparing versions cannot prove that the update succeeded."
                )
            )
        lines += ["", _("Do NOT turn off the turntable or Bluetooth until the transfer is complete.")]
        dialog = self._open_dialog(
            _("Install this firmware update?"),
            "\n".join(lines),
            _("Install now"),
            _("Cancel"),
            consent=_(fota.FIRMWARE_CONFIRM),
        )
        dialog.yesSignal.connect(lambda: self.start_transfer(path, version, official_md5, check.md5))

    def _show_refused(self, reason: str) -> None:
        self._open_dialog(_("Firmware rejected"), _("{reason}\n\nNothing was sent to the turntable.").format(reason=reason), None, _("Close"))

    def start_transfer(
        self,
        path: Path,
        version: str | None,
        official_md5: str | None = None,
        expected_md5: str | None = None,
    ) -> None:
        # Si un transfert est déjà en cours, le contrôleur refuse et l'affichage du premier reste intact.
        if self._ota_busy:
            self.controller.start_ota(path, version, official_md5, expected_md5)
            return
        self._show_transfer(_("Update in progress"), _("Preparing the transfer…"), 0)
        if not self.controller.start_ota(path, version, official_md5, expected_md5):
            self.ota_box.hide()
        self._sync_buttons()

    def _on_ota_progress(self, percent: int, text: str) -> None:
        if not self._ota_busy:
            return  # la session vient de finir : son résultat arrive
        verifying = self.controller.ota.is_verifying
        self._show_transfer(_("Verification") if verifying else _("Update in progress"), text, percent)
        self._sync_buttons()

    def _on_ota_finished(self, outcome: str, message: str) -> None:
        icon, title = OUTCOMES.get(outcome, OUTCOMES["failure"])
        self.ota_box.show()
        self.outcome_icon.setIcon(icon)
        self.outcome_icon.show()
        self.ota_title.setText(_(title))
        self.ota_status_label.setText(message)
        self.ota_bar.hide()
        self.percent_label.hide()
        self._show_info()
        self._sync_buttons()
