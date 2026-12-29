"""Section Sonic : ambiances, minuteries et volume."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from ..protocol import (
    SONIC_TIMERS_ALPHA_BETA,
    SONIC_TIMERS_PINK,
    SONIC_TYPES,
    SONIC_VOL_LEVELS,
    cmd_set_sonic_play,
    cmd_set_sonic_timer,
    cmd_set_sonic_volume,
)
from ..i18n import _
from .common import _button, _choice_row, _fit, _format_percent, _group, _ltr, _name, _toggle, _wrap_scroll


class SonicPageMixin:
    """Section Sonic : ambiances, minuteries et volume."""

    def _build_sonic_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=14)
        box.set_margin_top(16)
        box.set_margin_bottom(16)
        box.set_margin_start(16)
        box.set_margin_end(16)

        sonic_group = _group(
            _("Built-in Sonic mode"),
            _("Soundscapes played by the turntable itself (no audio from the PC or phone)."),
        )

        mode_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        mode_box.add_css_class("linked")
        mode_box.set_valign(Gtk.Align.CENTER)
        first_sm: Gtk.ToggleButton | None = None
        for stype, label, _sub in SONIC_TYPES:
            tb = _toggle(_(label))
            if first_sm is not None:
                tb.set_group(first_sm)
            else:
                first_sm = tb
                tb.set_active(True)
            tb.connect("toggled", self._on_sonic_mode_toggled, stype)
            self._sonic_mode_buttons[stype] = tb
            mode_box.append(tb)
        mode_row = _choice_row(_("Soundscape"), mode_box)
        sonic_group.add(mode_row)

        play_row = Adw.ActionRow(title=_("Status"), use_markup=False)
        self.sonic_status_label = Gtk.Label(label=_("Stopped"))
        self.sonic_status_label.add_css_class("dim-label")
        play_row.add_suffix(_fit(self.sonic_status_label))
        self.sonic_start_btn = _button(_("Start"))
        self.sonic_start_btn.add_css_class("suggested-action")
        self.sonic_start_btn.set_valign(Gtk.Align.CENTER)
        self.sonic_start_btn.connect("clicked", self._on_sonic_play_clicked)
        play_row.add_suffix(self.sonic_start_btn)
        self.sonic_stop_btn = _button(_("Stop"))
        self.sonic_stop_btn.set_valign(Gtk.Align.CENTER)
        self.sonic_stop_btn.connect("clicked", self._on_sonic_stop_clicked)
        play_row.add_suffix(self.sonic_stop_btn)
        sonic_group.add(play_row)

        self.sonic_timer_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        self.sonic_timer_box.add_css_class("linked")
        self.sonic_timer_box.set_valign(Gtk.Align.CENTER)
        widest = Gtk.Box()
        for _value, label in SONIC_TIMERS_PINK:
            widest.append(_toggle(_(label)))
        self.sonic_timer_row = _choice_row(_("Sleep timer"), self.sonic_timer_box, widest)
        sonic_group.add(self.sonic_timer_row)

        box.append(sonic_group)
        self._sensitive_groups.append(sonic_group)

        vol_group = _group(_("Sonic volume"))
        svol_preset_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        svol_preset_box.add_css_class("linked")
        svol_preset_box.set_valign(Gtk.Align.CENTER)
        for code, lbl in SONIC_VOL_LEVELS:
            val = {1: 25, 2: 50, 4: 80}[code]
            b = _fit(Gtk.Button(label=_(lbl)))
            b.connect("clicked", lambda _b, v=val: self._set_sonic_vol_preset(v))
            svol_preset_box.append(b)
        vol_group.add(_choice_row(_("Volume presets"), svol_preset_box))

        svol_slider_row = Adw.ActionRow(title=_("Fine adjustment"), use_markup=False)
        self.sonic_vol_label = Gtk.Label(label=_format_percent(50))
        self.sonic_vol_label.add_css_class("numeric")
        self.sonic_vol_label.set_width_chars(5)
        self.sonic_vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 100, 1)
        self.sonic_vol_scale.set_size_request(140, -1)
        self.sonic_vol_scale.set_hexpand(True)
        self.sonic_vol_scale.set_draw_value(False)
        self.sonic_vol_scale.set_value(50)
        self.sonic_vol_scale.connect("value-changed", self._on_sonic_vol_changed)
        _name(self.sonic_vol_scale, _("Sonic volume"))
        svol_slider_row.add_suffix(_ltr(self.sonic_vol_scale))
        svol_slider_row.add_suffix(self.sonic_vol_label)
        vol_group.add(svol_slider_row)

        box.append(vol_group)
        self._sensitive_groups.append(vol_group)

        clamp = Adw.Clamp(maximum_size=540, tightening_threshold=380)
        clamp.set_child(box)
        return _wrap_scroll(clamp)

    def _rebuild_sonic_timer_buttons(self) -> None:
        while (child := self.sonic_timer_box.get_first_child()) is not None:
            self.sonic_timer_box.remove(child)
        self._sonic_timer_buttons.clear()
        opts = SONIC_TIMERS_PINK if self._sonic_selected_type == 4 else SONIC_TIMERS_ALPHA_BETA
        cur_timer = self._sonic_timers.get(self._sonic_selected_type, opts[0][0])
        first_tb: Gtk.ToggleButton | None = None
        matched = False
        for tval, lbl in opts:
            tb = _toggle(_(lbl))
            if first_tb is not None:
                tb.set_group(first_tb)
            else:
                first_tb = tb
            if tval == cur_timer:
                tb.set_active(True)
                matched = True
            tb.connect("toggled", self._on_sonic_timer_toggled, tval)
            self._sonic_timer_buttons.append((tval, tb))
            self.sonic_timer_box.append(tb)
        if not matched and self._sonic_timer_buttons:
            self._updating_ui = True
            try:
                self._sonic_timer_buttons[0][1].set_active(True)
            finally:
                self._updating_ui = False

    def _on_sonic_mode_toggled(self, btn: Gtk.ToggleButton, stype: int) -> None:
        if self._updating_ui or not btn.get_active():
            return
        self._sonic_selected_type = stype
        self._rebuild_sonic_timer_buttons()
        vol = self._sonic_volumes.get(stype, 50)
        self._updating_ui = True
        try:
            self.sonic_vol_scale.set_value(vol)
            self.sonic_vol_label.set_label(_format_percent(vol))
        finally:
            self._updating_ui = False

    def _on_sonic_timer_toggled(self, btn: Gtk.ToggleButton, tval: int) -> None:
        if self._updating_ui or not btn.get_active():
            return
        self._sonic_timers[self._sonic_selected_type] = tval
        self._send(cmd_set_sonic_timer(self._sonic_selected_type, tval))

    def _set_sonic_vol_preset(self, vol: int) -> None:
        self.sonic_vol_scale.set_value(vol)

    def _on_sonic_vol_changed(self, scale: Gtk.Scale) -> None:
        vol = int(round(scale.get_value()))
        self.sonic_vol_label.set_label(_format_percent(vol))
        if self._updating_ui:
            return
        stype = self._sonic_selected_type
        self._sonic_volumes[stype] = vol
        if self._sonic_vol_timer is not None:
            GLib.source_remove(self._sonic_vol_timer)

        def commit() -> bool:
            self._sonic_vol_timer = None
            self._send(cmd_set_sonic_volume(stype, self._sonic_volumes[stype]))
            return False

        self._sonic_vol_timer = GLib.timeout_add(100, commit)

    def _on_sonic_play_clicked(self, _btn: Gtk.Button) -> None:
        stype = self._sonic_selected_type
        self._send(cmd_set_sonic_timer(stype, self._sonic_timers.get(stype, 4)))
        self._send(cmd_set_sonic_volume(stype, self._sonic_volumes.get(stype, 50)))
        self._send(cmd_set_sonic_play(stype, True))

    def _on_sonic_stop_clicked(self, _btn: Gtk.Button) -> None:
        for stype in (1, 2, 4):
            self._send(cmd_set_sonic_play(stype, False))
        self._sonic_playing_type = None
        self.sonic_status_label.set_label(_("Stopped"))
