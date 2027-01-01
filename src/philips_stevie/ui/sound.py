"""Section Son & EQ : styles, profils, graves/aigus et 7 bandes."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402

from ..protocol import (
    EQ_7BAND_LABELS,
    EQ_SIMPLE_PRESETS,
    cmd_reset_bass_treble,
    cmd_reset_eq,
    cmd_set_bass,
    cmd_set_eq_7band,
    cmd_set_eq_simple,
    cmd_set_treble,
    db_to_wire,
    wire_to_db,
)
from ..i18n import _
from .common import _button, _fit, _format_db, _ltr, _name, _tip, _tip_if_cut, _toggle, _wrap_scroll
from .widgets import EqCurveWidget


class SoundPageMixin:
    """Section Son & EQ : styles, profils, graves/aigus et 7 bandes."""

    def _build_sound_page(self) -> Gtk.Widget:
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        box.set_margin_top(6)
        box.set_margin_bottom(6)
        box.set_margin_start(14)
        box.set_margin_end(14)

        # 6 built-in styles (compact header + 2×3 clean grid)
        eq_section = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=4)
        eq_hdr = Gtk.Label(label=_("Built-in sound style"), xalign=0.0)
        eq_hdr.add_css_class("heading")
        eq_section.append(eq_hdr)

        eq_flow = Gtk.FlowBox()
        eq_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        eq_flow.set_column_spacing(6)
        eq_flow.set_row_spacing(4)
        eq_flow.set_homogeneous(True)
        eq_flow.set_min_children_per_line(3)
        eq_flow.set_max_children_per_line(3)

        first_btn: Gtk.ToggleButton | None = None
        for bit, _key, label in EQ_SIMPLE_PRESETS:
            btn = _toggle(_(label))
            if first_btn is not None:
                btn.set_group(first_btn)
            else:
                first_btn = btn
            btn.connect("toggled", self._on_eq_preset_toggled, bit)
            self._eq_buttons[bit] = btn
            eq_flow.append(btn)
        eq_section.append(eq_flow)
        box.append(eq_section)
        self._sensitive_groups.append(eq_section)

        # PC Custom Presets in ONE row: ComboRow + Appliquer + "+" Popover + Trash
        pc_preset_list = Gtk.ListBox()
        pc_preset_list.set_selection_mode(Gtk.SelectionMode.NONE)
        pc_preset_list.add_css_class("boxed-list")

        self.preset_combo_row = Adw.ComboRow(title=_("PC presets"), model=self.preset_model, use_markup=False)
        self.preset_combo_row.connect("notify::selected", self._on_preset_row_selected)
        _tip_if_cut(self.preset_combo_row)

        apply_btn = _button(_("Apply"))
        apply_btn.add_css_class("suggested-action")
        apply_btn.set_valign(Gtk.Align.CENTER)
        apply_btn.connect("clicked", lambda _b: self._apply_selected_preset(self.preset_combo_row))
        self.preset_combo_row.add_suffix(apply_btn)

        # "+" MenuButton with Popover
        pop_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
        pop_box.set_margin_top(10)
        pop_box.set_margin_bottom(10)
        pop_box.set_margin_start(10)
        pop_box.set_margin_end(10)
        pop_title = Gtk.Label(label=_("Save current settings"), xalign=0.0)
        pop_title.add_css_class("heading")
        pop_box.append(pop_title)

        self.preset_name_entry = Gtk.Entry()
        self.preset_name_entry.set_placeholder_text(_("e.g. Vinyl, evening"))
        self.preset_name_entry.set_width_chars(22)
        self.preset_name_entry.connect("activate", self._on_save_preset_clicked)
        pop_box.append(self.preset_name_entry)

        pop_save_btn = _button(_("Save"))
        pop_save_btn.add_css_class("suggested-action")
        pop_save_btn.connect("clicked", self._on_save_preset_clicked)
        pop_box.append(pop_save_btn)

        self.preset_popover = Gtk.Popover()
        self.preset_popover.set_child(pop_box)

        add_btn = Gtk.MenuButton()
        add_btn.set_icon_name("list-add-symbolic")
        _tip(add_btn, _("Save a new PC preset"))
        add_btn.add_css_class("flat")
        add_btn.set_valign(Gtk.Align.CENTER)
        add_btn.set_popover(self.preset_popover)
        self.preset_combo_row.add_suffix(add_btn)

        del_btn = Gtk.Button.new_from_icon_name("user-trash-symbolic")
        _tip(del_btn, _("Delete this preset"))
        del_btn.add_css_class("flat")
        del_btn.set_valign(Gtk.Align.CENTER)
        del_btn.connect("clicked", self._on_delete_preset_clicked)
        self.preset_combo_row.add_suffix(del_btn)

        pc_preset_list.append(self.preset_combo_row)
        box.append(pc_preset_list)
        self._sensitive_groups.append(pc_preset_list)

        # Bass & Treble side-by-side compact card with inline reset button
        self.tone_group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        tone_hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        tone_hdr = Gtk.Label(label=_("Bass & Treble"), xalign=0.0, hexpand=True, wrap=True)
        tone_hdr.add_css_class("heading")
        tone_hdr_row.append(tone_hdr)
        reset_tone_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        reset_tone_btn.add_css_class("flat")
        _tip(reset_tone_btn, _("Reset bass and treble"))
        reset_tone_btn.connect("clicked", self._on_reset_tone_clicked)
        tone_hdr_row.append(reset_tone_btn)
        self.tone_group.append(tone_hdr_row)

        tone_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=14, homogeneous=True)
        tone_card.add_css_class("compact-vol-card")

        self.bass_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        bass_title = Gtk.Label(label=_("Bass"))
        self.bass_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -5, 5, 1)
        self.bass_scale.set_hexpand(True)
        self.bass_scale.set_size_request(60, -1)
        self.bass_scale.set_draw_value(False)
        self.bass_scale.add_mark(0, Gtk.PositionType.BOTTOM, None)
        self.bass_scale.set_value(0)  # comme son étiquette, avant toute lecture
        self.bass_scale.connect("value-changed", self._on_bass_changed)
        self.bass_label = Gtk.Label(label=_format_db(0))
        self.bass_label.add_css_class("numeric")
        self.bass_label.add_css_class("caption")
        self.bass_label.set_width_chars(5)
        self.bass_row.append(_fit(bass_title))
        self.bass_row.append(_ltr(self.bass_scale))
        self.bass_row.append(_ltr(self.bass_label))
        _name(self.bass_scale, _("Bass"))
        tone_card.append(self.bass_row)

        self.treble_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        treble_title = Gtk.Label(label=_("Treble"))
        self.treble_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, -5, 5, 1)
        self.treble_scale.set_hexpand(True)
        self.treble_scale.set_size_request(60, -1)
        self.treble_scale.set_draw_value(False)
        self.treble_scale.add_mark(0, Gtk.PositionType.BOTTOM, None)
        self.treble_scale.set_value(0)  # comme son étiquette, avant toute lecture
        self.treble_scale.connect("value-changed", self._on_treble_changed)
        self.treble_label = Gtk.Label(label=_format_db(0))
        self.treble_label.add_css_class("numeric")
        self.treble_label.add_css_class("caption")
        self.treble_label.set_width_chars(5)
        self.treble_row.append(_fit(treble_title))
        self.treble_row.append(_ltr(self.treble_scale))
        self.treble_row.append(_ltr(self.treble_label))
        _name(self.treble_scale, _("Treble"))
        tone_card.append(self.treble_row)

        self.tone_group.append(tone_card)
        box.append(self.tone_group)
        self._sensitive_groups.append(self.tone_group)

        # 7-band EQ with Cairo curve + inline reset button
        self.eq7_group = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=2)
        eq7_hdr_row = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        eq7_hdr = Gtk.Label(label=_("7-band equalizer (Custom)"), xalign=0.0, hexpand=True, wrap=True)
        eq7_hdr.add_css_class("heading")
        eq7_hdr_row.append(eq7_hdr)
        reset_eq_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        reset_eq_btn.add_css_class("flat")
        _tip(reset_eq_btn, _("Reset the 7-band equalizer"))
        reset_eq_btn.connect("clicked", self._on_reset_eq_clicked)
        eq7_hdr_row.append(reset_eq_btn)
        self.eq7_group.append(eq7_hdr_row)

        eq_card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
        eq_card.add_css_class("card")
        self.eq_curve = EqCurveWidget(height=64)
        eq_card.append(self.eq_curve)

        sliders_box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6, homogeneous=True)
        sliders_box.set_margin_top(0)
        sliders_box.set_margin_bottom(4)
        sliders_box.set_margin_start(6)
        sliders_box.set_margin_end(6)

        for idx, freq_label in enumerate(EQ_7BAND_LABELS):
            col = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=0)
            val_lbl = Gtk.Label(label=_format_db(0))
            val_lbl.add_css_class("caption")
            val_lbl.add_css_class("numeric")
            scale = Gtk.Scale.new_with_range(Gtk.Orientation.VERTICAL, -5, 5, 1)
            scale.set_inverted(True)
            scale.set_draw_value(False)
            scale.set_size_request(-1, 68)
            scale.add_mark(0, Gtk.PositionType.RIGHT, None)
            scale.set_value(0)
            scale.connect("value-changed", self._on_eq7_band_changed, idx)
            f_lbl = Gtk.Label(label=_(freq_label))
            f_lbl.add_css_class("caption")
            f_lbl.add_css_class("dim-label")
            scale.set_halign(Gtk.Align.CENTER)
            col.append(_fit(val_lbl))
            col.append(scale)
            col.append(_fit(f_lbl))
            _name(scale, _("{frequency} band").format(frequency=_(freq_label)))
            sliders_box.append(col)
            self._eq7_scales.append(scale)
            self._eq7_labels.append(val_lbl)

        eq_card.append(_ltr(sliders_box))
        self.eq7_group.append(eq_card)
        box.append(self.eq7_group)
        self._sensitive_groups.append(self.eq7_group)

        clamp = Adw.Clamp(maximum_size=560, tightening_threshold=380)
        clamp.set_child(box)
        return _wrap_scroll(clamp)

    def _apply_eq_target(self, bit: int) -> None:
        self._eq_target_bit = bit
        self._updating_ui = True
        try:
            btn = self._eq_buttons.get(bit)
            if btn is not None:
                btn.set_active(True)
        finally:
            self._updating_ui = False
        self._update_dynamic_sensitivity()

    def _apply_eq7_sliders(self) -> None:
        self._updating_ui = True
        try:
            dbs = [wire_to_db(v) for v in self._eq_7band_wire]
            for idx, db in enumerate(dbs):
                self._eq7_scales[idx].set_value(db)
                self._eq7_labels[idx].set_label(_format_db(db))
            self.eq_curve.set_values(dbs)
        finally:
            self._updating_ui = False

    def _refresh_preset_models(self, select_name: str | None = None) -> None:
        presets = self.config.get_eq_presets()
        self._preset_names = list(presets.keys())
        # Muter le modèle partagé fait varier la sélection des ComboRow (notify::selected) :
        # on neutralise la synchro croisée pendant toute la reconstruction pour éviter un
        # appel réentrant à set_selected() en pleine mutation (crash GTK).
        self._updating_ui = True
        try:
            while self.preset_model.get_n_items() > 0:
                self.preset_model.remove(0)
            for name in self._preset_names:
                self.preset_model.append(self.config.preset_label(name))
            if self._preset_names:
                idx = self._preset_names.index(select_name) if select_name in self._preset_names else 0
                for combo in (self.quick_preset_row, self.preset_combo_row, self.compact_preset_row):
                    combo.set_selected(idx)
        finally:
            self._updating_ui = False

    def _preset_rows(self) -> tuple[Adw.ComboRow, ...]:
        rows = []
        for attr in ("quick_preset_row", "preset_combo_row", "compact_preset_row"):
            row = getattr(self, attr, None)
            if row is not None:
                rows.append(row)
        return tuple(rows)

    def _sync_preset_selection(self, idx: int) -> None:
        # Les trois ComboRow partagent le modèle mais gardent chacune leur sélection :
        # on les aligne pour qu'un choix dans l'une se reflète partout.
        if idx == Gtk.INVALID_LIST_POSITION:
            return
        self._updating_ui = True
        try:
            for combo in self._preset_rows():
                if combo.get_selected() != idx:
                    combo.set_selected(idx)
        finally:
            self._updating_ui = False

    def _on_preset_row_selected(self, combo: Adw.ComboRow, _param: object) -> None:
        if self._updating_ui:
            return
        self._sync_preset_selection(combo.get_selected())

    def _apply_selected_preset(self, combo: Adw.ComboRow) -> None:
        idx = combo.get_selected()
        if idx == Gtk.INVALID_LIST_POSITION or idx >= len(self._preset_names):
            return
        self._sync_preset_selection(idx)
        name = self._preset_names[idx]
        p = self.config.get_eq_presets().get(name)
        if not p:
            return
        self._cancel_timers("bass", "treble", "eq7")
        bands = p["bands"]
        bass_db = int(p["bass"])
        treble_db = int(p["treble"])
        self._eq_7band_wire = [db_to_wire(b) for b in bands]
        self._apply_eq7_sliders()
        self._updating_ui = True
        try:
            self.bass_scale.set_value(bass_db)
            self.bass_label.set_label(_format_db(bass_db))
            self.treble_scale.set_value(treble_db)
            self.treble_label.set_label(_format_db(treble_db))
        finally:
            self._updating_ui = False
        self._apply_eq_target(0x80)
        self._send(cmd_set_eq_simple(0x80, eq_type=self._eq_type))
        for frame in cmd_set_eq_7band(self._eq_7band_wire):
            self._send(frame)
        self._send(cmd_set_bass(db_to_wire(bass_db)))
        self._send(cmd_set_treble(db_to_wire(treble_db)))
        self._toast(_("Preset applied: {name}").format(name=self.config.preset_label(name)))

    def _on_save_preset_clicked(self, _widget: Gtk.Widget) -> None:
        name = self.preset_name_entry.get_text().strip()
        if not name:
            self._toast(_("Enter a name for the preset."))
            return
        bands = [wire_to_db(v) for v in self._eq_7band_wire]
        bass = int(round(self.bass_scale.get_value()))
        treble = int(round(self.treble_scale.get_value()))
        name = self.config.save_eq_preset(name, bands, bass, treble)
        self.preset_name_entry.set_text("")
        self.preset_popover.popdown()
        self._refresh_preset_models(select_name=name)
        self._toast(_("Preset saved: {name}").format(name=self.config.preset_label(name)))

    def _on_delete_preset_clicked(self, _btn: Gtk.Button) -> None:
        idx = self.preset_combo_row.get_selected()
        if idx == Gtk.INVALID_LIST_POSITION or idx >= len(self._preset_names):
            return
        name = self._preset_names[idx]
        label = self.config.preset_label(name)
        if self.config.delete_eq_preset(name):
            self._refresh_preset_models()
            self._toast(_("Preset deleted: {name}").format(name=label))

    def _on_eq_preset_toggled(self, btn: Gtk.ToggleButton, bit: int) -> None:
        if self._updating_ui or not btn.get_active():
            return
        self._cancel_timers("bass", "treble", "eq7")  # sinon la platine repasserait en Custom juste après
        self._eq_target_bit = bit
        self._send(cmd_set_eq_simple(bit, eq_type=self._eq_type))
        self._update_dynamic_sensitivity()

    def _on_bass_changed(self, scale: Gtk.Scale) -> None:
        db = int(round(scale.get_value()))
        self.bass_label.set_label(_format_db(db))
        if self._updating_ui:
            return
        self._later("bass", 80, lambda: self._send(cmd_set_bass(db_to_wire(db))))

    def _on_treble_changed(self, scale: Gtk.Scale) -> None:
        db = int(round(scale.get_value()))
        self.treble_label.set_label(_format_db(db))
        if self._updating_ui:
            return
        self._later("treble", 80, lambda: self._send(cmd_set_treble(db_to_wire(db))))

    def _on_reset_tone_clicked(self, _btn: Gtk.Button) -> None:
        self._cancel_timers("bass", "treble")
        self._updating_ui = True
        try:
            self.bass_scale.set_value(0)
            self.treble_scale.set_value(0)
            self.bass_label.set_label(_format_db(0))
            self.treble_label.set_label(_format_db(0))
        finally:
            self._updating_ui = False
        for frame in cmd_reset_bass_treble():
            self._send(frame)
        self._toast(_("Bass and treble reset."))

    def _on_eq7_band_changed(self, scale: Gtk.Scale, idx: int) -> None:
        db = int(round(scale.get_value()))
        self._eq7_labels[idx].set_label(_format_db(db))
        self._eq_7band_wire[idx] = db_to_wire(db)
        self.eq_curve.set_values([wire_to_db(v) for v in self._eq_7band_wire])
        if self._updating_ui:
            return

        def commit() -> None:
            if self._eq_target_bit != 0x80:
                self._apply_eq_target(0x80)
                self._send(cmd_set_eq_simple(0x80, eq_type=self._eq_type))
            for frame in cmd_set_eq_7band(self._eq_7band_wire):
                self._send(frame)

        self._later("eq7", 100, commit)

    def _on_reset_eq_clicked(self, _btn: Gtk.Button) -> None:
        self._cancel_timers("eq7")
        self._eq_7band_wire = [6] * 7
        self._apply_eq7_sliders()
        self._send(cmd_reset_eq())
        self._toast(_("7-band equalizer reset."))
