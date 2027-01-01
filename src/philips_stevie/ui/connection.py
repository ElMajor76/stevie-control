"""Cycle de connexion BLE et envoi des commandes."""

from __future__ import annotations

from collections.abc import Callable

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from ..ble_client import (
    CACHED_LINK_TIMEOUT_S,
    CACHED_TIMEOUT_S,
    DiscoveredDevice,
    find_cached_philips_device,
    scan_async,
)
from ..ble_errors import format_ble_error
from ..protocol import (
    cmd_auracast_rx_cur_name,
    cmd_auracast_rx_list,
    cmd_connect_access,
    cmd_connect_cancel,
    cmd_connect_permit,
    cmd_get_all_fw_version,
    cmd_get_auracast_tx_mode,
    cmd_get_auracast_tx_passwd,
    cmd_get_bt_out_ctrl,
    cmd_get_bt_out_paired,
    cmd_get_eq_7band_high,
    cmd_get_eq_7band_low,
    cmd_get_fw_version,
    cmd_get_grey_eq_bass,
    cmd_get_grey_eq_treble,
    cmd_get_playback_ctrl,
    cmd_get_sonic_play,
    cmd_get_sonic_timer,
    cmd_get_sonic_volume,
    cmd_get_system_value2,
    cmd_get_system_value3,
    cmd_get_system_value4,
)
from ..i18n import _
from .common import PLAY_PAUSE_GLYPH


class ConnectionMixin:
    """Cycle de connexion BLE et envoi des commandes."""

    # Vrai de _start_connect_flow()/_start_scan_flow() jusqu'au succès ou à l'échec final.
    _connect_flow_active = False
    # Dernière erreur D-Bus de connexion rapide, pour l'afficher si le scan de repli
    # échoue aussi (platine déjà connectée à un autre appareil, p. ex. l'app mobile).
    _last_connect_error: Exception | None = None
    # Association en cours : modal bloquant par-dessus l'interface, commandes verrouillées.
    _pairing_pending = False
    _pairing_dialog: Adw.Dialog | None = None

    def _later(self, name: str, delay_ms: int, action: Callable[[], object]) -> None:
        """Exécute `action` une fois après le délai ; remplace l'attente de même nom."""
        self._cancel_timers(name)

        def run() -> bool:
            self._timers.pop(name, None)
            action()
            return GLib.SOURCE_REMOVE

        self._timers[name] = GLib.timeout_add(delay_ms, run)

    def _cancel_timers(self, *names: str) -> None:
        """Annule ces actions différées, ou toutes si aucun nom n'est donné."""
        for name in names or tuple(self._timers):
            timer = self._timers.pop(name, None)
            if timer is not None:
                GLib.source_remove(timer)

    def _set_busy(self, busy: bool, label: str | None = None) -> None:
        self._busy = busy
        if busy:
            self.status_dot.set_visible(False)
            self.spinner.set_visible(True)
            self.spinner.start()
            self.connect_btn.set_sensitive(False)
            self.compact_connect_btn.set_sensitive(False)
            if label:
                self.conn_btn_label.set_label(label)
        else:
            self.spinner.stop()
            self.spinner.set_visible(False)
            self.status_dot.set_visible(True)
            allow = not self.ota.is_active
            self.connect_btn.set_sensitive(allow)
            self.compact_connect_btn.set_sensitive(allow)
            self.conn_btn_label.set_label(_("Disconnect") if self.client.is_connected else _("Connect"))
        self._update_connection_indicators()

    def _on_connect_clicked(self, _btn: Gtk.Button) -> None:
        if self._busy or self.ota.is_active:
            return
        if self.client.is_connected:
            self._set_busy(True, _("Disconnecting…"))
            self.client.disconnect(
                on_done=lambda: self._handle_disconnected(_("Disconnected from the turntable."))
            )
            self._set_controls_sensitive(False)
        else:
            self._start_connect_flow()

    def _start_connect_flow(self) -> None:
        if self._connect_flow_active:
            return
        self._connect_flow_active = True
        self._tried_scan_fallback = False
        self._last_connect_error = None
        self._set_busy(True, _("Connecting…"))
        try:
            cached = find_cached_philips_device(self.config.last_mac)
        except Exception:
            cached = None
        if cached is not None:
            self._connected_name = cached.display_name
            self._connected_mac = cached.address
            self.client.connect_async(
                cached.path,
                on_connected=self._on_connected,
                on_error=self._on_fast_connect_error,
                timeout_s=CACHED_TIMEOUT_S,
                link_timeout_s=CACHED_LINK_TIMEOUT_S,
            )
            return
        self._start_scan_flow()

    def _show_pairing_help_dialog(self, heading: str | None = None) -> None:
        # Pendant le redémarrage, une platine introuvable est normale : pas de dialogue à chaque essai.
        if self.ota.is_verifying:
            return
        dlg = Adw.AlertDialog(
            heading=heading or _("Turntable not found / Pairing required"),
            body=(
                _("1. Check that the turntable is on (it goes into standby after 15 minutes) and disconnected from the mobile app.\n2. To pair the turntable with this app, press the Play/Pause button ({key}) on the turntable.").format(key=PLAY_PAUSE_GLYPH)
            ),
        )
        dlg.add_response("close", _("Close"))
        dlg.add_response("retry", _("Try again"))
        dlg.set_response_appearance("retry", Adw.ResponseAppearance.SUGGESTED)

        def on_resp(_d: Adw.AlertDialog, resp: str) -> None:
            if resp == "retry" and not self._busy and not self.client.is_connected:
                self._start_scan_flow()

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _on_fast_connect_error(self, _exc: Exception) -> None:
        # On garde l'erreur réelle : si le scan de repli ne retrouve pas la platine
        # (typiquement parce qu'elle est déjà connectée à l'app mobile), on l'affichera
        # au lieu d'un trompeur « platine introuvable ».
        self._last_connect_error = _exc
        if not self._tried_scan_fallback:
            self._tried_scan_fallback = True
            self._start_scan_flow()
        else:
            self._connect_flow_active = False
            self._set_busy(False)
            self._show_pairing_help_dialog(_("Cannot connect"))

    def _start_scan_flow(self) -> None:
        self._connect_flow_active = True
        self._set_busy(True, _("Searching…"))
        scan_async(
            timeout_s=10.0,
            on_done=self._on_scan_done,
            on_error=self._on_scan_error,
            stop_on_match=True,
        )

    def _on_scan_error(self, exc: Exception) -> None:
        self._connect_flow_active = False
        self._set_busy(False)
        self._toast(format_ble_error(exc), timeout=6)

    def _on_scan_done(self, devices: list[DiscoveredDevice]) -> None:
        matches = [d for d in devices if d.is_philips_match]
        if not matches:
            self._connect_flow_active = False
            self._set_busy(False)
            # La platine n'a pas été vue au scan alors que la connexion rapide avait échoué :
            # c'est souvent qu'elle est déjà connectée ailleurs (app mobile). On montre la
            # vraie cause plutôt qu'un « introuvable » trompeur.
            if self._last_connect_error is not None:
                self._toast(format_ble_error(self._last_connect_error), timeout=6)
            else:
                self._show_pairing_help_dialog()
            return
        target = matches[0]
        self._connected_name = target.display_name
        self._connected_mac = target.address
        self._set_busy(True, _("Connecting…"))
        self.client.connect_async(
            target.path,
            on_connected=self._on_connected,
            on_error=self._on_connect_error,
        )

    def _on_connect_error(self, exc: Exception) -> None:
        self._connect_flow_active = False
        self._set_busy(False)
        self._toast(format_ble_error(exc), timeout=6)

    def _on_connected(self) -> None:
        self._connect_flow_active = False
        self._last_connect_error = None
        self.connect_btn.remove_css_class("suggested-action")
        self._set_busy(False)
        self.info_model_row.set_subtitle(self._connected_name or "Philips TAV3000 (The Stevie)")
        self.info_mac_row.set_subtitle(self._connected_mac or "—")
        if self._connected_mac:
            self.config.last_mac = self._connected_mac
            self.config.last_name = self._connected_name
        self._set_controls_sensitive(True)
        self._toast(_("Connected to {name}").format(name=self._connected_name))
        self._query_all_state()

    def _on_ble_disconnect(self) -> None:
        GLib.idle_add(self._handle_disconnected, _("Bluetooth connection lost."))

    def _handle_disconnected(self, msg: str) -> None:
        self._cancel_timers()
        self._source_switch.cancel()
        self._le_audio_switch.cancel()
        if self.ota.handle_disconnect():
            return
        self._hide_pairing_modal()
        self._set_controls_sensitive(False)
        self._standby = False
        self._speakers_on = True
        self._speakers_jack = False
        self._speakers_queried = False  # ré-interroger l'état des enceintes au rebranchement
        self._updating_ui = True
        try:
            self.speakers_row.set_active(True)
            self.speakers_row.set_subtitle(_(self._SPEAKERS_SUBTITLE))
        finally:
            self._updating_ui = False
        self._update_speakers_sensitivity()
        self.banner.set_revealed(False)
        self.standby_banner.set_revealed(False)
        self.connect_btn.add_css_class("suggested-action")
        self._set_busy(False)
        self.info_mac_row.set_subtitle(_("Not connected"))
        self._toast(msg)

    def _on_write_error(self, exc: Exception) -> None:
        self._toast(format_ble_error(exc), timeout=6)

    def _on_banner_clicked(self, _banner: Adw.Banner) -> None:
        self._send(cmd_connect_permit())
        self.banner.set_revealed(False)

    # ---------------- Association (modal bloquant) ----------------

    def _show_pairing_modal(self) -> None:
        """Modal non fermable : l'association doit être confirmée sur la platine."""
        self.banner.set_revealed(False)  # l'ancien bandeau ne sert plus
        if self._pairing_pending:
            return
        self._pairing_pending = True
        self._set_controls_sensitive(False)

        dialog = Adw.Dialog()
        dialog.set_can_close(False)
        dialog.set_title(_("Confirm pairing on the turntable"))

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=16)
        for side in ("top", "bottom", "start", "end"):
            getattr(box, f"set_margin_{side}")(24)

        spinner = Gtk.Spinner()
        spinner.set_size_request(32, 32)
        spinner.start()
        box.append(spinner)

        title = Gtk.Label(label=_("Confirm pairing on the turntable"), wrap=True, justify=Gtk.Justification.CENTER)
        title.add_css_class("title-2")
        box.append(title)

        text = Gtk.Label(
            label=_("Press the Play/Pause button on the turntable to allow this computer to control it."),
            wrap=True,
            justify=Gtk.Justification.CENTER,
        )
        box.append(text)

        buttons = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=8, homogeneous=True)
        buttons.set_margin_top(8)
        resend = Gtk.Button(label=_("Resend request"))
        resend.connect("clicked", self._on_pairing_resend)
        disconnect = Gtk.Button(label=_("Disconnect"))
        disconnect.add_css_class("destructive-action")
        disconnect.connect("clicked", self._on_pairing_disconnect)
        buttons.append(resend)
        buttons.append(disconnect)
        box.append(buttons)

        dialog.set_child(box)
        self._pairing_dialog = dialog
        dialog.present(self)

    def _hide_pairing_modal(self, *, unlock: bool = True) -> None:
        if not self._pairing_pending:
            return
        self._pairing_pending = False
        if self._pairing_dialog is not None:
            self._pairing_dialog.force_close()
            self._pairing_dialog = None
        if unlock and self.client.is_connected and not self.ota.is_active:
            self._set_controls_sensitive(True)

    def _on_pairing_resend(self, _btn: Gtk.Button) -> None:
        # Relance la demande sans fermer le modal : l'utilisateur doit toujours confirmer.
        self._send(cmd_connect_permit())

    def _on_pairing_disconnect(self, _btn: Gtk.Button) -> None:
        self._send(cmd_connect_cancel())
        self._hide_pairing_modal(unlock=False)
        if self.client.is_connected:
            self._set_busy(True, _("Disconnecting…"))
            self.client.disconnect(
                on_done=lambda: self._handle_disconnected(_("Disconnected from the turntable."))
            )
            self._set_controls_sensitive(False)

    def _send(self, frame: bytes) -> None:
        if self.client.is_connected and not self.ota.is_active:
            self.client.enqueue_write(frame)

    def _query_all_state(self) -> None:
        if not self.client.is_connected or self.ota.is_active:
            return
        self._sys_raw.clear()
        self._speakers_queried = False
        for frame in (
            cmd_connect_access(self.config.device_id),
            cmd_get_system_value4(),
            cmd_get_system_value2(),
            cmd_get_system_value3(),
            cmd_get_all_fw_version(),
            cmd_get_fw_version(),
            cmd_get_grey_eq_bass(),
            cmd_get_grey_eq_treble(),
            cmd_get_eq_7band_low(),
            cmd_get_eq_7band_high(),
            cmd_get_playback_ctrl(),
            cmd_get_sonic_play(1),
            cmd_get_sonic_play(2),
            cmd_get_sonic_play(4),
            cmd_get_sonic_timer(1),
            cmd_get_sonic_timer(2),
            cmd_get_sonic_timer(4),
            cmd_get_sonic_volume(1),
            cmd_get_sonic_volume(2),
            cmd_get_sonic_volume(4),
            cmd_get_bt_out_ctrl(),
            cmd_get_bt_out_paired(),
            cmd_get_auracast_tx_mode(),
            cmd_get_auracast_tx_passwd(),
            cmd_auracast_rx_cur_name(),
            cmd_auracast_rx_list(),
        ):
            self._send(frame)
