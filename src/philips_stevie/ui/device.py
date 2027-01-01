"""Section Platine : informations, FOTA et OTA BLE."""

from __future__ import annotations

import threading
from pathlib import Path

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gio, GLib, Gtk  # noqa: E402

from ..fota import (
    FotaCheckResult,
    check_latest_firmware,
    download_firmware,
    infer_version_from_filename,
    parse_strict_version,
    validate_firmware_image,
)
from ..protocol import (
    cmd_get_fw_version,
    cmd_get_speakers_status,
    cmd_get_system_value2,
    cmd_set_speakers,
    fw_supports_speakers,
)
from ..source_switch import LE_AUDIO_REREAD_MS
from .. import __version__, fota
from ..i18n import N_, _, ngettext
from .common import APP_NAME, PLAY_PAUSE_GLYPH, _button, _format_percent, _group, _wrap_scroll


def Gio_ListStore_filter(filt: Gtk.FileFilter) -> Gio.ListStore:
    store = Gio.ListStore.new(Gtk.FileFilter)
    store.append(filt)
    return store


UNOFFICIAL_NOTICE = N_("Unofficial app for the Philips TAV3000 “The Stevie” turntable")

# Vérification après redémarrage : un contrôle toutes les 5 s, au plus 6 reconnexions.
OTA_VERIFY_TICK_MS = 5000
OTA_VERIFY_MAX_ATTEMPTS = 6
# Contrôles sans perte de liaison avant de lire quand même la version (environ 1 min).
OTA_VERIFY_STILL_LINKED_TICKS = 12


class DevicePageMixin:
    """Section Platine : informations, FOTA et OTA BLE."""

    _ota_verify_timer: int | None = None
    _ota_verify_attempts = 0
    _ota_verify_linked_ticks = 0
    _ota_verify_link_lost = False
    _ota_inhibit_cookie = 0
    _fota_checking = False
    _fota_downloading = False

    def _build_device_page(self) -> Gtk.Widget:
        self.ota.set_verify_handler(self._on_ota_verify_needed, lambda: self._connected_mac)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=6)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(14)
        box.set_margin_end(14)

        info_group = _group(_("Turntable information"))
        self.info_model_row = Adw.ActionRow(title=_("Model"), subtitle="Philips TAV3000 (The Stevie)", use_markup=False)
        self.info_mac_row = Adw.ActionRow(title=_("Bluetooth address"), subtitle=_("Not connected"), use_markup=False)
        self.info_fw_row = Adw.ActionRow(title=_("Detailed versions"), subtitle="—", use_markup=False)
        self.info_fw_short_row = Adw.ActionRow(title=_("Firmware version"), subtitle="—", use_markup=False)
        pairing_help_row = Adw.ActionRow(
            title=_("Pairing"),
            subtitle=_("Press Play/Pause ({key}) on the turntable.").format(key=PLAY_PAUSE_GLYPH),
            use_markup=False,
        )
        info_group.add(self.info_model_row)
        info_group.add(self.info_mac_row)
        info_group.add(self.info_fw_row)
        info_group.add(self.info_fw_short_row)
        info_group.add(pairing_help_row)
        box.append(info_group)

        self._build_speakers_group()
        box.append(self.speakers_group)

        self.fw_group: Adw.PreferencesGroup | None = None
        if fota.FIRMWARE_UPDATE_ENABLED:
            self._build_firmware_group()
            box.append(self.fw_group)

        clamp = Adw.Clamp(maximum_size=540, tightening_threshold=380)
        clamp.set_child(box)
        return _wrap_scroll(clamp)

    # ---------------- Enceintes intégrées (firmware personnalisé >= 00.00.57) ----------------

    _SPEAKERS_SUBTITLE = N_("Sound plays through the turntable's own speakers.")

    def _build_speakers_group(self) -> None:
        self.speakers_group = _group(_("Built-in speakers"))
        self.speakers_row = Adw.SwitchRow(
            title=_("Built-in speakers"),
            subtitle=_(self._SPEAKERS_SUBTITLE),
            use_markup=False,
        )
        self.speakers_row.set_active(True)
        self.speakers_row.connect("notify::active", self._on_speakers_toggled)
        self.speakers_group.add(self.speakers_row)

        self.speakers_keep_row = Adw.SwitchRow(
            title=_("Keep them muted"),
            subtitle=_("Mute them again each time the turntable wakes up or changes source."),
            use_markup=False,
        )
        self.speakers_keep_row.connect("notify::active", self._on_speakers_keep_toggled)
        self.speakers_group.add(self.speakers_keep_row)

        self._update_speakers_sensitivity()
        self.speakers_group.set_visible(False)
        self._sensitive_groups.append(self.speakers_group)

    def _update_speakers_visibility(self) -> None:
        show = fw_supports_speakers(self._fw_short_version)
        self.speakers_group.set_visible(show)
        if show and not self._speakers_queried and self.client.is_connected and not self.ota.is_active:
            self._speakers_queried = True
            self._send(cmd_get_speakers_status())

    def _update_speakers_sensitivity(self) -> None:
        jack = self._speakers_jack
        self.speakers_row.set_sensitive(not jack)
        # La sourdine permanente n'a de sens que si les enceintes sont éteintes et sans casque.
        self.speakers_keep_row.set_sensitive(not jack and not self.speakers_row.get_active())

    def _apply_speakers_status(self, ev: dict) -> None:
        self._speakers_jack = bool(ev.get("jack_inserted"))
        if ev.get("on_applied"):
            self._speakers_on = True
        elif ev.get("off_applied"):
            self._speakers_on = False
        self._updating_ui = True
        try:
            if self._speakers_jack:
                self.speakers_row.set_active(False)
                self.speakers_row.set_subtitle(_("Headphones connected"))
            else:
                self.speakers_row.set_subtitle(_(self._SPEAKERS_SUBTITLE))
                self.speakers_row.set_active(self._speakers_on)
        finally:
            self._updating_ui = False
        self._update_speakers_sensitivity()

    def _on_speakers_toggled(self, switch: Adw.SwitchRow, _param: object) -> None:
        if self._updating_ui:
            return
        self._speakers_on = switch.get_active()
        self._send(cmd_set_speakers(self._speakers_on))
        self._update_speakers_sensitivity()

    def _on_speakers_keep_toggled(self, _switch: Adw.SwitchRow, _param: object) -> None:
        if self._updating_ui:
            return
        self._update_speakers_sensitivity()

    def _maybe_remute_speakers(self) -> None:
        """Après un réveil ou un changement de source, remet la sourdine si l'utilisateur l'a demandé."""
        if not fw_supports_speakers(self._fw_short_version):
            return
        if not self.speakers_keep_row.get_active() or self._speakers_jack:
            return
        if not self.client.is_connected or self.ota.is_active:
            return
        self._later("speakers_remute", 400, self._remute_speakers)

    def _remute_speakers(self) -> None:
        if not self.client.is_connected or self.ota.is_active:
            return
        self._speakers_on = False
        self._send(cmd_set_speakers(False))
        self._updating_ui = True
        try:
            self.speakers_row.set_active(False)
        finally:
            self._updating_ui = False
        self._update_speakers_sensitivity()
        self._toast(_("Built-in speakers kept muted."))

    def _show_about_dialog(self) -> None:
        notice = _("This is an independent project. It is not made, approved or supported by Philips or TP Vision.")
        dlg = Adw.AboutDialog(
            application_name=APP_NAME,
            application_icon="io.github.philips_stevie.Control",
            version=__version__,
            comments=GLib.markup_escape_text(f"{_(UNOFFICIAL_NOTICE)}\n\n{notice}"),
            license_type=Gtk.License.GPL_3_0,
        )
        dlg.present(self)

    def _build_firmware_group(self) -> None:
        self._fw_check_agreed = False  # accord demandé une fois par session
        self.fw_group = _group(_("Firmware updates"))
        self.fota_status_row = Adw.ActionRow(
            title=_("Official Philips server"),
            subtitle=_("Click “Check” to look for updates."),
            use_markup=False,
        )
        # TRANSLATORS: narrow button, checks for a firmware update
        self.fw_check_btn = _button(_("Check"))
        self.fw_check_btn.set_valign(Gtk.Align.CENTER)
        self.fw_check_btn.connect("clicked", self._on_fw_check_clicked)
        self.fota_status_row.add_suffix(self.fw_check_btn)
        self.fw_group.add(self.fota_status_row)

        self.fota_notes_row = Adw.ActionRow(title=_("What’s new"), subtitle="", use_markup=False)
        self.fota_notes_row.set_visible(False)
        self.fota_install_btn = _button(_("Download and install"))
        self.fota_install_btn.add_css_class("suggested-action")
        self.fota_install_btn.set_valign(Gtk.Align.CENTER)
        self.fota_install_btn.connect("clicked", self._on_fota_download_install_clicked)
        self.fota_notes_row.add_suffix(self.fota_install_btn)
        self.fw_group.add(self.fota_notes_row)

        local_row = Adw.ActionRow(
            title=_("Local firmware file"),
            subtitle=_("Official .bin or .ufw file for TAV3000 (size, CRC32 and model are checked)."),
            use_markup=False,
        )
        self.local_fw_btn = _button(_("Choose…"))
        self.local_fw_btn.set_valign(Gtk.Align.CENTER)
        self.local_fw_btn.connect("clicked", self._on_choose_local_fw_clicked)
        local_row.add_suffix(self.local_fw_btn)
        self.fw_group.add(local_row)

        self.ota_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        self.ota_box.set_margin_top(10)
        self.ota_box.set_margin_bottom(6)
        self.ota_box.set_margin_start(6)
        self.ota_box.set_margin_end(6)
        self.ota_status_label = Gtk.Label(label="", xalign=0.0)
        self.ota_status_label.set_wrap(True)
        self.ota_progress = Gtk.ProgressBar()
        self.ota_progress.set_show_text(True)
        self.ota_cancel_btn = _button(_("Cancel update"))
        self.ota_cancel_btn.set_halign(Gtk.Align.END)
        self.ota_cancel_btn.add_css_class("destructive-action")
        self.ota_cancel_btn.connect("clicked", lambda _b: self.ota.cancel())
        self.ota_box.append(self.ota_status_label)
        self.ota_box.append(self.ota_progress)
        self.ota_box.append(self.ota_cancel_btn)
        self.ota_box.set_visible(False)
        self.fw_group.add(self.ota_box)

    def _on_fw_check_clicked(self, _btn: Gtk.Button) -> None:
        mac = self._connected_mac or self.config.last_mac
        ver = self._fw_short_version or self._fw_all_version
        if not mac or not ver:
            self._toast(_("Connect the turntable first to read its firmware version."))
            return
        if self._fw_check_agreed:
            self._check_firmware(mac, ver)
            return
        dlg = Adw.AlertDialog(heading=_("Check for updates?"), body=_(fota.FIRMWARE_CHECK_NOTICE))
        dlg.add_response("cancel", _("Cancel"))
        dlg.add_response("continue", _("Continue"))
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")

        def on_resp(_d: Adw.AlertDialog, resp: str) -> None:
            if resp == "continue":
                self._fw_check_agreed = True
                self._check_firmware(mac, ver)

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _update_firmware_buttons(self, allow: bool) -> None:
        """`allow` : platine connectée et aucun transfert en cours."""
        if self.fw_group is None:
            return
        allow = allow and not self.ota.is_verifying
        self.local_fw_btn.set_sensitive(allow)
        self.fota_install_btn.set_sensitive(allow and not self._fota_downloading)
        self.fw_check_btn.set_sensitive(not self.ota.is_active and not self._fota_checking)

    def _check_firmware(self, mac: str, ver: str) -> None:
        if self._fota_checking:
            return
        self._fota_checking = True
        self.fw_check_btn.set_sensitive(False)
        self.fota_status_row.set_subtitle(_("Contacting the official Philips server…"))
        self.fota_notes_row.set_visible(False)

        def worker() -> None:
            try:
                res = check_latest_firmware(mac=mac, current_version=ver, model_name="TAV3000")
                GLib.idle_add(self._on_fw_check_done, res, None)
            except Exception as exc:
                GLib.idle_add(self._on_fw_check_done, None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _on_fw_check_done(self, res: FotaCheckResult | None, exc: Exception | None) -> None:
        self._fota_checking = False
        self.fw_check_btn.set_sensitive(not self.ota.is_active)
        if exc is not None or res is None:
            self.fota_status_row.set_subtitle(_("Error: {error}").format(error=exc))
            return
        self._last_fota_result = res
        if res.update_available:
            self.fota_status_row.set_subtitle(
                _("Update available: {latest} (current: {current})").format(
                    latest=res.latest_version, current=res.current_version
                )
            )
            self.fota_notes_row.set_subtitle(res.whats_new or _("Official Philips update."))
            self.fota_notes_row.set_visible(True)
        else:
            self.fota_status_row.set_subtitle(
                _("Up to date ({version}): {message}").format(version=res.current_version, message=res.message)
            )
            self.fota_notes_row.set_visible(False)

    def _on_fota_download_install_clicked(self, _btn: Gtk.Button) -> None:
        res = self._last_fota_result
        if not res or not res.download_url or self._fota_downloading or self._ota_in_progress():
            return
        self._fota_downloading = True
        self.ota_box.set_visible(True)
        self.ota_cancel_btn.set_visible(False)
        self.ota_status_label.set_label(_("Downloading the official firmware…"))
        self.ota_progress.set_fraction(0.0)
        self.ota_progress.set_text(_format_percent(0))
        self.fota_install_btn.set_sensitive(False)

        def on_dl_progress(_done: int, _total: int, pct: int) -> None:
            GLib.idle_add(self._update_dl_progress_ui, pct)

        def worker() -> None:
            try:
                path = download_firmware(
                    res.download_url,
                    expected_md5=res.md5_hash,
                    on_progress=on_dl_progress,
                )
                GLib.idle_add(self._on_fota_download_done, path, res.latest_version, None, res.md5_hash)
            except Exception as exc:
                GLib.idle_add(self._on_fota_download_done, None, None, exc)

        threading.Thread(target=worker, daemon=True).start()

    def _update_dl_progress_ui(self, pct: int) -> None:
        if self._ota_in_progress():  # la barre montre alors le transfert vers la platine
            return
        self.ota_progress.set_fraction(max(0.0, min(1.0, pct / 100.0)))
        self.ota_progress.set_text(_format_percent(pct))

    def _on_fota_download_done(
        self, path: Path | None, version: str | None, exc: Exception | None, official_md5: str | None = None
    ) -> None:
        self._fota_downloading = False
        if self._ota_in_progress():
            self._toast(_("Download finished. An update is already in progress; start the installation again afterwards."), 5)
            return
        self.ota_box.set_visible(False)
        self.fota_install_btn.set_sensitive(self.client.is_connected)
        if exc is not None or path is None:
            self._toast(_("Download failed: {error}").format(error=exc), timeout=5)
            return
        self._confirm_and_start_ota(path, target_version=version, official_md5=official_md5)

    def _on_choose_local_fw_clicked(self, _btn: Gtk.Button) -> None:
        if not self.client.is_connected:
            self._toast(_("Connect the turntable before starting an update."))
            return
        dialog = Gtk.FileDialog(title=_("Choose a Philips firmware file (.bin / .ufw)"))
        filt = Gtk.FileFilter()
        filt.set_name(_("Philips firmware") + " (*.bin, *.ufw)")
        filt.add_pattern("*.bin")
        filt.add_pattern("*.ufw")
        dialog.set_filters(Gio_ListStore_filter(filt))
        dialog.open(self, None, self._on_local_fw_chosen)

    def _on_local_fw_chosen(self, dialog: Gtk.FileDialog, result) -> None:
        try:
            gfile = dialog.open_finish(result)
        except GLib.Error:
            return
        raw_path = gfile.get_path()
        if raw_path:
            self._confirm_and_start_ota(Path(raw_path), target_version=None)

    def _confirm_and_start_ota(
        self, fw_path: Path, target_version: str | None, official_md5: str | None = None
    ) -> None:
        if not self.client.is_connected:
            self._toast(_("Turntable disconnected."))
            return
        if self._ota_in_progress():
            self._toast(self._ota_in_progress_text())
            return
        try:
            check = validate_firmware_image(fota.read_firmware_file(fw_path), official_md5)
        except OSError as exc:
            self._toast(_("The file could not be read: {error}").format(error=exc))
            return
        except ValueError as exc:
            self._show_firmware_refused(str(exc))
            return
        version = parse_strict_version(target_version) if target_version else infer_version_from_filename(fw_path)
        if version is None:
            self._show_firmware_refused(
                _("Unknown firmware version. Keep the original name of the official file, which contains it (for example “_V55_”).")
            )
            return
        md5_line = (
            _("MD5: {md5} (verified with the Philips server)")
            if check.md5_verified
            else _("MD5: {md5} (not verified by the Philips server)")
        )
        lines = [
            _("File: {name}").format(name=fw_path.name),
            ngettext("Size: {size} byte", "Size: {size} bytes", check.size).format(size=f"{check.size:,}"),
            md5_line.format(md5=check.md5),
            _("Target version: {version}").format(version=version),
            *(_("Warning: {message}").format(message=w) for w in check.warnings),
        ]
        if version == parse_strict_version(self._fw_short_version):
            lines.append(
                _("This version is already installed, so comparing versions cannot prove that the update succeeded.")
            )
        lines += ["", _(fota.FIRMWARE_WARNING)]
        body = "\n".join(lines)
        dlg = Adw.AlertDialog(heading=_("Install this firmware update?"), body=body)
        dlg.add_response("cancel", _("Cancel"))
        dlg.add_response("flash", _("Install now"))
        dlg.set_response_appearance("flash", Adw.ResponseAppearance.DESTRUCTIVE)
        dlg.set_response_enabled("flash", False)
        dlg.set_default_response("cancel")
        dlg.set_close_response("cancel")
        accept = Gtk.CheckButton(child=Gtk.Label(label=_(fota.FIRMWARE_CONFIRM), xalign=0.0, wrap=True))
        accept.connect("toggled", lambda b: dlg.set_response_enabled("flash", b.get_active()))
        dlg.set_extra_child(accept)

        def on_resp(_d: Adw.AlertDialog, resp: str) -> None:
            if resp == "flash" and accept.get_active():
                self._start_ota_transfer(fw_path, version, official_md5, check.md5)

        dlg.connect("response", on_resp)
        dlg.present(self)

    def _show_firmware_refused(self, reason: str) -> None:
        dlg = Adw.AlertDialog(heading=_("Firmware rejected"), body=_("{reason}\n\nNothing was sent to the turntable.").format(reason=reason))
        dlg.add_response("close", _("Close"))
        dlg.present(self)

    def _start_ota_transfer(
        self,
        fw_path: Path,
        target_version: str | None,
        official_md5: str | None = None,
        expected_md5: str | None = None,
    ) -> None:
        if self.fw_group is None:
            return
        if self._ota_in_progress():  # deux confirmations ouvertes : ne pas toucher à la mise à jour en cours
            self._toast(self._ota_in_progress_text())
            return
        if self._busy or not self.client.is_connected:
            self._toast(_("Turntable disconnected."))
            return
        self._cancel_timers(
            "source_poll", *(f"le_audio_poll_{d}" for d in LE_AUDIO_REREAD_MS), "le_audio_final"
        )
        self._source_switch.cancel()
        self._le_audio_switch.cancel()
        self.client.set_queue_paused(True)
        self.ota_box.set_visible(True)
        self.ota_cancel_btn.set_visible(True)
        self.ota_progress.set_fraction(0.0)
        self.ota_progress.set_text(_format_percent(0))
        try:
            self.ota.start(
                fw_path,
                target_version=target_version,
                current_version=self._fw_short_version,
                official_md5=official_md5,
                expected_md5=expected_md5,
                device_id=self._connected_mac,
            )
        except Exception as exc:
            self.client.set_queue_paused(False)
            self.ota_box.set_visible(False)
            self._apply_source(self._source_switch.confirmed)
            self._updating_ui = True
            try:
                self.le_audio_row.set_active(self._le_audio_switch.confirmed)
            finally:
                self._updating_ui = False
            self._sys_raw.clear()
            self._send(cmd_get_system_value2())
            self._toast(_("The update could not be started: {error}").format(error=exc), timeout=5)
            return
        app = self.get_application()
        if app is not None:
            self._ota_inhibit_cookie = app.inhibit(
                self,
                Gtk.ApplicationInhibitFlags.SUSPEND | Gtk.ApplicationInhibitFlags.LOGOUT,
                _("A firmware update is in progress. Please wait or cancel it."),
            )
        self._set_controls_sensitive(False)
        self.connect_btn.set_sensitive(False)
        self.compact_connect_btn.set_sensitive(False)

    def _ota_in_progress(self) -> bool:
        """Transfert ou vérification après redémarrage."""
        return self.ota.is_active or self.ota.is_verifying

    def _ota_in_progress_text(self) -> str:
        if self.ota.is_verifying:
            return _("The previous update is still being verified.")
        return _("A firmware update is already in progress.")

    def _release_ota_inhibit(self) -> None:
        """Rend la mise en veille et la fermeture de session possibles ; sans effet la seconde fois."""
        cookie, self._ota_inhibit_cookie = self._ota_inhibit_cookie, 0
        app = self.get_application()
        if cookie and app is not None:
            app.uninhibit(cookie)

    def _ota_write_sync(self, frame: bytes) -> None:
        self.client.write(frame)

    def _on_ota_progress_thread(self, _done: int, _total: int, pct: int, text: str) -> None:
        GLib.idle_add(self._on_ota_progress_ui, pct, text)

    def _on_ota_progress_ui(self, pct: int, text: str) -> None:
        self.ota_box.set_visible(True)
        self.ota_cancel_btn.set_visible(self.ota.can_cancel)
        self.ota_status_label.set_label(text)
        self.ota_progress.set_fraction(max(0.0, min(1.0, pct / 100.0)))
        self.ota_progress.set_text(_format_percent(pct))

    def _on_ota_complete_thread(self, success: bool, message: str) -> None:
        GLib.idle_add(self._on_ota_complete_ui, success, message)

    def _on_ota_complete_ui(self, success: bool, message: str) -> None:
        self._release_ota_inhibit()
        self._stop_ota_verify_timer()
        if success:  # l'annonce de cette mise à jour n'est plus vraie
            self._last_fota_result = None
            self.fota_notes_row.set_visible(False)
            self.fota_status_row.set_subtitle(_("Click “Check” to look for updates."))
        self.client.set_queue_paused(False)
        self.ota_cancel_btn.set_visible(False)
        self.ota_status_label.set_label(message)
        self._sync_ota_link_ui(_("Not connected"))
        self._toast(message, timeout=6)

    def _sync_ota_link_ui(self, disconnected_text: str) -> None:
        """Remet boutons, contrôles et indicateurs en accord avec l'état réel de la liaison."""
        connected = self.client.is_connected
        if not self._connect_flow_active:  # sinon la connexion en cours remettra tout à jour
            self._set_busy(False)
            if not connected:
                self.connect_btn.add_css_class("suggested-action")
                self.info_mac_row.set_subtitle(disconnected_text)
        if not connected:
            self.banner.set_revealed(False)
        self._set_controls_sensitive(connected)

    # ---------------- Vérification après redémarrage ----------------

    def _on_ota_verify_needed(self, link_lost: bool) -> None:
        self._release_ota_inhibit()  # plus rien n'est envoyé
        self.client.set_queue_paused(False)
        self.ota_cancel_btn.set_visible(False)
        self._ota_verify_link_lost = link_lost
        self._sync_ota_link_ui(_("Restarting…"))
        if self._ota_verify_timer is None:
            self._ota_verify_attempts = 0
            self._ota_verify_linked_ticks = 0
            self._ota_verify_timer = GLib.timeout_add(OTA_VERIFY_TICK_MS, self._on_ota_verify_tick)

    def _stop_ota_verify_timer(self) -> None:
        if self._ota_verify_timer is not None:
            GLib.source_remove(self._ota_verify_timer)
            self._ota_verify_timer = None

    def _on_ota_verify_tick(self) -> bool:
        if not self.ota.is_verifying:
            self._ota_verify_timer = None
            return False
        if self._busy:
            return True
        if self.client.is_connected:
            if not self._ota_verify_link_lost:
                self._ota_verify_linked_ticks += 1
                if self._ota_verify_linked_ticks < OTA_VERIFY_STILL_LINKED_TICKS:
                    return True
                self.ota.allow_version_check()
            # Normalement déjà demandée à la connexion ; répétée si la réponse s'est perdue.
            self._send(cmd_get_fw_version())
            return True
        if self._ota_verify_attempts >= OTA_VERIFY_MAX_ATTEMPTS:
            self._ota_verify_timer = None
            self.ota.verification_unavailable(_("Could not reconnect to the turntable."))
            return False
        self._ota_verify_attempts += 1
        self.ota_status_label.set_label(
            _("Checking the result: reconnecting to the turntable (attempt {attempt} of {total})…").format(
                attempt=self._ota_verify_attempts, total=OTA_VERIFY_MAX_ATTEMPTS
            )
        )
        self._start_connect_flow()
        return True
