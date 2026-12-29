"""Section Sonic : ambiances, minuteries et volume."""

from __future__ import annotations

from PySide6.QtCore import Qt, QTimer
from PySide6.QtWidgets import QVBoxLayout, QWidget
from qfluentwidgets import BodyLabel

from ...i18n import _
from ...protocol import (
    SONIC_TIMERS_ALPHA_BETA,
    SONIC_TIMERS_PINK,
    SONIC_TYPES,
    SONIC_VOL_LEVELS,
    cmd_set_sonic_play,
    cmd_set_sonic_timer,
    cmd_set_sonic_volume,
)
from ..widgets import (
    Card,
    ChoicePills,
    FluentSlider,
    MainButton,
    MutedLabel,
    PageBase,
    PlainLabel,
    SettingRow,
    TextButton,
    WrapGrid,
    format_percent,
    heading,
    scroll_wrap,
)

SONIC_PINK = 4
LEVEL_PERCENT = {1: 25, 2: 50, 4: 80}


class SonicPage(PageBase):
    """Ambiances sonores jouées par la platine."""

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(controller, parent)
        self.selected = SONIC_TYPES[0][0]
        self._last_playing: int | None = None
        self._pending_volume: tuple[int, int] | None = None
        self._volume_timer = QTimer(self)
        self._volume_timer.setSingleShot(True)
        self._volume_timer.setInterval(100)
        self._volume_timer.timeout.connect(self._commit_volume)

        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(16, 10, 16, 10)
        box.setSpacing(8)

        box.addWidget(heading(_("Built-in Sonic mode")))
        box.addWidget(
            MutedLabel(_("Soundscapes played by the turntable itself (no audio from the PC or phone)."), wrap=True)
        )
        self.main_card = Card((12, 10, 12, 8), spacing=6)
        self.modes = ChoicePills([(t, _(label)) for t, label, _sub in SONIC_TYPES], columns=(3, 1), min_cell=110)
        self.modes.setAccessibleName(_("Soundscape"))
        self.modes.picked.connect(self._on_mode_picked)
        self.main_card.add(self.modes)
        self.mode_hint = PlainLabel("", muted=True)
        self.main_card.add(self.mode_hint)

        state_row = SettingRow(_("Status"))
        self.status_label = PlainLabel(_("Stopped"))
        self.status_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.start_btn = MainButton(_("Start"))
        self.stop_btn = TextButton(_("Stop"))
        self.start_btn.clicked.connect(self._on_start)
        self.stop_btn.clicked.connect(self._on_stop)
        state_row.add(self.status_label)
        state_row.add(self.start_btn)
        state_row.add(self.stop_btn)
        self.main_card.add(state_row)

        timer_row = SettingRow(_("Sleep timer"))
        self.timers = ChoicePills(columns=(3,), min_cell=60)
        self.timers.setAccessibleName(_("Sleep timer"))
        self.timers.picked.connect(self._on_timer_picked)
        timer_row.add(self.timers)
        self.main_card.add(timer_row)
        box.addWidget(self.main_card)

        box.addSpacing(6)
        box.addWidget(heading(_("Sonic volume")))
        self.volume_card = Card((12, 6, 12, 8), spacing=4)
        levels_row = SettingRow(_("Volume presets"))
        self.levels = WrapGrid((3,), 60)
        self.level_btns: dict[int, TextButton] = {}
        for code, label in SONIC_VOL_LEVELS:
            btn = TextButton(_(label), self.levels)
            btn.setMinimumWidth(40)
            btn.clicked.connect(lambda _checked=False, v=LEVEL_PERCENT[code]: self.volume.setValue(v))
            self.level_btns[code] = btn
        self.levels.set_cells(list(self.level_btns.values()))
        self.levels.prefer_width(270, 360)
        levels_row.add(self.levels)
        self.volume_card.add(levels_row)
        fine_row = SettingRow(_("Fine adjustment"))
        self.volume = FluentSlider(Qt.Orientation.Horizontal, 0, 100, _("Sonic volume"))
        self.volume.preferred_width = 212
        self.volume.user_changed.connect(self._on_volume_changed)
        self.volume.sync_needed.connect(self.sync)
        self.volume_label = BodyLabel(format_percent(50))
        self.volume_label.setMinimumWidth(50)
        self.volume_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.volume.valueChanged.connect(lambda v: self.volume_label.setText(format_percent(v)))
        fine_row.add(self.volume)
        fine_row.add(self.volume_label)
        self.volume_card.add(fine_row)
        box.addWidget(self.volume_card)

        self.scroll = scroll_wrap(body)
        self.outer.addWidget(self.scroll)
        self.start()

    # -- État --
    def set_controls(self, enabled: bool) -> None:
        self.main_card.setEnabled(enabled)
        self.volume_card.setEnabled(enabled)

    def _timer_options(self) -> list[tuple[int, str]]:
        return SONIC_TIMERS_PINK if self.selected == SONIC_PINK else SONIC_TIMERS_ALPHA_BETA

    def _timer_value(self) -> int:
        """Minuterie affichée : celle de la platine, ou la première si elle est inconnue."""
        options = self._timer_options()
        current = self.controller.state.sonic_timers.get(self.selected)
        return current if current in (v for v, _label in options) else options[0][0]

    def sync(self) -> None:
        st = self.controller.state
        names = {t: _(label) for t, label, _sub in SONIC_TYPES}
        if st.sonic_playing != self._last_playing:
            self._last_playing = st.sonic_playing
            if st.sonic_playing in names:
                self.selected = st.sonic_playing
        playing = st.sonic_playing
        self.status_label.setText(_("Stopped") if playing is None else _("Playing: {name}").format(name=names.get(playing, playing)))
        self.modes.set_current(self.selected)
        self.mode_hint.setText(next(_(sub) for t, _label, sub in SONIC_TYPES if t == self.selected))
        self.timers.set_options([(v, _(label)) for v, label in self._timer_options()])
        self.timers.prefer_width(270, 360)
        self.timers.set_current(self._timer_value())
        self.volume.sync(st.sonic_volumes.get(self.selected, 50))

    # -- Actions --
    def _on_mode_picked(self, stype: int) -> None:
        self._flush_volume()
        self.selected = stype
        self.volume.release_hold()
        self.sync()
        self.order_tabs()

    def _on_timer_picked(self, value: int) -> None:
        self.controller.state.sonic_timers[self.selected] = value
        self.controller.send(cmd_set_sonic_timer(self.selected, value))

    def _on_volume_changed(self, value: int) -> None:
        self.controller.state.sonic_volumes[self.selected] = value
        self._pending_volume = (self.selected, value)
        self._volume_timer.start()

    def _commit_volume(self) -> None:
        if self._pending_volume is not None:
            stype, value = self._pending_volume
            self._pending_volume = None
            self.controller.state.sonic_volumes[stype] = value  # un écho a pu l'écraser
            self.controller.send(cmd_set_sonic_volume(stype, value))

    def _flush_volume(self) -> None:
        self._volume_timer.stop()
        self._commit_volume()

    def _on_start(self) -> None:
        self._volume_timer.stop()
        self._pending_volume = None
        stype = self.selected
        ctl = self.controller
        ctl.send(cmd_set_sonic_timer(stype, self._timer_value()))
        ctl.send(cmd_set_sonic_volume(stype, self.volume.value()))
        ctl.send(cmd_set_sonic_play(stype, True))

    def _on_stop(self) -> None:
        for stype, _label, _sub in SONIC_TYPES:
            self.controller.send(cmd_set_sonic_play(stype, False))
        self.controller.state.sonic_playing = None
        self.controller.state_changed.emit()
