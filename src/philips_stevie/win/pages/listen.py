"""Section Écoute : source, volume, sourdine, lecture et profil EQ rapide."""

from __future__ import annotations

from PySide6.QtCore import QSize, Qt
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon, PrimaryToolButton, ToolButton, setCustomStyleSheet

from ...i18n import _
from ...protocol import PLAYBACK_NEXT, PLAYBACK_PLAY_PAUSE, PLAYBACK_PREV
from ..widgets import (
    NEXT_ICON,
    PREVIOUS_ICON,
    Card,
    MutedLabel,
    PageBase,
    PresetBar,
    SourcePills,
    VolumeBar,
    heading,
    icon_button,
    scroll_wrap,
    set_accessible,
)


def _round(button, size: int, icon_size: int, name: str):
    button.setFixedSize(size, size)
    button.setIconSize(QSize(icon_size, icon_size))
    qss = f"{name}{{border-radius: {size // 2}px;}}"
    setCustomStyleSheet(button, qss, qss)
    return button


class ListenPage(PageBase):
    """Source, volume, lecture et profil EQ rapide."""

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(controller, parent)
        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(16, 10, 16, 10)
        box.setSpacing(8)

        box.addWidget(heading(_("Audio source")))
        self.sources = SourcePills(controller)
        box.addWidget(self.sources)

        box.addSpacing(6)
        box.addWidget(heading(_("Volume")))
        self.volume = VolumeBar(controller)
        volume_card = Card((12, 10, 14, 10))
        volume_card.add(self.volume)
        box.addWidget(volume_card)

        box.addSpacing(8)
        self.transport = QWidget()
        self.transport.setLayoutDirection(Qt.LayoutDirection.LeftToRight)  # comme sur tous les lecteurs
        row = QHBoxLayout(self.transport)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(18)
        self.prev_btn = _round(icon_button(PREVIOUS_ICON, _("Previous"), cls=ToolButton), 44, 18, "ToolButton")
        self.play_btn = _round(PrimaryToolButton(FluentIcon.PLAY_SOLID), 58, 22, "PrimaryToolButton")
        self.next_btn = _round(icon_button(NEXT_ICON, _("Next"), cls=ToolButton), 44, 18, "ToolButton")
        row.addStretch(1)
        for btn, code in (
            (self.prev_btn, PLAYBACK_PREV),
            (self.play_btn, PLAYBACK_PLAY_PAUSE),
            (self.next_btn, PLAYBACK_NEXT),
        ):
            btn.clicked.connect(lambda _checked=False, c=code: controller.playback(c))
            row.addWidget(btn, 0, Qt.AlignmentFlag.AlignVCenter)
        row.addStretch(1)
        box.addWidget(self.transport)
        hint = MutedLabel(_("Space: play/pause  •  M: mute  •  ↑/↓: volume  •  1–4: source"), wrap=True)
        hint.setAlignment(Qt.AlignmentFlag.AlignCenter)
        box.addWidget(hint)

        box.addSpacing(6)
        box.addWidget(heading(_("Quick EQ preset (PC)")))
        self.presets = PresetBar(controller, _("Saved preset"))
        preset_card = Card((12, 8, 12, 8))
        preset_card.add(self.presets)
        box.addWidget(preset_card)

        self._groups = [self.sources, self.volume, self.transport, self.presets]
        self.scroll = scroll_wrap(body)
        self.outer.addWidget(self.scroll)
        self.start()

    def set_controls(self, enabled: bool) -> None:
        for group in self._groups:
            group.setEnabled(enabled)

    def sync(self) -> None:
        self.sources.sync()
        self.volume.sync()
        playing = self.controller.state.playing
        if self.play_btn.property("playing") != playing:
            self.play_btn.setProperty("playing", playing)
            self.play_btn.setIcon(FluentIcon.PAUSE_BOLD if playing else FluentIcon.PLAY_SOLID)
            set_accessible(self.play_btn, _("Pause") if playing else _("Play"), _("Play / Pause (Space)"))
