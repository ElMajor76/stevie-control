"""Section Diffusion : Auracast RX/TX, BT Out et LE Audio."""

from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk, Pango  # noqa: E402

from ..protocol import (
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
    cmd_get_le_audio,
    cmd_set_auracast_tx_mode,
    cmd_set_auracast_tx_passwd,
    cmd_set_auracast_tx_start_stop,
    cmd_set_bt_out_ctrl,
    cmd_set_le_audio,
)
from ..source_switch import LE_AUDIO_FINAL_CHECK_MS, LE_AUDIO_REREAD_MS
from ..i18n import _
from .common import BROADCAST_TABS, _button, _choice_row, _group, _name, _tip, _tip_if_cut, _toggle, _wrap_scroll


class BroadcastPageMixin:
    """Section Diffusion : Auracast RX/TX, BT Out et LE Audio."""

    def _build_broadcast_page(self) -> Gtk.Widget:
        outer = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        outer.set_margin_top(12)
        outer.set_margin_bottom(12)
        outer.set_margin_start(14)
        outer.set_margin_end(14)

        # Clean top linked switcher
        switcher_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, halign=Gtk.Align.CENTER)
        switcher_box.add_css_class("linked")
        first_tb: Gtk.ToggleButton | None = None
        for tab_id, label in BROADCAST_TABS:
            tb = _toggle(label)
            tb.get_child().set_ellipsize(Pango.EllipsizeMode.MIDDLE)  # RX et TX restent lisibles
            if first_tb is not None:
                tb.set_group(first_tb)
            else:
                first_tb = tb
                tb.set_active(True)
            tb.connect("toggled", self._on_broadcast_tab_toggled, tab_id)
            self._broadcast_tab_btns[tab_id] = tb
            switcher_box.append(tb)
        outer.append(switcher_box)

        self.broadcast_stack = Gtk.Stack()
        self.broadcast_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.broadcast_stack.set_vexpand(True)

        # Sub-page 1: Auracast RX
        rx_group = _group(
            _("Auracast™ reception (RX)"),
            _("Play a nearby Auracast™ broadcast on the turntable."),
        )
        self.aura_rx_cur_row = Adw.ActionRow(title=_("Current broadcast"), subtitle=_("No broadcast selected"), use_markup=False)
        rx_refresh_btn = _button(_("Refresh"))
        rx_refresh_btn.set_valign(Gtk.Align.CENTER)
        rx_refresh_btn.connect("clicked", self._on_aura_rx_refresh_clicked)
        self.aura_rx_cur_row.add_suffix(rx_refresh_btn)
        # TRANSLATORS: narrow button, searches for nearby broadcasts or devices
        rx_scan_btn = _button(_("Scan"))
        rx_scan_btn.add_css_class("suggested-action")
        rx_scan_btn.set_valign(Gtk.Align.CENTER)
        rx_scan_btn.connect("clicked", self._on_aura_rx_scan_clicked)
        self.aura_rx_cur_row.add_suffix(rx_scan_btn)
        rx_group.add(self.aura_rx_cur_row)
        self._aura_rx_group = rx_group

        empty_rx = Adw.ActionRow(title=_("No Auracast™ broadcasts found"), use_markup=False)
        empty_rx.add_css_class("dim-label")
        rx_group.add(empty_rx)
        self._aura_rx_rows.append(empty_rx)
        self._sensitive_groups.append(rx_group)
        rx_clamp = Adw.Clamp(maximum_size=540, tightening_threshold=380)
        rx_clamp.set_child(rx_group)
        self.broadcast_stack.add_named(_wrap_scroll(rx_clamp), "aura_rx")

        # Sub-page 2: Auracast TX
        tx_group = _group(
            _("Auracast™ transmission (TX)"),
            _("Broadcast the sound to several Auracast™ speakers or headphones."),
        )
        self.aura_switch = Adw.SwitchRow(title=_("Turn on Auracast™ broadcast"), use_markup=False)
        self.aura_switch.connect("notify::active", self._on_auracast_toggled)
        tx_group.add(self.aura_switch)

        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        mode_box.add_css_class("linked")
        mode_box.set_valign(Gtk.Align.CENTER)
        self.aura_public_btn = _toggle(_("Public"))
        self.aura_private_btn = _toggle(_("Private"))
        self.aura_private_btn.set_group(self.aura_public_btn)
        self.aura_public_btn.set_active(True)
        for btn in (self.aura_public_btn, self.aura_private_btn):
            btn.connect("toggled", self._on_auracast_mode_toggled)
        mode_box.append(self.aura_public_btn)
        mode_box.append(self.aura_private_btn)
        mode_row = _choice_row(_("Broadcast privacy"), mode_box)
        tx_group.add(mode_row)
        self.aura_mode_row = mode_row

        self.aura_pw_row = Adw.PasswordEntryRow(title=_("Password (4–16 characters)"), use_markup=False)
        _tip_if_cut(self.aura_pw_row)
        self.aura_pw_save_btn = _button(_("Save"))
        self.aura_pw_save_btn.set_valign(Gtk.Align.CENTER)
        self.aura_pw_save_btn.connect("clicked", self._on_auracast_pw_save)
        self.aura_pw_row.add_suffix(self.aura_pw_save_btn)
        tx_group.add(self.aura_pw_row)
        self._sensitive_groups.append(tx_group)
        tx_clamp = Adw.Clamp(maximum_size=540, tightening_threshold=380)
        tx_clamp.set_child(tx_group)
        self.broadcast_stack.add_named(_wrap_scroll(tx_clamp), "aura_tx")

        # Sub-page 3: BT Out
        bt_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        bt_group = _group(
            _("Bluetooth output (BT Out)"),
            _("Play your records on Bluetooth headphones or a Bluetooth speaker (not needed with RCA)."),
        )
        self.bt_out_switch = Adw.SwitchRow(title=_("Turn on Bluetooth output"), use_markup=False)
        self.bt_out_switch.connect("notify::active", self._on_bt_out_toggled)
        bt_group.add(self.bt_out_switch)

        paired_header = Adw.ActionRow(title=_("Paired devices"), use_markup=False)
        paired_refresh_btn = _button(_("Refresh"))
        paired_refresh_btn.set_valign(Gtk.Align.CENTER)
        paired_refresh_btn.connect("clicked", lambda _b: self._send(cmd_get_bt_out_paired()))
        paired_header.add_suffix(paired_refresh_btn)
        bt_group.add(paired_header)
        self._bt_paired_group = bt_group
        empty_p = Adw.ActionRow(title=_("No paired devices"), use_markup=False)
        empty_p.add_css_class("dim-label")
        bt_group.add(empty_p)
        self._bt_paired_rows.append(empty_p)
        bt_box.append(bt_group)

        disc_group = _group(_("Bluetooth Out discovery"))
        disc_header = Adw.ActionRow(title=_("Search for nearby speakers / headphones"), use_markup=False)
        disc_btn = _button(_("Scan"))
        disc_btn.add_css_class("suggested-action")
        disc_btn.set_valign(Gtk.Align.CENTER)
        disc_btn.connect("clicked", self._on_bt_out_scan_clicked)
        disc_header.add_suffix(disc_btn)
        disc_group.add(disc_header)
        self._bt_disc_group = disc_group
        empty_d = Adw.ActionRow(title=_("No devices found"), use_markup=False)
        empty_d.add_css_class("dim-label")
        disc_group.add(empty_d)
        self._bt_disc_rows.append(empty_d)
        bt_box.append(disc_group)

        self._sensitive_groups.extend([bt_group, disc_group])
        bt_clamp = Adw.Clamp(maximum_size=540, tightening_threshold=380)
        bt_clamp.set_child(bt_box)
        self.broadcast_stack.add_named(_wrap_scroll(bt_clamp), "bt_out")

        # Sub-page 4: LE Audio
        le_group = _group(
            _("LE Audio compatibility"),
            _("Next-generation Bluetooth option, available when the Bluetooth source is selected and the Auracast™ broadcast (TX) is off."),
        )
        self.le_audio_row = Adw.SwitchRow(
            title=_("Turn on LE Audio"),
            use_markup=False,
            subtitle=_("Bluetooth source only"),
        )
        self.le_audio_row.connect("notify::active", self._on_le_audio_toggled)
        le_group.add(self.le_audio_row)
        self._sensitive_groups.append(le_group)
        le_clamp = Adw.Clamp(maximum_size=540, tightening_threshold=380)
        le_clamp.set_child(le_group)
        self.broadcast_stack.add_named(_wrap_scroll(le_clamp), "le_audio")

        self.broadcast_stack.set_visible_child_name("aura_rx")
        outer.append(self.broadcast_stack)
        return outer

    def _on_broadcast_tab_toggled(self, btn: Gtk.ToggleButton, tab_id: str) -> None:
        if btn.get_active():
            self.broadcast_stack.set_visible_child_name(tab_id)

    def _populate_bt_list(
        self,
        group: Adw.PreferencesGroup,
        tracked_rows: list[Gtk.Widget],
        devices: list[BtOutDeviceEntry],
        paired: bool,
    ) -> None:
        for row in tracked_rows:
            group.remove(row)
        tracked_rows.clear()

        if not devices:
            empty = Adw.ActionRow(
                title=_("No paired devices") if paired else _("No devices found"), use_markup=False
            )
            empty.add_css_class("dim-label")
            group.add(empty)
            tracked_rows.append(empty)
            return

        for dev in devices:
            subtitle = _("{address}  •  Connected").format(address=dev.mac_str) if dev.connected else dev.mac_str
            row = Adw.ActionRow(use_markup=False)
            row.set_title(dev.name)
            row.set_subtitle(subtitle)
            if dev.connected:
                btn = _button(_("Disconnect"))
                btn.set_valign(Gtk.Align.CENTER)
                btn.connect("clicked", lambda _b, m=dev.mac: self._send(cmd_bt_out_disconnect(m)))
                row.add_suffix(btn)
            else:
                btn = _button(_("Connect"))
                btn.set_valign(Gtk.Align.CENTER)
                btn.connect("clicked", lambda _b, m=dev.mac: self._send(cmd_bt_out_connect(m)))
                row.add_suffix(btn)
            if paired:
                forget_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
                _tip(forget_btn, _("Forget this device"))
                forget_btn.add_css_class("flat")
                forget_btn.set_valign(Gtk.Align.CENTER)
                forget_btn.connect("clicked", lambda _b, m=dev.mac: self._send(cmd_bt_out_unpair(m)))
                row.add_suffix(forget_btn)
            group.add(row)
            tracked_rows.append(row)

    def _populate_auracast_rx_list(self, broadcasts: list[AuracastBroadcastEntry]) -> None:
        for row in self._aura_rx_rows:
            self._aura_rx_group.remove(row)
        self._aura_rx_rows.clear()

        if not broadcasts:
            empty = Adw.ActionRow(title=_("No Auracast™ broadcasts found"), use_markup=False)
            empty.add_css_class("dim-label")
            self._aura_rx_group.add(empty)
            self._aura_rx_rows.append(empty)
            return

        for entry in broadcasts:
            if entry.selected:
                sub = _("Password protected  •  Active") if entry.encrypted else _("Public broadcast  •  Active")
            else:
                sub = _("Password protected") if entry.encrypted else _("Public broadcast")
            row = Adw.ActionRow(use_markup=False)
            row.set_title(entry.name)
            row.set_subtitle(sub)
            if entry.encrypted:
                row.add_prefix(Gtk.Image.new_from_icon_name("channel-secure-symbolic"))
            if entry.selected:
                btn = _button(_("Connected"))
            else:
                # TRANSLATORS: button, joins (starts receiving) an Auracast broadcast
                btn = _button(_("Join"))
            btn.set_valign(Gtk.Align.CENTER)
            if entry.selected:
                btn.set_sensitive(False)
            btn.connect("clicked", lambda _b, e=entry: self._on_aura_rx_join_clicked(e))
            row.add_suffix(btn)
            self._aura_rx_group.add(row)
            self._aura_rx_rows.append(row)

    def _on_le_audio_toggled(self, row: Adw.SwitchRow, _pspec) -> None:
        if self._updating_ui:
            return
        if self._source_switch.pending or not self.client.is_connected or self.ota.is_active:
            self._updating_ui = True
            try:
                row.set_active(self._le_audio_switch.displayed)
            finally:
                self._updating_ui = False
            return
        enabled = row.get_active()
        self._le_audio_switch.request(enabled)
        self._send(cmd_set_le_audio(enabled))
        for delay in LE_AUDIO_REREAD_MS:
            self._later(f"le_audio_poll_{delay}", delay, self._reread_le_audio)
        self._later("le_audio_final", LE_AUDIO_FINAL_CHECK_MS, self._finish_le_audio_check)

    def _reread_le_audio(self) -> None:
        if self._le_audio_switch.pending and self.client.is_connected and not self.ota.is_active:
            self._send(cmd_get_le_audio())

    def _finish_le_audio_check(self) -> None:
        if not self._le_audio_switch.finish_timeout():
            return
        self._updating_ui = True
        try:
            self.le_audio_row.set_active(self._le_audio_switch.confirmed)
        finally:
            self._updating_ui = False
        self._toast(_("The LE Audio change was not confirmed by the turntable."))

    def _on_aura_rx_scan_clicked(self, _btn: Gtk.Button) -> None:
        self._send(cmd_auracast_rx_scan())
        self.aura_rx_cur_row.set_subtitle(_("Auracast™ scan started…"))

    def _on_aura_rx_refresh_clicked(self, _btn: Gtk.Button) -> None:
        self._send(cmd_auracast_rx_cur_name())
        self._send(cmd_auracast_rx_list())

    def _on_aura_rx_join_clicked(self, entry: AuracastBroadcastEntry) -> None:
        self._pending_auracast_rx = entry
        if entry.encrypted:
            self._prompt_auracast_rx_password(entry, wrong_pw=False)
        else:
            self._send(cmd_auracast_rx_select(entry.index, entry.name))

    def _prompt_auracast_rx_password(self, entry: AuracastBroadcastEntry, wrong_pw: bool = False) -> None:
        body = (
            _("Incorrect password for “{name}”. Please try again:")
            if wrong_pw
            else _("The broadcast “{name}” is protected. Enter the password:")
        ).format(name=entry.name)
        dlg = Adw.AlertDialog(heading=_("Auracast™ password"), body=body)
        pw_entry = Gtk.PasswordEntry()
        pw_entry.set_show_peek_icon(True)
        _name(pw_entry, _("Broadcast password"))
        dlg.set_extra_child(pw_entry)
        dlg.add_response("cancel", _("Cancel"))
        dlg.add_response("join", _("Join"))
        dlg.set_response_appearance("join", Adw.ResponseAppearance.SUGGESTED)

        def on_resp(_d: Adw.AlertDialog, resp: str) -> None:
            if resp == "join":
                pw = pw_entry.get_text()
                if pw:
                    self._send(cmd_auracast_rx_select(entry.index, entry.name, password=pw))

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _on_bt_out_toggled(self, row: Adw.SwitchRow, _pspec) -> None:
        if self._updating_ui:
            return
        enabled = row.get_active()
        self._bt_out_enabled = enabled
        self._send(cmd_set_bt_out_ctrl(enabled))
        if enabled:
            self._later("bt_paired_read", 400, lambda: self._send(cmd_get_bt_out_paired()))

    def _on_bt_out_scan_clicked(self, _btn: Gtk.Button) -> None:
        self._send(cmd_get_bt_out_discover())
        self._toast(_("Searching for Bluetooth Out devices…"))

    def _on_auracast_toggled(self, row: Adw.SwitchRow, _pspec) -> None:
        if self._updating_ui:
            return
        start = row.get_active()
        if start and (self._bt_out_enabled or self._current_source == "AURA"):
            reason = (
                _("Bluetooth output (BT Out) is on. The Auracast™ broadcast will turn it off.")
                if self._bt_out_enabled
                else _("The current source is Auracast™ (reception). Switch to Phono, Bluetooth or Audio In to broadcast.")
            )
            dlg = Adw.AlertDialog(heading=_("Broadcast mode conflict"), body=reason)
            dlg.add_response("cancel", _("Cancel"))
            dlg.add_response("proceed", _("Continue"))
            dlg.set_response_appearance("proceed", Adw.ResponseAppearance.SUGGESTED)

            def on_resp(_d: Adw.AlertDialog, resp: str) -> None:
                if resp == "proceed":
                    if self._bt_out_enabled:
                        self._send(cmd_set_bt_out_ctrl(False))
                    self._auracast_active = True
                    self._auracast_stopped_at = None
                    self._send(cmd_set_auracast_tx_start_stop(True))
                    self._update_dynamic_sensitivity()
                else:
                    self._updating_ui = True
                    try:
                        self.aura_switch.set_active(False)
                    finally:
                        self._updating_ui = False

            dlg.connect("response", on_resp)
            dlg.present(self)
            return

        self._auracast_active = start
        self._auracast_stopped_at = None if start else time.monotonic()
        self._send(cmd_set_auracast_tx_start_stop(start))
        if not start:
            for delay in (2000, 9000):  # la platine a pu perdre l'arrêt
                self._later(f"auracast_read_{delay}", delay, self._reread_auracast_tx)
        self._update_dynamic_sensitivity()

    def _reread_auracast_tx(self) -> None:
        if self.client.is_connected and not self.ota.is_active:
            self._send(cmd_get_auracast_tx_mode())

    def _resend_lost_auracast_stop(self) -> bool:
        """Renvoie une fois l'arrêt si la diffusion redevient active juste après."""
        stopped_at, self._auracast_stopped_at = self._auracast_stopped_at, None
        if stopped_at is None or time.monotonic() - stopped_at >= AURACAST_TX_STOP_GUARD_S:
            return False
        self._send(cmd_set_auracast_tx_start_stop(False))
        self._later("auracast_read_2000", 2000, self._reread_auracast_tx)
        return True

    def _on_auracast_mode_toggled(self, btn: Gtk.ToggleButton) -> None:
        # GTK désactive l'ancien bouton avant d'activer le nouveau : seul le second signal compte.
        if self._updating_ui or not btn.get_active():
            return
        private = btn is self.aura_private_btn
        self._auracast_private = private
        self._send(cmd_set_auracast_tx_mode(private))

    def _on_auracast_pw_save(self, _btn: Gtk.Button) -> None:
        pw = self.aura_pw_row.get_text()
        if not (4 <= len(pw.encode("utf-8")) <= 16):
            self._toast(_("The password must be 4 to 16 characters long."))
            return
        self._send(cmd_set_auracast_tx_passwd(pw))
