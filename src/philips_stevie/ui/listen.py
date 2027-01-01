"""Section Écoute : source, volume, sourdine et lecture."""

from __future__ import annotations

import time

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from ..protocol import (
    PLAYBACK_NEXT,
    PLAYBACK_PLAY_PAUSE,
    PLAYBACK_PREV,
    SOURCE_IDS,
    SOURCE_LABELS,
    cmd_get_playback_ctrl,
    cmd_get_system_value2,
    cmd_playback_ctrl,
    cmd_set_mute,
    cmd_set_source,
    cmd_set_volume,
)
from ..source_switch import SOURCE_SWITCH_POLL_MS
from ..i18n import _, keep_ltr
from .common import _button, _group, _ltr, _name, _tip, _tip_if_cut, _toggle, _wrap_scroll


class ListenPageMixin:
    """Section Écoute : source, volume, sourdine et lecture."""

    _volume_target: int | None = None
    _volume_settle_until: float = 0.0

    def _build_listen_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(14)
        box.set_margin_bottom(14)
        box.set_margin_start(14)
        box.set_margin_end(14)

        # Source pills
        src_group = _group(_("Audio source"))
        self._src_flow = Gtk.FlowBox()
        self._src_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._src_flow.set_column_spacing(6)
        self._src_flow.set_row_spacing(6)
        self._src_flow.set_homogeneous(True)
        self._src_flow.set_min_children_per_line(2)
        self._src_flow.set_max_children_per_line(4)
        src_group.add(self._src_flow)
        box.append(src_group)
        self._sensitive_groups.append(src_group)

        # Sleek volume card (Mute toggle + slider + -/+ + X / 32)
        vol_group = _group(_("Volume"))
        vol_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        vol_card.add_css_class("compact-vol-card")

        self.mute_btn = Gtk.ToggleButton()
        self.mute_btn.set_icon_name("audio-volume-high-symbolic")
        self.mute_btn.add_css_class("flat")
        self.mute_btn.add_css_class("circular")
        _tip(self.mute_btn, _("Mute (M)"))
        self.mute_btn.set_valign(Gtk.Align.CENTER)
        self.mute_btn.connect("toggled", self._on_mute_btn_toggled)
        vol_card.append(self.mute_btn)

        vol_minus = Gtk.Button.new_from_icon_name("list-remove-symbolic")
        vol_minus.add_css_class("flat")
        _tip(vol_minus, _("Volume down (↓)"))
        vol_minus.set_valign(Gtk.Align.CENTER)
        vol_minus.connect("clicked", lambda _b: self._nudge_volume(-1))
        vol_card.append(vol_minus)

        self.vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 32, 1)
        self.vol_scale.set_hexpand(True)
        _name(self.vol_scale, _("Volume"))
        self.vol_scale.set_draw_value(False)
        self.vol_scale.connect("value-changed", self._on_volume_changed)
        vol_card.append(self.vol_scale)

        vol_plus = Gtk.Button.new_from_icon_name("list-add-symbolic")
        vol_plus.add_css_class("flat")
        _tip(vol_plus, _("Volume up (↑)"))
        vol_plus.set_valign(Gtk.Align.CENTER)
        vol_plus.connect("clicked", lambda _b: self._nudge_volume(+1))
        vol_card.append(vol_plus)

        self.vol_value_label = Gtk.Label(label="0 / 32")
        self.vol_value_label.add_css_class("numeric")
        self.vol_value_label.set_width_chars(7)
        vol_card.append(self.vol_value_label)

        vol_group.add(_ltr(vol_card))
        box.append(vol_group)
        self._sensitive_groups.append(vol_group)

        # Centered Playback controls
        pb_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8, halign=Gtk.Align.CENTER)
        pb_box.set_margin_top(6)
        pb_box.set_margin_bottom(6)

        pb_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=18, halign=Gtk.Align.CENTER)
        prev_btn = Gtk.Button.new_from_icon_name("media-skip-backward-symbolic")
        _tip(prev_btn, _("Previous"))
        prev_btn.add_css_class("circular")
        prev_btn.add_css_class("transport-side")
        prev_btn.set_valign(Gtk.Align.CENTER)
        prev_btn.connect("clicked", lambda _b: self._send_playback(PLAYBACK_PREV))
        pb_row.append(prev_btn)

        self.play_btn = Gtk.Button.new_from_icon_name("media-playback-start-symbolic")
        # TRANSLATORS: "Space" is the space bar
        _tip(self.play_btn, _("Play / Pause (Space)"))
        self.play_btn.add_css_class("circular")
        self.play_btn.add_css_class("suggested-action")
        self.play_btn.add_css_class("transport-play")
        self.play_btn.connect("clicked", lambda _b: self._send_playback(PLAYBACK_PLAY_PAUSE))
        pb_row.append(self.play_btn)

        next_btn = Gtk.Button.new_from_icon_name("media-skip-forward-symbolic")
        _tip(next_btn, _("Next"))
        next_btn.add_css_class("circular")
        next_btn.add_css_class("transport-side")
        next_btn.set_valign(Gtk.Align.CENTER)
        next_btn.connect("clicked", lambda _b: self._send_playback(PLAYBACK_NEXT))
        pb_row.append(next_btn)

        pb_box.append(_ltr(pb_row))
        # TRANSLATORS: keyboard shortcuts; "Space" is the space bar, M is the M key
        hint = Gtk.Label(label=_("Space: play/pause  •  M: mute  •  ↑/↓: volume  •  1–4: source"))
        hint.add_css_class("caption")
        hint.add_css_class("dim-label")
        hint.set_justify(Gtk.Justification.CENTER)
        hint.set_wrap(True)
        pb_box.append(hint)

        box.append(pb_box)
        self._sensitive_groups.append(pb_row)

        # Single-row Quick PC Preset selector
        preset_group = _group(_("Quick EQ preset (PC)"))
        self.quick_preset_row = Adw.ComboRow(title=_("Saved preset"), model=self.preset_model, use_markup=False)
        self.quick_preset_row.connect("notify::selected", self._on_preset_row_selected)
        _tip_if_cut(self.quick_preset_row)
        quick_apply = _button(_("Apply"))
        quick_apply.add_css_class("suggested-action")
        quick_apply.set_valign(Gtk.Align.CENTER)
        quick_apply.connect("clicked", lambda _b: self._apply_selected_preset(self.quick_preset_row))
        self.quick_preset_row.add_suffix(quick_apply)
        preset_group.add(self.quick_preset_row)
        box.append(preset_group)
        self._sensitive_groups.append(preset_group)

        clamp = Adw.Clamp(maximum_size=540, tightening_threshold=380)
        clamp.set_child(box)
        return _wrap_scroll(clamp)

    def _rebuild_source_buttons(self, sources: list[str]) -> None:
        for flow, btn_map in (
            (self._src_flow, self._source_buttons),
            (self._compact_src_flow, self._compact_source_buttons),
        ):
            while (child := flow.get_first_child()) is not None:
                flow.remove(child)
            btn_map.clear()
            first_btn: Gtk.ToggleButton | None = None
            for src in sources:
                if src not in SOURCE_IDS:
                    continue
                btn = _toggle(keep_ltr(_(SOURCE_LABELS.get(src, src))))
                if first_btn is not None:
                    btn.set_group(first_btn)
                else:
                    first_btn = btn
                btn.connect("toggled", self._on_source_toggled, src)
                btn_map[src] = btn
                flow.append(btn)

    def _set_volume_ui(self, vol: int) -> None:
        self._updating_ui = True
        try:
            self._current_volume = max(0, min(self._volume_max, vol))
            self.vol_scale.set_value(self._current_volume)
            self.compact_vol_scale.set_value(self._current_volume)
            txt = f"{self._current_volume} / {self._volume_max}"
            self.vol_value_label.set_label(txt)
            self.compact_vol_label.set_label(txt)
        finally:
            self._updating_ui = False

    def _set_muted_ui(self, muted: bool) -> None:
        self._muted = muted
        icon = "audio-volume-muted-symbolic" if muted else "audio-volume-high-symbolic"
        tip = _("Unmute (M)") if muted else _("Mute (M)")
        self._updating_ui = True
        try:
            for btn in (self.mute_btn, self.compact_mute_btn):
                btn.set_active(muted)
                btn.set_icon_name(icon)
                _tip(btn, tip)
                if muted:
                    btn.add_css_class("error")
                else:
                    btn.remove_css_class("error")
        finally:
            self._updating_ui = False

    def _apply_source(self, name: str) -> None:
        self._current_source = name
        self._updating_ui = True
        try:
            for bmap in (self._source_buttons, self._compact_source_buttons):
                btn = bmap.get(name)
                if btn is not None:
                    btn.set_active(True)
        finally:
            self._updating_ui = False
        self._update_connection_indicators()
        self._update_dynamic_sensitivity()

    def _begin_source_switch(self, src_name: str, frame: bytes) -> bool:
        if not self.client.is_connected or self.ota.is_active:
            return False
        if not self._source_switch.request(src_name, time.monotonic()):
            return False
        self._apply_source(src_name)
        self._send(frame)
        self._later("source_poll", SOURCE_SWITCH_POLL_MS, self._poll_source_switch)
        return True

    def _poll_source_switch(self) -> None:
        if not self._source_switch.pending or not self.client.is_connected or self.ota.is_active:
            return
        if self._source_switch.finish_timeout(time.monotonic()):
            self._apply_source(self._source_switch.confirmed)
            self._toast(_("The source change was not confirmed by the turntable."))
            return
        self._sys_raw.clear()
        self._send(cmd_get_system_value2())
        self._later("source_poll", SOURCE_SWITCH_POLL_MS, self._poll_source_switch)

    def _on_source_toggled(self, btn: Gtk.ToggleButton, src_name: str) -> None:
        if self._updating_ui or not btn.get_active():
            return
        src_id = SOURCE_IDS.get(src_name)
        if src_id is None:
            return
        if not self._begin_source_switch(src_name, cmd_set_source(src_id)):
            self._apply_source(self._source_switch.displayed)

    def _nudge_volume(self, delta: int) -> None:
        new_val = max(0, min(self._volume_max, self._current_volume + delta))
        self.vol_scale.set_value(new_val)

    def _on_volume_changed(self, scale: Gtk.Scale) -> None:
        if self._updating_ui:
            return
        val = int(round(scale.get_value()))
        self._current_volume = max(0, min(self._volume_max, val))
        self._updating_ui = True
        try:
            other = self.compact_vol_scale if scale is self.vol_scale else self.vol_scale
            other.set_value(self._current_volume)
            txt = f"{self._current_volume} / {self._volume_max}"
            self.vol_value_label.set_label(txt)
            self.compact_vol_label.set_label(txt)
        finally:
            self._updating_ui = False
        self._volume_target = self._current_volume

        def commit() -> None:
            # Fenêtre de stabilisation : la platine peut renvoyer l'ancien volume
            # juste après notre écriture ; on ignore cet écho en retard.
            self._volume_settle_until = time.monotonic() + 0.5
            self._send(cmd_set_volume(self._current_volume))

        self._later("volume", 80, commit)

    def _volume_echo_is_stale(self, vol: int) -> bool:
        """Vrai si `vol` est un écho en retard de la platine pendant qu'on règle le volume."""
        target = getattr(self, "_volume_target", None)
        if target is None or vol == target:
            return False
        if "volume" in self._timers:  # envoi encore en attente
            return True
        return time.monotonic() < getattr(self, "_volume_settle_until", 0.0)

    def _toggle_mute(self) -> None:
        new_muted = not self._muted
        self._set_muted_ui(new_muted)
        self._send(cmd_set_mute(new_muted))

    def _on_mute_btn_toggled(self, btn: Gtk.ToggleButton) -> None:
        if self._updating_ui:
            return
        muted = btn.get_active()
        self._set_muted_ui(muted)
        self._send(cmd_set_mute(muted))

    def _send_playback(self, code: int) -> None:
        self._send(cmd_playback_ctrl(code))
        if code == PLAYBACK_PLAY_PAUSE:
            self._later("playback_read", 250, lambda: self._send(cmd_get_playback_ctrl()))
