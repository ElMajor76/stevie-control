"""Section Son & EQ : styles, profils, graves et aigus, égaliseur 7 bandes et écoute A/B."""

from __future__ import annotations

import logging

from PySide6.QtCore import QPoint, Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import (
    BodyLabel,
    FluentIcon,
    Flyout,
    FlyoutAnimationType,
    FlyoutViewBase,
    LineEdit,
)

from ...i18n import _, is_rtl
from ...protocol import EQ_7BAND_LABELS, EQ_SIMPLE_PRESETS
from ..language import isolate
from ..widgets import (
    Card,
    ChoicePills,
    EqAB,
    EqCurve,
    FluentSlider,
    MainButton,
    MutedLabel,
    PageBase,
    PlainLabel,
    PresetBar,
    ToggleTextButton,
    bands_to_db,
    format_db,
    heading,
    icon_button,
    plain_name,
    scroll_wrap,
    set_accessible,
)

log = logging.getLogger("philips_stevie")
PRESET_NAME_MAX = 40


class SavePresetView(FlyoutViewBase):
    """Saisie du nom d'un nouveau profil."""

    def __init__(self, on_save, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        box = QVBoxLayout(self)
        box.setContentsMargins(14, 12, 14, 12)
        box.setSpacing(8)
        box.addWidget(heading(_("Save current settings")))
        self.name_edit = LineEdit(self)
        self.name_edit.setPlaceholderText(_("e.g. Vinyl, evening"))
        self.name_edit.setAccessibleName(_("Preset name"))
        self.name_edit.setMaxLength(PRESET_NAME_MAX)
        self.name_edit.setMinimumWidth(240)
        box.addWidget(self.name_edit)
        self.save_btn = MainButton(_("Save"), self)
        box.addWidget(self.save_btn)
        self.save_btn.clicked.connect(lambda: on_save(self.name_edit.text()))
        self.name_edit.returnPressed.connect(lambda: on_save(self.name_edit.text()))


class ToneSlider(QWidget):
    """Titre, curseur −5 à +5 dB et valeur."""

    def __init__(self, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        row.addWidget(PlainLabel(title))
        self.slider = FluentSlider(Qt.Orientation.Horizontal, -5, 5, title, origin=0)
        row.addWidget(self.slider, 1)
        self.label = BodyLabel(format_db(0))
        self.label.setMinimumWidth(42)
        self.label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(self.label)
        self.slider.valueChanged.connect(lambda db: self.label.setText(format_db(db)))


class SoundPage(PageBase):
    """Styles intégrés, profils du PC, graves/aigus et égaliseur 7 bandes."""

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(controller, parent)
        self.ab = EqAB.of(controller)
        self.save_flyout: Flyout | None = None
        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(16, 4, 16, 6)
        box.setSpacing(4)

        box.addWidget(heading(_("Built-in sound style")))
        self.styles = ChoicePills(
            [(bit, _(label)) for bit, _key, label in EQ_SIMPLE_PRESETS],
            columns=(6, 3),
            min_cell=78,
            height=30,
            font_size=12,
        )
        self.styles.picked.connect(self._on_style_picked)
        box.addWidget(self.styles)

        self.presets = PresetBar(controller, _("PC presets"))
        self.add_btn = icon_button(FluentIcon.ADD, _("Save a new PC preset"))
        self.del_btn = icon_button(FluentIcon.DELETE, _("Delete this preset"))
        self.presets.row.addWidget(self.add_btn)
        self.presets.row.addWidget(self.del_btn)
        self.add_btn.clicked.connect(self.open_save_flyout)
        self.del_btn.clicked.connect(self._on_delete_preset)
        preset_card = Card((12, 4, 8, 4))
        preset_card.add(self.presets)
        box.addSpacing(2)
        box.addWidget(preset_card)

        self.tone_group = QWidget()
        tone = QVBoxLayout(self.tone_group)
        tone.setContentsMargins(0, 0, 0, 0)
        tone.setSpacing(2)
        self.reset_tone_btn = icon_button(FluentIcon.SYNC, _("Reset bass and treble"), size=26)
        self.reset_tone_btn.clicked.connect(controller.reset_tone)
        tone.addLayout(self._header(_("Bass & Treble"), self.reset_tone_btn))
        card = Card((12, 4, 12, 4))
        pair = QWidget()
        pair_row = QHBoxLayout(pair)
        pair_row.setContentsMargins(0, 0, 0, 0)
        pair_row.setSpacing(18)
        self.bass = ToneSlider(_("Bass"))
        self.treble = ToneSlider(_("Treble"))
        pair_row.addWidget(self.bass, 1)
        pair_row.addWidget(self.treble, 1)
        card.add(pair)
        tone.addWidget(card)
        self.bass.slider.user_changed.connect(lambda db: controller.set_tone(bass=db))
        self.treble.slider.user_changed.connect(lambda db: controller.set_tone(treble=db))
        box.addWidget(self.tone_group)

        self.eq_group = QWidget()
        eq = QVBoxLayout(self.eq_group)
        eq.setContentsMargins(0, 0, 0, 0)
        eq.setSpacing(2)
        self.ab_btn = ToggleTextButton(self)
        self.ab_btn.setFixedHeight(26)
        font = self.ab_btn.font()
        font.setPixelSize(12)
        self.ab_btn.setFont(font)
        self.ab_btn.clicked.connect(self._on_ab_clicked)
        self.reset_eq_btn = icon_button(FluentIcon.SYNC, _("Reset the 7-band equalizer"), size=26)
        self.reset_eq_btn.clicked.connect(self.ab.reset)
        eq.addLayout(self._header(_("7-band equalizer (Custom)"), self.ab_btn, self.reset_eq_btn))
        eq_card = Card((8, 8, 8, 4), spacing=2)
        self.curve = EqCurve(62)
        eq_card.add(self.curve, 1)
        columns = QWidget()
        columns.setLayoutDirection(Qt.LayoutDirection.LeftToRight)  # des graves aux aigus, comme la courbe
        cols = QHBoxLayout(columns)
        cols.setContentsMargins(0, 0, 0, 0)
        cols.setSpacing(0)
        self.band_sliders: list[FluentSlider] = []
        self.band_labels: list[MutedLabel] = []
        for i, freq in enumerate(EQ_7BAND_LABELS):
            col = QVBoxLayout()
            col.setSpacing(0)
            value = MutedLabel(format_db(0))
            slider = FluentSlider(Qt.Orientation.Vertical, -5, 5, _("{frequency} band").format(frequency=_(freq)), origin=0)
            slider.setFixedHeight(100)
            slider.user_changed.connect(lambda db, idx=i: self._on_band_changed(idx, db))
            slider.sync_needed.connect(self.sync)
            col.addWidget(value, 0, Qt.AlignmentFlag.AlignHCenter)
            col.addWidget(slider, 0, Qt.AlignmentFlag.AlignHCenter)
            col.addWidget(MutedLabel(_(freq)), 0, Qt.AlignmentFlag.AlignHCenter)
            cols.addLayout(col, 1)
            self.band_sliders.append(slider)
            self.band_labels.append(value)
        eq_card.add(columns)
        eq.addWidget(eq_card)
        box.addWidget(self.eq_group)

        for tone_slider in (self.bass.slider, self.treble.slider):
            tone_slider.sync_needed.connect(self.sync)
        self.ab.changed.connect(self.sync)
        self.scroll = scroll_wrap(body)
        self.outer.addWidget(self.scroll)
        self.start()

    @staticmethod
    def _header(title: str, *buttons: QWidget) -> QHBoxLayout:
        row = QHBoxLayout()
        row.setSpacing(6)
        row.addWidget(heading(title), 1)
        for btn in buttons:
            row.addWidget(btn)
        return row

    # -- État --
    def set_controls(self, enabled: bool) -> None:
        for group in (self.styles, self.presets, self.tone_group, self.eq_group):
            group.setEnabled(enabled)
        if not enabled and self.save_flyout is not None:
            self.save_flyout.close()

    def sync(self) -> None:
        st = self.controller.state
        self.styles.set_current(st.eq_target)
        self.bass.slider.sync(st.bass_db)
        self.treble.slider.sync(st.treble_db)
        self.bass.setEnabled(not st.grey_bass_mask & st.eq_target)
        self.treble.setEnabled(not st.grey_treble_mask & st.eq_target)
        for slider, db in zip(self.band_sliders, bands_to_db(st.bands)):
            slider.setEnabled(not self.ab.locked)
            slider.sync(db)
        self._show_bands()
        self._show_ab()

    def _show_bands(self) -> None:
        values = [s.value() for s in self.band_sliders]
        for label, db in zip(self.band_labels, values):
            label.setText(format_db(db))
        self.curve.set_values(values, bands_to_db(self.ab.personal_bands) if self.ab.locked else None)

    def _show_ab(self) -> None:
        ab = self.ab
        if ab.locked:
            text, tip = _("B: flat 0 dB"), _("Return to my curve")
        elif ab.can_restore:
            text, tip = _("Restore my curve"), _("Restores the curve you had before comparing with flat")
        else:
            text, tip = _("A: my curve"), _("Compare with flat (0 dB)")
        if self.ab_btn.text() != text:
            self.ab_btn.setText(text)
            set_accessible(self.ab_btn, _("A/B comparison, {state}").format(state=text), tip)
        self.ab_btn.setChecked(ab.locked)
        self.ab_btn.setEnabled(ab.ready)
        self.reset_eq_btn.setEnabled(not ab.locked)

    # -- Actions --
    def _on_style_picked(self, bit: int) -> None:
        self.ab.set_style(bit)
        self.sync()

    def _on_band_changed(self, index: int, db: int) -> None:
        self.ab.edit_band(index, db)
        self._show_bands()

    def _on_ab_clicked(self) -> None:
        self.ab.toggle()
        self.sync()

    def open_save_flyout(self) -> None:
        if self.save_flyout is not None:
            return
        view = SavePresetView(self._save_preset)
        flyout = Flyout(view, self.window())
        self.save_flyout = flyout
        flyout.closed.connect(self._on_flyout_closed)
        flyout.show()  # pour connaître sa taille
        anchor = self.add_btn.mapToGlobal(QPoint(0 if is_rtl() else self.add_btn.width(), self.add_btn.height()))
        left = anchor.x() - 15 if is_rtl() else anchor.x() - flyout.width() + 15
        flyout.exec(QPoint(left, anchor.y()), FlyoutAnimationType.DROP_DOWN)
        view.name_edit.setFocus()

    def _on_flyout_closed(self) -> None:
        self.save_flyout = None

    def _save_preset(self, text: str) -> None:
        ctl = self.controller
        name = plain_name(text, PRESET_NAME_MAX)
        if not name:
            ctl.toast.emit(_("Enter a name for the preset."), "warning")
            return
        # Pendant l'écoute à plat, c'est la courbe personnelle qui est enregistrée.
        bands = bands_to_db(self.ab.personal_bands)
        try:
            key = ctl.config.save_eq_preset(name, bands, self.bass.slider.value(), self.treble.slider.value())
        except OSError as exc:
            log.warning("Profil non enregistré : %s", exc)
            ctl.toast.emit(_("The preset could not be saved."), "error")
            return
        if self.save_flyout is not None:
            self.save_flyout.close()
        ctl.presets_changed.emit()
        self.presets.combo.reload(select=key)
        ctl.toast.emit(_("Preset saved: {name}").format(name=isolate(ctl.config.preset_label(key))), "success")

    def _on_delete_preset(self) -> None:
        ctl = self.controller
        name = self.presets.combo.current_name()
        if not name:
            return
        label = ctl.config.preset_label(name)
        try:
            deleted = ctl.config.delete_eq_preset(name)
        except OSError as exc:
            log.warning("Profil non supprimé : %s", exc)
            ctl.toast.emit(_("The preset could not be deleted."), "error")
            return
        if deleted:
            ctl.presets_changed.emit()
            ctl.toast.emit(_("Preset deleted: {name}").format(name=isolate(label)), "success")
