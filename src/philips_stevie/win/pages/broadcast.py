"""Section Diffusion : Auracast™ RX/TX, sortie Bluetooth et LE Audio."""

from __future__ import annotations

import time

from PySide6.QtCore import QObject, Qt, Signal
from PySide6.QtWidgets import QStackedWidget, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon, IconWidget, PasswordLineEdit

from ...i18n import _
from ...protocol import (
    AURACAST_TX_STOP_GUARD_S,
    AuracastBroadcastEntry,
    BtOutDeviceEntry,
    cmd_auracast_rx_cur_name,
    cmd_auracast_rx_list,
    cmd_auracast_rx_scan,
    cmd_auracast_rx_select,
    cmd_bt_out_connect,
    cmd_bt_out_disconnect,
    cmd_bt_out_unpair,
    cmd_get_auracast_tx_mode,
    cmd_get_bt_out_discover,
    cmd_get_bt_out_paired,
    cmd_set_auracast_tx_mode,
    cmd_set_auracast_tx_passwd,
    cmd_set_auracast_tx_start_stop,
    cmd_set_bt_out_ctrl,
    cmd_set_le_audio,
)
from ..language import isolate, ltr
from ..widgets import (
    LOCK_ICON,
    AskDialog,
    Card,
    ChoicePills,
    MainButton,
    MutedLabel,
    PageBase,
    SettingRow,
    StateSwitch,
    TextButton,
    heading,
    icon_button,
    plain_name,
    scroll_wrap,
)

BROADCAST_TABS: list[tuple[str, str]] = [
    ("aura_rx", "Auracast™ RX"),
    ("aura_tx", "Auracast™ TX"),
    ("bt_out", "BT Out"),
    ("le_audio", "LE Audio"),
]

# Un arrêt confirmé a déjà été suivi d'une diffusion encore active environ 8 s plus tard.
TX_STOP_REREAD_MS = (2000, 9000)


class PasswordDialog(AskDialog):
    """Mot de passe d'un flux Auracast™ protégé."""

    def __init__(self, stream: str, wrong: bool, parent: QWidget) -> None:
        body = (
            _("Incorrect password for “{name}”. Please try again:").format(name=isolate(stream))
            if wrong
            else _("The broadcast “{name}” is protected. Enter the password:").format(name=isolate(stream))
        )
        super().__init__(_("Auracast™ password"), body, _("Join"), parent)
        self.password = PasswordLineEdit(self.widget)
        self.password.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.password.setMaxLength(16)
        self.password.setAccessibleName(_("Broadcast password"))
        self.viewLayout.addWidget(self.password)
        self.yesButton.setEnabled(False)
        self.password.textChanged.connect(lambda text: self.yesButton.setEnabled(bool(text)))
        self.password.returnPressed.connect(self.yesButton.click)
        self.password.setFocus()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.password.setFocus()


class RowList(QObject):
    """Lignes d'une liste d'appareils ou de flux, refaites seulement si le contenu change."""

    def __init__(self, card: Card, empty_text: str, make_row) -> None:
        super().__init__(card)
        self._card = card
        self._empty_text = empty_text
        self._make_row = make_row
        self._items: list | None = None
        self.rows: list[SettingRow] = []

    def sync(self, items: list) -> None:
        if items == self._items:
            return
        self._items = list(items)
        for row in self.rows:
            self._card.box.removeWidget(row)
            row.hide()
            row.deleteLater()
        self.rows = [self._make_row(i) for i in items] or [SettingRow(self._empty_text, muted=True)]
        for row in self.rows:
            self._card.add(row)


class BroadcastPage(PageBase):
    """Réception et émission Auracast™, BT Out et LE Audio."""

    dialog_opened = Signal(object)

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(controller, parent)
        self._tx_stopped_at: float | None = None
        self._pending: AuracastBroadcastEntry | None = None
        self._scan_text: str | None = None  # suivi du scan, prioritaire sur l'état du flux
        self._password_shown = ""
        self.dialog: AskDialog | None = None

        tabs_box = QVBoxLayout()
        tabs_box.setContentsMargins(16, 10, 16, 6)
        self.tabs = ChoicePills(BROADCAST_TABS, columns=(4, 2), min_cell=100, height=32)
        self.tabs.setMaximumWidth(608)
        self.tabs.setAccessibleName(_("Broadcast view"))
        self.tabs.picked.connect(self.show_tab)
        tabs_box.addWidget(self.tabs)
        self.outer.addLayout(tabs_box)
        self.stack = QStackedWidget()
        self.outer.addWidget(self.stack, 1)

        self._build_rx()
        self._build_tx()
        self._build_bt_out()
        self._build_le_audio()
        self.show_tab("aura_rx")
        controller.event.connect(self._on_event)
        self.start()

    # -- Construction --
    def _tab(self) -> QVBoxLayout:
        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(16, 6, 16, 12)
        box.setSpacing(8)
        self.stack.addWidget(scroll_wrap(body))
        return box

    @staticmethod
    def _intro(box: QVBoxLayout, title: str, text: str) -> None:
        box.addWidget(heading(title))
        box.addWidget(MutedLabel(text, wrap=True))

    def _build_rx(self) -> None:
        box = self._tab()
        self._intro(
            box, _("Auracast™ reception (RX)"), _("Play a nearby Auracast™ broadcast on the turntable.")
        )
        self.rx_card = Card()
        self.rx_current = SettingRow(_("Current broadcast"), _("No broadcast selected"))
        self.rx_refresh_btn = TextButton(_("Refresh"))
        self.rx_scan_btn = MainButton(_("Scan"))
        self.rx_refresh_btn.clicked.connect(self._on_rx_refresh)
        self.rx_scan_btn.clicked.connect(self._on_rx_scan)
        self.rx_current.add(self.rx_refresh_btn)
        self.rx_current.add(self.rx_scan_btn)
        self.rx_card.add(self.rx_current)
        self.rx_list = RowList(self.rx_card, _("No Auracast™ broadcasts found"), self._rx_row)
        box.addWidget(self.rx_card)

    def _build_tx(self) -> None:
        box = self._tab()
        self._intro(
            box,
            _("Auracast™ transmission (TX)"),
            _("Broadcast the sound to several Auracast™ speakers or headphones."),
        )
        self.tx_card = Card()
        row = SettingRow(_("Turn on Auracast™ broadcast"))
        self.tx_switch = StateSwitch(_("Turn on Auracast™ broadcast"))
        self.tx_switch.user_toggled.connect(self._on_tx_toggled)
        row.add(self.tx_switch)
        self.tx_card.add(row)

        self.tx_mode_row = SettingRow(_("Broadcast privacy"))
        self.tx_mode = ChoicePills([(False, _("Public")), (True, _("Private"))], columns=(2,), min_cell=80)
        self.tx_mode.prefer_width(200, 300)
        self.tx_mode.setAccessibleName(_("Broadcast privacy"))
        self.tx_mode.picked.connect(self._on_tx_mode)
        self.tx_mode_row.add(self.tx_mode)
        self.tx_card.add(self.tx_mode_row)

        self.tx_password_row = SettingRow(_("Password"), _("4 to 16 characters"))
        self.tx_password = PasswordLineEdit()
        self.tx_password.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.tx_password.setMaxLength(16)
        self.tx_password.setMinimumWidth(130)
        self.tx_password.setAccessibleName(_("Broadcast password, 4 to 16 characters"))
        self.tx_password_btn = TextButton(_("Save"))
        self.tx_password.returnPressed.connect(self._on_tx_password)
        self.tx_password_btn.clicked.connect(self._on_tx_password)
        self.tx_password_row.add(self.tx_password)
        self.tx_password_row.add(self.tx_password_btn)
        self.tx_card.add(self.tx_password_row)
        box.addWidget(self.tx_card)

    def _build_bt_out(self) -> None:
        ctl = self.controller
        box = self._tab()
        self._intro(
            box,
            _("Bluetooth output (BT Out)"),
            _("Play your records on Bluetooth headphones or a Bluetooth speaker (not needed with RCA)."),
        )
        self.bt_card = Card()
        row = SettingRow(_("Turn on Bluetooth output"))
        self.bt_switch = StateSwitch(_("Turn on Bluetooth output"))
        self.bt_switch.user_toggled.connect(self._on_bt_toggled)
        row.add(self.bt_switch)
        self.bt_card.add(row)
        head = SettingRow(_("Paired devices"))
        self.bt_refresh_btn = TextButton(_("Refresh"))
        self.bt_refresh_btn.clicked.connect(lambda: ctl.send(cmd_get_bt_out_paired()))
        head.add(self.bt_refresh_btn)
        self.bt_card.add(head)
        self.bt_paired = RowList(self.bt_card, _("No paired devices"), lambda d: self._bt_row(d, True))
        box.addWidget(self.bt_card)

        box.addSpacing(4)
        box.addWidget(heading(_("Bluetooth Out discovery")))
        self.bt_found_card = Card()
        head = SettingRow(_("Search for nearby speakers / headphones"))
        self.bt_scan_btn = MainButton(_("Scan"))
        self.bt_scan_btn.clicked.connect(self._on_bt_scan)
        head.add(self.bt_scan_btn)
        self.bt_found_card.add(head)
        self.bt_found = RowList(self.bt_found_card, _("No devices found"), lambda d: self._bt_row(d, False))
        box.addWidget(self.bt_found_card)

    def _build_le_audio(self) -> None:
        box = self._tab()
        self._intro(
            box,
            _("LE Audio compatibility"),
            _("Next-generation Bluetooth option, available when the Bluetooth source is selected and the Auracast™ broadcast (TX) is off."),
        )
        self.le_card = Card()
        self.le_row = SettingRow(_("Turn on LE Audio"), _("Bluetooth source only"))
        self.le_switch = StateSwitch(_("Turn on LE Audio"))
        self.le_switch.user_toggled.connect(self._on_le_toggled)
        self.le_row.add(self.le_switch)
        self.le_card.add(self.le_row)
        box.addWidget(self.le_card)

    def _rx_row(self, entry: AuracastBroadcastEntry) -> SettingRow:
        name = plain_name(entry.name) or _("Unnamed broadcast")
        if entry.encrypted:
            text = _("Password protected  •  Active") if entry.selected else _("Password protected")
        else:
            text = _("Public broadcast  •  Active") if entry.selected else _("Public broadcast")
        row = SettingRow(name, text, one_line=True)
        if entry.encrypted:
            lock = IconWidget(LOCK_ICON)
            lock.setFixedSize(16, 16)
            lock.setAccessibleName(_("Password protected"))
            row.row.insertWidget(0, lock)
        btn = TextButton(_("Connected") if entry.selected else _("Join"))
        btn.setAccessibleName(_("{action}: {name}").format(action=btn.text(), name=isolate(name)))
        btn.setEnabled(not entry.selected)
        btn.clicked.connect(lambda: self._on_rx_join(entry))
        row.add(btn)
        row.action = btn
        return row

    def _bt_row(self, dev: BtOutDeviceEntry, paired: bool) -> SettingRow:
        ctl = self.controller
        mac = ltr(dev.mac_str)
        name = plain_name(dev.name) or mac
        row = SettingRow(name, _("{address}  •  Connected").format(address=mac) if dev.connected else mac, one_line=True)
        btn = TextButton(_("Disconnect") if dev.connected else _("Connect"))
        btn.setAccessibleName(_("{action}: {name}").format(action=btn.text(), name=isolate(name)))
        command = cmd_bt_out_disconnect if dev.connected else cmd_bt_out_connect
        btn.clicked.connect(lambda: ctl.send(command(dev.mac)))
        row.add(btn)
        row.action = btn
        if paired:
            forget = icon_button(FluentIcon.DELETE, _("Forget this device: {name}").format(name=isolate(name)), _("Forget this device"))
            forget.clicked.connect(lambda: ctl.send(cmd_bt_out_unpair(dev.mac)))
            row.add(forget)
            row.forget = forget
        return row

    # -- État --
    def show_tab(self, tab_id: str) -> None:
        self.tabs.set_current(tab_id)
        self.stack.setCurrentIndex([t for t, _label in BROADCAST_TABS].index(tab_id))

    def set_controls(self, enabled: bool) -> None:
        for card in (self.rx_card, self.tx_card, self.bt_card, self.bt_found_card, self.le_card):
            card.setEnabled(enabled)
        if not enabled:
            self._pending = None
            self._scan_text = None
            if self.dialog is not None:
                self.dialog.reject()

    def sync(self) -> None:
        st = self.controller.state
        if self._scan_text is not None:
            text = self._scan_text
        elif st.aura_rx_status == 4 and st.aura_rx_name:
            text = plain_name(st.aura_rx_name)
        elif st.aura_rx_status == 1:
            text = _("Search in progress…")
        else:
            text = _("No broadcast selected")
        self.rx_current.set_subtitle(text)
        self.rx_list.sync(st.aura_broadcasts)

        if self.dialog is None:  # la réponse au dialogue de conflit décide de l'interrupteur
            self.tx_switch.sync(st.auracast_tx_active)
        self.tx_mode.set_current(st.auracast_tx_private)
        self.tx_mode_row.setEnabled(not st.auracast_tx_active)
        self.tx_password_row.setEnabled(not st.auracast_tx_active)
        # Ne remplace pas une saisie en cours.
        if st.auracast_password != self._password_shown and not self.tx_password.isModified():
            self._password_shown = st.auracast_password
            self.tx_password.setText(st.auracast_password)

        self.bt_switch.sync(st.bt_out_enabled)
        self.bt_paired.sync(st.bt_paired)
        self.bt_found.sync(st.bt_discovered)

        self.le_switch.sync(st.le_audio_enabled)
        self.le_row.setEnabled(st.source == "BLUETOOTH" and not st.auracast_tx_active)

    # -- Dialogues --
    def _open(self, dialog: AskDialog, on_accept, on_reject=None) -> None:
        """Ouvre un dialogue sans bloquer ; un seul à la fois."""
        self.dialog = dialog

        def finished(code: int) -> None:
            if self.dialog is dialog:
                self.dialog = None
            dialog.deleteLater()
            if code and self.controller.controls_allowed:
                on_accept()
            elif on_reject is not None:
                on_reject()
            self.sync()

        dialog.finished.connect(finished)
        dialog.open()
        self.dialog_opened.emit(dialog)

    # -- Auracast RX --
    def _on_rx_refresh(self) -> None:
        self._scan_text = None
        self.controller.send(cmd_auracast_rx_cur_name())
        self.controller.send(cmd_auracast_rx_list())
        self.sync()

    def _on_rx_scan(self) -> None:
        self.controller.send(cmd_auracast_rx_scan())
        self._scan_text = _("Auracast™ scan started…")
        self.sync()

    def _on_rx_join(self, entry: AuracastBroadcastEntry) -> None:
        self._pending = entry
        if entry.encrypted:
            self._ask_password(entry, wrong=False)
        else:
            self._join(entry)

    def _join(self, entry: AuracastBroadcastEntry, password: str | None = None) -> None:
        try:
            frame = cmd_auracast_rx_select(entry.index, entry.name, password)
        except ValueError:  # nom reçu trop long pour une trame
            self.controller.toast.emit(_("This Auracast™ broadcast could not be joined."), "error")
            return
        self.controller.send(frame)

    def _ask_password(self, entry: AuracastBroadcastEntry, wrong: bool) -> None:
        if self.dialog is not None:
            return
        dialog = PasswordDialog(plain_name(entry.name), wrong, self.window())
        self._open(dialog, lambda: self._join(entry, dialog.password.text()))

    # -- Auracast TX --
    def _on_tx_toggled(self, start: bool) -> None:
        st = self.controller.state
        if not start or not (st.bt_out_enabled or st.source == "AURA"):
            self._set_tx(start)
            return
        reason = (
            _("Bluetooth output (BT Out) is on. The Auracast™ broadcast will turn it off.")
            if st.bt_out_enabled
            else _("The current source is Auracast™ (reception). Switch to Phono, Bluetooth or Audio In to broadcast.")
        )
        if self.dialog is not None:
            self.sync()
            return
        self._open(
            AskDialog(_("Broadcast mode conflict"), reason, _("Continue"), self.window()),
            self._start_tx_after_conflict,
        )

    def _start_tx_after_conflict(self) -> None:
        if self.controller.state.bt_out_enabled:
            self.controller.state.bt_out_enabled = False
            self.controller.send(cmd_set_bt_out_ctrl(False))
        self._set_tx(True)

    def _set_tx(self, start: bool) -> None:
        ctl = self.controller
        ctl.state.auracast_tx_active = start
        self._tx_stopped_at = None if start else time.monotonic()
        ctl.send(cmd_set_auracast_tx_start_stop(start))
        if not start:
            for delay in TX_STOP_REREAD_MS:
                ctl.send_later(delay, cmd_get_auracast_tx_mode())
        ctl.state_changed.emit()

    def _on_tx_mode(self, private: bool) -> None:
        self.controller.state.auracast_tx_private = private
        self.controller.send(cmd_set_auracast_tx_mode(private))
        self.controller.state_changed.emit()

    def _on_tx_password(self) -> None:
        password = self.tx_password.text()
        if not 4 <= len(password.encode("utf-8")) <= 16:
            self.controller.toast.emit(_("The password must be 4 to 16 characters long."), "warning")
            return
        self.controller.send(cmd_set_auracast_tx_passwd(password))
        self._password_shown = password
        self.controller.state.auracast_password = password
        self.tx_password.setModified(False)

    # -- BT Out et LE Audio --
    def _on_bt_toggled(self, enabled: bool) -> None:
        ctl = self.controller
        ctl.state.bt_out_enabled = enabled
        ctl.send(cmd_set_bt_out_ctrl(enabled))
        if enabled:
            ctl.send_later(400, cmd_get_bt_out_paired())
        ctl.state_changed.emit()

    def _on_bt_scan(self) -> None:
        self.controller.send(cmd_get_bt_out_discover())
        self.controller.toast.emit(_("Searching for Bluetooth Out devices…"), "info")

    def _on_le_toggled(self, enabled: bool) -> None:
        self.controller.state.le_audio_enabled = enabled
        self.controller.send(cmd_set_le_audio(enabled))
        self.controller.state_changed.emit()

    # -- Suites des événements --
    def _on_event(self, ev: dict) -> None:
        ctl = self.controller
        kind = ev["type"]
        if kind in ("bt_out_conn_status", "bt_out_disconnect", "bt_out_unpair"):
            ctl.send(cmd_get_bt_out_paired())
        elif kind == "auracast_rx_current":
            self._scan_text = None
        elif kind == "auracast_rx_scan_status":
            self._on_scan_status(ev["status"])
        elif kind == "auracast_rx_select":
            self._on_select_status(ev["status"])
        elif kind == "auracast_tx_mode" and ev["active"] and self._tx_stopped_at is not None:
            recent = time.monotonic() - self._tx_stopped_at < AURACAST_TX_STOP_GUARD_S
            self._tx_stopped_at = None  # un seul renvoi
            if recent:
                ctl.state.auracast_tx_active = False
                ctl.send(cmd_set_auracast_tx_start_stop(False))
                ctl.send_later(TX_STOP_REREAD_MS[0], cmd_get_auracast_tx_mode())
        elif kind == "auracast_tx_passwd_ack":
            ctl.toast.emit(_("Auracast™ password saved."), "success")

    def _on_scan_status(self, status: int) -> None:
        ctl = self.controller
        if status == 2:
            self._scan_text = _("Scanning for Auracast™…")
        elif status == 8:
            self._scan_text = None
            ctl.toast.emit(_("Auracast™ broadcasts found."), "success")
            ctl.send(cmd_auracast_rx_list())
        elif status == 4:
            self._scan_text = _("No broadcasts found")
            ctl.toast.emit(_("No Auracast™ broadcasts found."), "info")
        elif status == 1:
            self._scan_text = None
            ctl.toast.emit(_("The Auracast™ scan failed."), "error")

    def _on_select_status(self, status: int) -> None:
        ctl = self.controller
        if status == 4:
            self._pending = None
            ctl.toast.emit(_("Connected to the Auracast™ broadcast."), "success")
            ctl.send(cmd_auracast_rx_cur_name())
        elif status in (1, 8) and self._pending is not None:
            self._ask_password(self._pending, wrong=status == 1)
        elif status == 2:
            self._pending = None
            ctl.toast.emit(_("This Auracast™ broadcast could not be joined."), "error")
