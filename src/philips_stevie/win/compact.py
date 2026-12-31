"""Mode Mini : connexion, source, volume et profil EQ dans une petite fenêtre."""

from __future__ import annotations

from PySide6.QtCore import Signal
from PySide6.QtWidgets import QHBoxLayout, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon, StrongBodyLabel, ToolButton, TransparentToolButton

from ..i18n import _
from .pages.remote import POWER_DARK, POWER_LIGHT
from .widgets import (
    Card,
    PageBase,
    PlainLabel,
    PresetBar,
    SourcePills,
    VolumeBar,
    icon_button,
    scroll_wrap,
    set_accessible,
    source_label,
)


class CompactView(PageBase):
    """Vue réduite (environ 380×260)."""

    exit_requested = Signal()

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(controller, parent)
        body = QWidget()
        box = QVBoxLayout(body)
        box.setContentsMargins(10, 4, 10, 8)
        box.setSpacing(7)

        header = QHBoxLayout()
        header.setSpacing(6)
        self.exit_btn = icon_button(FluentIcon.FULL_SCREEN, _("Full view"), _("Full view (Ctrl+M)"), TransparentToolButton)
        self.exit_btn.clicked.connect(self.exit_requested)
        header.addWidget(self.exit_btn)
        titles = QVBoxLayout()
        titles.setSpacing(0)
        titles.addWidget(StrongBodyLabel("The Stevie"))
        self.subtitle = PlainLabel(_("Not connected"), muted=True)
        titles.addWidget(self.subtitle)
        header.addLayout(titles, 1)
        self.connect_btn = icon_button(FluentIcon.BLUETOOTH, _("Connect"), cls=ToolButton)
        self.connect_btn.clicked.connect(self._on_connect)
        header.addWidget(self.connect_btn)
        self.power_btn = icon_button(
            FluentIcon.POWER_BUTTON.colored(POWER_LIGHT, POWER_DARK), _("Standby / Power"), cls=ToolButton
        )
        self.power_btn.clicked.connect(lambda: controller.remote_key("POWER"))
        header.addWidget(self.power_btn)
        box.addLayout(header)

        self.sources = SourcePills(controller, height=30)
        box.addWidget(self.sources)

        self.volume = VolumeBar(controller)
        volume_card = Card((8, 4, 10, 4))
        volume_card.add(self.volume)
        box.addWidget(volume_card)

        self.presets = PresetBar(controller, _("EQ preset"))
        preset_card = Card((10, 4, 6, 4))
        preset_card.add(self.presets)
        box.addWidget(preset_card)

        self.scroll = scroll_wrap(body)
        self.outer.addWidget(self.scroll)
        controller.connection_changed.connect(self._on_connection)
        self.start()

    def _on_connection(self, _value: str) -> None:
        self.sync()

    def _on_connect(self) -> None:
        if self.controller.connection == "disconnected":
            self.controller.start_connection()
        else:
            self.controller.disconnect_device()

    def set_controls(self, enabled: bool) -> None:
        for widget in (self.sources, self.volume, self.presets, self.power_btn):
            widget.setEnabled(enabled)

    def sync(self) -> None:
        ctl = self.controller
        source = _("Standby") if ctl.state.standby else source_label(ctl.state.source)
        subtitle, action = {
            "connected": (source, _("Disconnect")),
            "connecting": (_("Connecting…"), _("Cancel connection")),
            "disconnecting": (_("Disconnecting…"), _("Disconnecting")),
        }.get(ctl.connection, (_("Not connected"), _("Connect")))
        self.subtitle.setText(subtitle)
        set_accessible(self.connect_btn, action, action)
        self.connect_btn.setEnabled(ctl.connection != "disconnecting" and not ctl.ota.is_active)
        self.sources.sync()
        self.volume.sync()
