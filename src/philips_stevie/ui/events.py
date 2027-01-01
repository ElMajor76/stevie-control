"""Traitement des événements BLE entrants."""

from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk  # noqa: E402

from ..protocol import (
    Packet,
    SONIC_TYPES,
    cmd_auracast_rx_cur_name,
    cmd_auracast_rx_list,
    cmd_connect_permit,
    cmd_get_bt_out_paired,
    cmd_get_system_value2,
    decode_system_state,
    parse_event,
    wire_to_db,
)
from ..source_switch import LE_AUDIO_REREAD_MS
from ..i18n import _
from .common import DEFAULT_SOURCES, _format_db, _format_percent, _tip


class EventsMixin:
    """Traitement des événements BLE entrants."""

    def _on_packet(self, pkt: Packet) -> None:
        if not pkt.checksum_ok:
            return
        ev = parse_event(pkt)
        if not ev:
            return
        if self.ota.handle_event(ev):
            return
        etype = ev["type"]

        if etype == "connect_access":
            if ev["code"] == 2:
                self._show_pairing_modal()
                self._send(cmd_connect_permit())
            else:
                self._hide_pairing_modal()
        elif etype == "connect_permit":
            if ev["code"] == 1:
                self._hide_pairing_modal()
                self._toast(_("The turntable now accepts this computer."))
        elif etype in ("sys2", "sys3", "sys4"):
            self._sys_raw[etype] = ev["raw"]
            if "sys2" in self._sys_raw:
                self._apply_system_state()
        elif etype == "fw_version":
            self._fw_all_version = ev["version"]
            fw_text = ev["version"].replace("\n", "  •  ")
            self.info_fw_row.set_subtitle(fw_text or "—")
        elif etype == "fw_short_version":
            self._fw_short_version = ev["version"]
            self.info_fw_short_row.set_subtitle(ev["version"] or "—")
            self._update_speakers_visibility()
        elif etype == "speakers_status":
            self._apply_speakers_status(ev)
        elif etype == "volume":
            if not self._volume_echo_is_stale(ev["volume"]):
                self._set_volume_ui(ev["volume"])
        elif etype == "mute":
            self._set_muted_ui(bool(ev["muted"]))
        elif etype == "source":
            res = self._source_switch.on_event(ev, time.monotonic())
            if res == "confirmed":
                self._cancel_timers("source_poll")
            self._apply_source(self._source_switch.displayed)
        elif etype == "source_ack":
            self._source_switch.on_event(ev, time.monotonic())
        elif etype == "le_audio":
            res = self._le_audio_switch.on_state(bool(ev["enabled"]))
            if res == "confirmed":
                self._cancel_timers(*(f"le_audio_poll_{d}" for d in LE_AUDIO_REREAD_MS), "le_audio_final")
            self._updating_ui = True
            try:
                self.le_audio_row.set_active(self._le_audio_switch.displayed)
            finally:
                self._updating_ui = False
        elif etype == "le_audio_ack":
            pass
        elif etype == "playback_state":
            self._playback_playing = bool(ev["playing"])
            icon = "media-playback-pause-symbolic" if self._playback_playing else "media-playback-start-symbolic"
            self.play_btn.set_icon_name(icon)
            img = self.remote_play_btn.get_child().get_first_child()
            if isinstance(img, Gtk.Image):
                img.set_from_icon_name(icon)
        elif etype == "sonic_play":
            stype = int(ev["sonic_type"])
            if ev["playing"]:
                self._sonic_playing_type = stype
                name = _(next((entry[1] for entry in SONIC_TYPES if entry[0] == stype), str(stype)))
                self.sonic_status_label.set_label(_("Playing: {name}").format(name=name))
                if stype in self._sonic_mode_buttons:
                    vol = self._sonic_volumes.get(stype, 50)
                    self._updating_ui = True
                    try:
                        self._sonic_mode_buttons[stype].set_active(True)
                        self.sonic_vol_scale.set_value(vol)
                        self.sonic_vol_label.set_label(_format_percent(vol))
                    finally:
                        self._updating_ui = False
                    self._sonic_selected_type = stype
                    self._rebuild_sonic_timer_buttons()
            elif self._sonic_playing_type == stype:
                self._sonic_playing_type = None
                self.sonic_status_label.set_label(_("Stopped"))
        elif etype == "sonic_timer":
            stype = int(ev["sonic_type"])
            tval = int(ev["timer_val"])
            if stype in (1, 2, 4) and tval > 0:
                self._sonic_timers[stype] = tval
                if stype == self._sonic_selected_type:
                    self._rebuild_sonic_timer_buttons()
        elif etype == "sonic_volume":
            stype = int(ev["sonic_type"])
            vol = max(0, min(100, int(ev["volume"])))
            if stype in (1, 2, 4):
                self._sonic_volumes[stype] = vol
                if stype == self._sonic_selected_type:
                    self._updating_ui = True
                    try:
                        self.sonic_vol_scale.set_value(vol)
                        self.sonic_vol_label.set_label(_format_percent(vol))
                    finally:
                        self._updating_ui = False
        elif etype == "eq_target":
            self._eq_type = ev["eq_type"] or self._eq_type
            self._apply_eq_target(ev["eq_bit"])
        elif etype == "eq_7band_low":
            for i, val in enumerate(ev["values"]):
                self._eq_7band_wire[i] = val
            self._apply_eq7_sliders()
        elif etype == "eq_7band_high":
            for i, val in enumerate(ev["values"]):
                self._eq_7band_wire[i + 4] = val
            self._apply_eq7_sliders()
        elif etype == "bass":
            self._updating_ui = True
            try:
                self.bass_scale.set_value(ev["db"])
                self.bass_label.set_label(_format_db(ev["db"]))
            finally:
                self._updating_ui = False
        elif etype == "treble":
            self._updating_ui = True
            try:
                self.treble_scale.set_value(ev["db"])
                self.treble_label.set_label(_format_db(ev["db"]))
            finally:
                self._updating_ui = False
        elif etype == "grey_bass":
            self._grey_bass_mask = ev["mask"]
            self._update_dynamic_sensitivity()
        elif etype == "grey_treble":
            self._grey_treble_mask = ev["mask"]
            self._update_dynamic_sensitivity()
        elif etype == "bt_out_ctrl":
            self._bt_out_enabled = bool(ev["enabled"])
            self._updating_ui = True
            try:
                self.bt_out_switch.set_active(self._bt_out_enabled)
            finally:
                self._updating_ui = False
        elif etype == "bt_out_paired":
            self._populate_bt_list(self._bt_paired_group, self._bt_paired_rows, ev["devices"], paired=True)
        elif etype == "bt_out_discovered":
            self._populate_bt_list(self._bt_disc_group, self._bt_disc_rows, ev["devices"], paired=False)
        elif etype in ("bt_out_conn_status", "bt_out_disconnect", "bt_out_unpair"):
            self._send(cmd_get_bt_out_paired())
        elif etype == "auracast_rx_current":
            if ev["status"] == 4 and ev["name"]:
                self.aura_rx_cur_row.set_subtitle(ev["name"])
            elif ev["status"] == 1:
                self.aura_rx_cur_row.set_subtitle(_("Search in progress…"))
            else:
                self.aura_rx_cur_row.set_subtitle(_("No broadcast selected"))
        elif etype == "auracast_rx_list":
            self._populate_auracast_rx_list(ev["broadcasts"])
        elif etype == "auracast_rx_scan_status":
            st = ev["status"]
            if st == 2:
                self.aura_rx_cur_row.set_subtitle(_("Scanning for Auracast™…"))
            elif st == 8:
                self._toast(_("Auracast™ broadcasts found."))
                self._send(cmd_auracast_rx_list())
            elif st == 4:
                self._toast(_("No Auracast™ broadcasts found."))
                self.aura_rx_cur_row.set_subtitle(_("No broadcasts found"))
            elif st == 1:
                self._toast(_("The Auracast™ scan failed."))
        elif etype == "auracast_rx_select":
            st = ev["status"]
            if st == 4:
                self._toast(_("Connected to the Auracast™ broadcast."))
                self._send(cmd_auracast_rx_cur_name())
            elif st in (1, 8) and self._pending_auracast_rx is not None:
                self._prompt_auracast_rx_password(self._pending_auracast_rx, wrong_pw=(st == 1))
            elif st == 2:
                self._toast(_("This Auracast™ broadcast could not be joined."))
        elif etype == "auracast_tx_mode":
            self._auracast_active = bool(ev["active"]) and not self._resend_lost_auracast_stop()
            self._auracast_private = bool(ev["private"])
            self._updating_ui = True
            try:
                self.aura_switch.set_active(self._auracast_active)
                if self._auracast_private:
                    self.aura_private_btn.set_active(True)
                else:
                    self.aura_public_btn.set_active(True)
            finally:
                self._updating_ui = False
            self._update_dynamic_sensitivity()
        elif etype == "auracast_tx_passwd":
            self._updating_ui = True
            try:
                self.aura_pw_row.set_text(ev["password"])
            finally:
                self._updating_ui = False
        elif etype == "auracast_tx_passwd_ack":
            self._toast(_("Auracast™ password saved."))
        elif etype == "source_error":
            was_aura = (self._source_switch.target or self._current_source) == "AURA"
            self._cancel_timers("source_poll")
            self._source_switch.on_event(ev, time.monotonic())
            self._apply_source(self._source_switch.confirmed)
            self._toast(
                _("Stop the Auracast™ broadcast first (Broadcast section).")
                if was_aura and self._auracast_active
                else _("The source cannot be changed right now.")
            )
            self._sys_raw.clear()
            self._send(cmd_get_system_value2())

    def _apply_system_state(self) -> None:
        st = decode_system_state(
            self._sys_raw.get("sys2"),
            self._sys_raw.get("sys3"),
            self._sys_raw.get("sys4"),
        )
        self._updating_ui = True
        try:
            if "volume_max" in st and st["volume_max"] > 0:
                self._volume_max = st["volume_max"]
                self.vol_scale.set_range(0, self._volume_max)
                self.compact_vol_scale.set_range(0, self._volume_max)
            if "volume" in st and not self._volume_echo_is_stale(st["volume"]):
                self._current_volume = st["volume"]
                self.vol_scale.set_value(self._current_volume)
                self.compact_vol_scale.set_value(self._current_volume)
                txt = f"{self._current_volume} / {self._volume_max}"
                self.vol_value_label.set_label(txt)
                self.compact_vol_label.set_label(txt)
            if st.get("mute") is not None:  # valeur inconnue : garder l'état affiché
                muted = bool(st["mute"])
                self._muted = muted
                icon = "audio-volume-muted-symbolic" if muted else "audio-volume-high-symbolic"
                tip = _("Unmute (M)") if muted else _("Mute (M)")
                for btn in (self.mute_btn, self.compact_mute_btn):
                    btn.set_active(muted)
                    btn.set_icon_name(icon)
                    _tip(btn, tip)
                    if muted:
                        btn.add_css_class("error")
                    else:
                        btn.remove_css_class("error")
            if "src_list_names" in st and st["src_list_names"]:
                ordered = [s for s in DEFAULT_SOURCES if s in st["src_list_names"]]
                for s in st["src_list_names"]:
                    if s not in ordered:
                        ordered.append(s)
                if ordered != self._available_sources:
                    self._available_sources = ordered
                    self._rebuild_source_buttons(ordered)
            prev_standby = self._standby
            prev_source = self._current_source
            if "standby" in st:
                self._standby = bool(st["standby"])
            if self._standby:
                # En veille : aucune source active, on décoche tous les boutons.
                for bmap in (self._source_buttons, self._compact_source_buttons):
                    for btn in bmap.values():
                        btn.set_active(False)
            elif "src_current" in st:
                res = self._source_switch.on_reported_source(st["src_current"], time.monotonic())
                if res == "confirmed":
                    self._cancel_timers("source_poll")
                self._current_source = self._source_switch.displayed
                for bmap in (self._source_buttons, self._compact_source_buttons):
                    btn = bmap.get(self._current_source)
                    if btn is not None:
                        btn.set_active(True)
            # Réveil (veille -> actif) ou changement de source : la platine rallume
            # ses enceintes ; on les recoupe si l'utilisateur a choisi « les garder coupées ».
            if not self._standby and (
                (prev_standby and not self._standby) or (prev_source != self._current_source)
            ):
                self._maybe_remute_speakers()
            if "eq_type" in st:
                self._eq_type = st["eq_type"]
            if "eq_target_bit" in st:
                self._eq_target_bit = st["eq_target_bit"]
                btn = self._eq_buttons.get(self._eq_target_bit)
                if btn is not None:
                    btn.set_active(True)
            if "eq_7band_nibbles" in st:
                self._eq_7band_wire = list(st["eq_7band_nibbles"])
                dbs = [wire_to_db(v) for v in self._eq_7band_wire]
                for idx, db in enumerate(dbs):
                    self._eq7_scales[idx].set_value(db)
                    self._eq7_labels[idx].set_label(_format_db(db))
                self.eq_curve.set_values(dbs)
            if "bass_db" in st:
                self.bass_scale.set_value(st["bass_db"])
                self.bass_label.set_label(_format_db(st["bass_db"]))
            if "treble_db" in st:
                self.treble_scale.set_value(st["treble_db"])
                self.treble_label.set_label(_format_db(st["treble_db"]))
            if "bt_out_enabled" in st:
                self._bt_out_enabled = bool(st["bt_out_enabled"])
                self.bt_out_switch.set_active(self._bt_out_enabled)
            if "le_audio_enabled" in st:
                res = self._le_audio_switch.on_state(bool(st["le_audio_enabled"]))
                if res == "confirmed":
                    self._cancel_timers(*(f"le_audio_poll_{d}" for d in LE_AUDIO_REREAD_MS), "le_audio_final")
                self.le_audio_row.set_active(self._le_audio_switch.displayed)
            if "auracast_tx_active" in st:
                self._auracast_active = bool(st["auracast_tx_active"])
                self.aura_switch.set_active(self._auracast_active)
            if "auracast_tx_private" in st:
                self._auracast_private = bool(st["auracast_tx_private"])
                if self._auracast_private:
                    self.aura_private_btn.set_active(True)
                else:
                    self.aura_public_btn.set_active(True)
        finally:
            self._updating_ui = False
        self._update_connection_indicators()
        self._update_dynamic_sensitivity()
