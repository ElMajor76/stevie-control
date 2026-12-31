"""Section Télécommande, fidèle à l'application Android."""

from __future__ import annotations

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QFont, QPainter, QPen
from PySide6.QtWidgets import QAbstractButton, QFrame, QGridLayout, QHBoxLayout, QLabel, QVBoxLayout, QWidget
from qfluentwidgets import FluentIcon, SimpleCardWidget, isDarkTheme, qconfig, themeColor

from ...i18n import _, keep_ltr
from ..widgets import AURACAST_ICON, NEXT_ICON, PREVIOUS_ICON, DiamondRing, PageBase, fg, on_accent, scroll_wrap, set_accessible

LONG_PRESS_MS = 500
POWER_LIGHT = QColor("#c8102e")
POWER_DARK = QColor("#ff6b7f")  # même rouge, éclairci pour rester lisible sur fond sombre


class DiscButton(QAbstractButton):
    """Bouton rond de la télécommande, avec appui long facultatif.

    `short_pressed` et `long_pressed` s'excluent : un appui long n'envoie jamais aussi l'appui court.
    """

    short_pressed = Signal()
    long_pressed = Signal()

    def __init__(
        self,
        name: str,
        tip: str,
        size: int,
        icon=None,
        icon_size: int = 20,
        text: str = "",
        power: bool = False,
        long_press: bool = False,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(parent)
        self.setFixedSize(size, size)
        self._icon = icon
        self._icon_size = icon_size
        self._label = text
        self._power = power
        self._long = long_press
        self._long_sent = False
        self._highlight = False
        self._key_focus = False
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        set_accessible(self, name, tip)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.setInterval(LONG_PRESS_MS)
        self._timer.timeout.connect(self._on_long)
        self.clicked.connect(self._on_clicked)
        qconfig.themeChanged.connect(self._repaint)

    def _repaint(self, *_args) -> None:
        self.update()

    def set_icon(self, icon) -> None:
        if icon is not self._icon:
            self._icon = icon
            self.update()

    def set_highlight(self, on: bool) -> None:
        if on != self._highlight:
            self._highlight = on
            self.setAccessibleDescription(_("Active") if on else "")
            self.update()

    def is_highlighted(self) -> bool:
        return self._highlight

    # -- Appui long --
    def _begin(self) -> None:
        self._long_sent = False
        if self._long:
            self._timer.start()

    def _on_long(self) -> None:
        if self.isDown() and self.isEnabled():
            self._long_sent = True
            self.long_pressed.emit()

    def _on_clicked(self) -> None:
        self._timer.stop()
        if self._long_sent:
            self._long_sent = False
            return
        self.short_pressed.emit()

    def hitButton(self, pos) -> bool:
        return self.rect().contains(pos)

    def mousePressEvent(self, event) -> None:
        super().mousePressEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self._begin()

    def mouseMoveEvent(self, event) -> None:
        super().mouseMoveEvent(event)
        if not self.isDown():
            self._timer.stop()

    def mouseReleaseEvent(self, event) -> None:
        super().mouseReleaseEvent(event)
        if event.button() == Qt.MouseButton.LeftButton:
            self._timer.stop()

    def keyPressEvent(self, event) -> None:
        super().keyPressEvent(event)
        if event.key() == Qt.Key.Key_Space and not event.isAutoRepeat() and self.isDown():
            self._begin()

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled():
            self._timer.stop()
        super().changeEvent(event)

    def hideEvent(self, event) -> None:
        self._timer.stop()
        super().hideEvent(event)

    def focusInEvent(self, event) -> None:
        self._key_focus = event.reason() in (Qt.FocusReason.TabFocusReason, Qt.FocusReason.BacktabFocusReason)
        super().focusInEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
        enabled = self.isEnabled()
        lit = self._highlight and enabled
        if lit:
            back = QColor(themeColor())
            if self.isDown():
                back.setAlphaF(0.75)
            elif self.underMouse():
                back.setAlphaF(0.88)
        elif not enabled:
            back = fg(0.05)
        else:
            back = fg(0.24 if self.isDown() else 0.16 if self.underMouse() else 0.09)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(back)
        painter.drawEllipse(QRectF(self.rect()))
        if not enabled:
            color = fg(0.36)
        elif self._power:
            color = POWER_DARK if isDarkTheme() else POWER_LIGHT
        else:
            color = on_accent() if lit else fg(0.92)
        if self._icon is not None:
            side = self._icon_size
            rect = QRectF((self.width() - side) / 2, (self.height() - side) / 2, side, side)
            painter.setOpacity(color.alphaF())
            self._icon.render(painter, rect, fill=color.name())
            painter.setOpacity(1.0)
        else:
            font = QFont(self.font())
            font.setPixelSize(11)
            font.setWeight(QFont.Weight.DemiBold)
            painter.setFont(font)
            painter.setLayoutDirection(Qt.LayoutDirection.LeftToRight)  # « VOL+ », jamais « +VOL »
            painter.setPen(color)
            painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self._label)
        if self.hasFocus() and self._key_focus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(fg(0.9), 2))
            painter.drawEllipse(QRectF(self.rect()).adjusted(1, 1, -1, -1))


class SourceBox(QFrame):
    """Cadre discret autour des quatre sources."""

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.setPen(QPen(fg(0.16), 1))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawRoundedRect(QRectF(self.rect()).adjusted(0.5, 0.5, -0.5, -0.5), 8, 8)


class PairingLabel(QLabel):
    """Légende « PAIRING » sous le bouton Bluetooth."""

    def __init__(self) -> None:
        super().__init__()
        self.setFixedSize(60, 13)
        self.setAccessibleName(_("PAIRING: long press on Bluetooth"))

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        font = QFont(self.font())
        font.setPixelSize(10)
        font.setWeight(QFont.Weight.Bold)
        font.setLetterSpacing(QFont.SpacingType.AbsoluteSpacing, 0.5)
        painter.setFont(font)
        painter.setPen(fg(0.8 if self.isEnabled() else 0.36))
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "PAIRING")


class RemotePage(PageBase):
    """Télécommande : 13 touches, source active et sourdine surlignées."""

    SOURCE_KEYS = {"PHONO": "PHONO", "BT": "BLUETOOTH", "AUDIO_IN": "AUDIO_IN", "AURACAST": "AURA"}
    PAD_W, PAD_H = 268, 190

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(controller, parent)
        self.keys: dict[str, DiscButton] = {}
        wrapper = QWidget()
        wrap = QVBoxLayout(wrapper)
        wrap.setContentsMargins(12, 6, 12, 6)
        self.card = SimpleCardWidget()
        self.card.setLayoutDirection(Qt.LayoutDirection.LeftToRight)  # disposition de la vraie télécommande
        self.card.setBorderRadius(18)
        self.card.setFixedWidth(320)
        wrap.addWidget(self.card, 0, Qt.AlignmentFlag.AlignCenter)
        box = QVBoxLayout(self.card)
        box.setContentsMargins(18, 10, 18, 10)
        box.setSpacing(6)

        top = QHBoxLayout()
        top.addWidget(self._key("POWER", _("Power / Standby"), 46, icon=FluentIcon.POWER_BUTTON, icon_size=21, power=True))
        top.addStretch(1)
        top.addWidget(self._key("MUTE", _("Mute"), 46, icon=FluentIcon.MUTE))
        box.addLayout(top)

        source_box = SourceBox()
        grid = QGridLayout(source_box)
        grid.setContentsMargins(24, 7, 24, 7)
        grid.setHorizontalSpacing(72)
        grid.setVerticalSpacing(2)
        center = Qt.AlignmentFlag.AlignCenter
        grid.addWidget(self._key("PHONO", _("Phono (Vinyl)"), 48, text="PHONO"), 0, 0, center)
        grid.addWidget(
            self._key("BT", _("Bluetooth (long press: pairing mode)"), 48, icon=FluentIcon.BLUETOOTH, icon_size=21, long_press=True),
            0, 1, center,
        )
        grid.addWidget(PairingLabel(), 1, 1, center)
        grid.addWidget(self._key("AUDIO_IN", _("Audio In (3.5 mm)"), 48, text="AUDIO\nIN"), 2, 0, center)
        grid.addWidget(self._key("AURACAST", keep_ltr("Auracast™"), 48, icon=AURACAST_ICON, icon_size=25), 2, 1, center)
        box.addWidget(source_box, 0, Qt.AlignmentFlag.AlignHCenter)

        self.pad = QWidget()
        self.pad.setFixedSize(self.PAD_W, self.PAD_H)
        self.ring = DiamondRing(146, self.pad)
        self.ring.setGeometry(0, 0, self.PAD_W, self.PAD_H)
        cx, cy = self.PAD_W // 2, self.PAD_H // 2
        self._place(self._key("VOL_UP", _("Volume +"), 46, text="VOL+"), cx, cy - 61)
        self._place(self._key("PREV", _("Previous"), 46, icon=PREVIOUS_ICON), cx - 62, cy)
        self._place(self._key("PLAY_PAUSE", _("Play / Pause"), 60, icon=FluentIcon.PLAY_SOLID, icon_size=24), cx, cy)
        self._place(self._key("NEXT", _("Next"), 46, icon=NEXT_ICON), cx + 62, cy)
        self._place(self._key("VOL_DOWN", _("Volume −"), 46, text="VOL−"), cx, cy + 61)
        self._place(self._key("EQ", _("Sound style (EQ)"), 50, text="SOUND"), 26, self.PAD_H - 26)
        self._place(self._key("BT_OUT", _("Bluetooth output (BT Out)"), 50, text="BT OUT"), self.PAD_W - 26, self.PAD_H - 26)
        box.addWidget(self.pad, 0, Qt.AlignmentFlag.AlignHCenter)

        self.keys["BT"].long_pressed.connect(self._on_pairing)
        self.scroll = scroll_wrap(wrapper, center=True)
        self.outer.addWidget(self.scroll)
        self.start()

    def _key(self, key: str, name: str, size: int, **options) -> DiscButton:
        btn = DiscButton(name, name, size, **options)
        btn.short_pressed.connect(lambda: self.controller.remote_key(key))
        self.keys[key] = btn
        return btn

    def _place(self, btn: DiscButton, cx: int, cy: int) -> None:
        btn.setParent(self.pad)
        btn.move(cx - btn.width() // 2, cy - btn.height() // 2)

    def _on_pairing(self) -> None:
        self.controller.remote_key("BT", long_press=True)
        self.controller.toast.emit(_("Bluetooth pairing command sent"), "info")

    def set_controls(self, enabled: bool) -> None:
        self.card.setEnabled(enabled)

    def sync(self) -> None:
        st = self.controller.state
        allow_src = self.controller.controls_allowed and not self.controller.source_switching
        for key, source in self.SOURCE_KEYS.items():
            self.keys[key].set_highlight(not st.standby and st.source == source)
            self.keys[key].setEnabled(allow_src)
        self.keys["MUTE"].set_highlight(st.muted)
        self.keys["PLAY_PAUSE"].set_icon(FluentIcon.PAUSE_BOLD if st.playing else FluentIcon.PLAY_SOLID)
