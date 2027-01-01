"""Widgets partagés de l'interface Windows : dessins QPainter, curseurs, listes et écoute A/B."""

from __future__ import annotations

import logging
import sys
import time
import unicodedata
from math import ceil
from pathlib import Path

from PySide6.QtCore import QEvent, QObject, QPointF, QRectF, QSize, Qt, QTimer, Signal
from PySide6.QtGui import (
    QColor,
    QFont,
    QFontInfo,
    QFontMetricsF,
    QIcon,
    QPainter,
    QPainterPath,
    QPalette,
    QPen,
    QPixmap,
)
from PySide6.QtWidgets import (
    QApplication,
    QFrame,
    QGridLayout,
    QHBoxLayout,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QVBoxLayout,
    QWidget,
)
from qfluentwidgets import (
    BodyLabel,
    CaptionLabel,
    CheckBox,
    ComboBox,
    FluentIcon,
    FluentIconBase,
    InfoBar,
    InfoBarIcon,
    InfoBarPosition,
    MessageBoxBase,
    PrimaryPushButton,
    PushButton,
    ScrollArea,
    SimpleCardWidget,
    SwitchButton,
    Theme,
    ToggleToolButton,
    TogglePushButton,
    ToolTipFilter,
    TransparentToolButton,
    getFont,
    isDarkTheme,
    qconfig,
    setCustomStyleSheet,
    themeColor,
)

from ..i18n import _, is_rtl, keep_ltr
from ..protocol import EQ_7BAND_LABELS, SOURCE_IDS, SOURCE_LABELS, decode_system_state, wire_to_db
from .language import ltr

log = logging.getLogger("philips_stevie")

EQ_CUSTOM_BIT = 0x80
EQ_FLAT = [6] * 7
EQ_BACKUP_KEY = "eq_ab_backup"
NAME_MAX = 60
CONTENT_MAX_WIDTH = 640


# ---------------- Utilitaires ----------------


def asset_path(name: str) -> Path:
    """Chemin d'un fichier d'assets, aussi valable dans l'exécutable PyInstaller."""
    bundle = getattr(sys, "_MEIPASS", None)
    if bundle:
        return Path(bundle) / "assets" / name
    folder = Path(__file__).resolve().parents[3] / "assets"
    if not folder.is_dir():
        folder = Path(sys.prefix) / "share" / "philips-stevie" / "assets"
    return folder / name


def plain_name(text: str, limit: int = NAME_MAX) -> str:
    """Nom reçu par radio : une seule ligne, sans caractère de contrôle, longueur bornée."""
    # Cc/Cf couvrent aussi les marques de direction, qui pourraient déguiser un nom.
    clean = "".join(" " if unicodedata.category(c) in ("Cc", "Zl", "Zp") else c for c in text)
    clean = "".join(c for c in clean if unicodedata.category(c) not in ("Cf", "Cs", "Co", "Cn"))
    clean = " ".join(clean.split())
    return clean if len(clean) <= limit else clean[: limit - 1].rstrip() + "…"


def format_db(db: int) -> str:
    return _("{value} dB").format(value=ltr(f"+{db}" if db > 0 else db))


def format_percent(value: int) -> str:
    return _("{value}%").format(value=ltr(value))


def source_label(name: str) -> str:
    return keep_ltr(_(SOURCE_LABELS.get(name, name)))


def fg(alpha: float) -> QColor:
    """Couleur du texte du thème courant, avec transparence."""
    color = QColor(255, 255, 255) if isDarkTheme() else QColor(0, 0, 0)
    color.setAlphaF(alpha)
    return color


ACCENT_FALLBACK = "#0b5ed7"


def system_accent(fallback: str = ACCENT_FALLBACK) -> QColor:
    """Couleur d'accentuation du système Windows ; repli bleu si indisponible ou invalide.

    Essaie dans l'ordre : l'aide de qframelesswindow, le registre DWM (0xAABBGGRR), puis le rôle
    Accent de la palette Qt. Toute valeur invalide est ignorée au profit du repli.
    """
    try:
        from qframelesswindow.utils import getSystemAccentColor

        color = QColor(getSystemAccentColor())
        if color.isValid():
            return color
    except Exception as exc:  # l'aide manque ou échoue : on passe aux replis
        log.debug("Accent système (qframelesswindow) indisponible : %s", exc)
    if sys.platform == "win32":
        try:
            import winreg

            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Microsoft\Windows\DWM") as key:
                value = int(winreg.QueryValueEx(key, "AccentColor")[0])  # 0xAABBGGRR
            color = QColor(value & 0xFF, (value >> 8) & 0xFF, (value >> 16) & 0xFF)
            if color.isValid():
                return color
        except (OSError, ValueError, ImportError) as exc:
            log.debug("Accent système (registre DWM) indisponible : %s", exc)
    app = QApplication.instance()
    if app is not None:
        color = app.palette().color(QPalette.ColorGroup.Active, QPalette.ColorRole.Accent)
        if color.isValid():
            return color
    return QColor(fallback)


def on_accent() -> QColor:
    """Noir ou blanc selon la luminance réelle de la couleur d'accentuation, pour rester lisible."""
    accent = themeColor()
    luminance = 0.299 * accent.redF() + 0.587 * accent.greenF() + 0.114 * accent.blueF()
    return QColor(0, 0, 0) if luminance > 0.6 else QColor(255, 255, 255)


class AuracastIcon(FluentIconBase):
    """Icône Auracast™ du projet, recolorée selon le thème."""

    def path(self, theme: Theme = Theme.AUTO) -> str:
        return str(asset_path("auracast-symbolic.svg"))

    def render(self, painter, rect, theme=Theme.AUTO, indexes=None, **attributes) -> None:
        if "fill" not in attributes:
            dark = isDarkTheme() if theme == Theme.AUTO else theme == Theme.DARK
            attributes["fill"] = "#ffffff" if dark else "#000000"
        super().render(painter, rect, theme, indexes, **attributes)


AURACAST_ICON = AuracastIcon()


class DrawnIcon(FluentIconBase):
    """Icône dessinée sur une grille de 16×16 centrée en (0, 0)."""

    def path(self, theme: Theme = Theme.AUTO) -> str:
        return ""

    def icon(self, theme: Theme = Theme.AUTO, color: QColor | None = None) -> QIcon:
        pixmap = QPixmap(96, 96)
        pixmap.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pixmap)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        extra = {} if color is None else {"fill": QColor(color).name()}
        self.render(painter, QRectF(0, 0, 96, 96), theme, **extra)
        painter.end()
        return QIcon(pixmap)

    def render(self, painter, rect, theme=Theme.AUTO, indexes=None, **attributes) -> None:
        dark = isDarkTheme() if theme == Theme.AUTO else theme == Theme.DARK
        color = QColor(attributes.get("fill", "#ffffff" if dark else "#000000"))
        rect = QRectF(rect)
        painter.save()
        painter.translate(rect.center())
        scale = rect.width() / 16.0
        painter.scale(scale, scale)
        painter.setPen(QPen(color, 1.6, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap, Qt.PenJoinStyle.RoundJoin))
        self.draw(painter, color)
        painter.restore()

    def draw(self, painter: QPainter, color: QColor) -> None:
        raise NotImplementedError


class TrackIcon(DrawnIcon):
    """Piste précédente ou suivante (les icônes de la bibliothèque affichent « 10 » et « 30 » s)."""

    def __init__(self, forward: bool) -> None:
        self._side = 1 if forward else -1

    def draw(self, painter: QPainter, color: QColor) -> None:
        painter.scale(self._side, 1)
        painter.setBrush(color)
        painter.drawPolygon([QPointF(-5.2, -5.2), QPointF(3.0, 0), QPointF(-5.2, 5.2)])
        painter.drawLine(QPointF(5.4, -5.2), QPointF(5.4, 5.2))


class LockIcon(DrawnIcon):
    """Cadenas des flux protégés."""

    def draw(self, painter: QPainter, color: QColor) -> None:
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.drawArc(QRectF(-3.2, -6.6, 6.4, 7.6), 0, 180 * 16)
        painter.setBrush(color)
        painter.drawRoundedRect(QRectF(-4.8, -1.2, 9.6, 7.4), 1, 1)


PREVIOUS_ICON = TrackIcon(False)
NEXT_ICON = TrackIcon(True)
LOCK_ICON = LockIcon()


def set_accessible(widget: QWidget, name: str, tip: str | None = None) -> None:
    """Nom lu par les lecteurs d'écran, et infobulle au style Fluent."""
    widget.setAccessibleName(name)
    if tip is None:
        return
    set_tip(widget, tip)


class PlainToolTipFilter(ToolTipFilter):
    """Infobulle en texte brut (un nom reçu par radio peut y figurer), sur plusieurs lignes si besoin."""

    MAX_WIDTH = 360

    def _createToolTip(self):
        tip = super()._createToolTip()
        tip.label.setTextFormat(Qt.TextFormat.PlainText)
        tip.label.setWordWrap(True)
        return tip

    def showToolTip(self) -> None:
        if self._tooltip is None:
            return
        if self.isEnter:
            label = self._tooltip.label
            label.ensurePolished()
            lines = self.parent().toolTip().split("\n")
            width = max(label.fontMetrics().horizontalAdvance(line) for line in lines) + 4
            label.setFixedWidth(min(self.MAX_WIDTH, width))
        super().showToolTip()


def set_tip(widget: QWidget, tip: str) -> None:
    widget.setToolTip(tip)
    if tip and not widget.property("tipFilter"):
        widget.setProperty("tipFilter", True)
        widget.installEventFilter(PlainToolTipFilter(widget, 500))


def icon_button(icon, name: str, tip: str | None = None, cls=TransparentToolButton, size: int = 32):
    btn = cls(icon)
    btn.setFixedSize(size, size)
    set_accessible(btn, name, tip or name)
    return btn


# ---------------- Textes ----------------


MUTED_COLORS = QColor(0, 0, 0, 155), QColor(255, 255, 255, 200)


class PlainLabel(BodyLabel):
    """Texte brut (jamais de HTML), raccourci par « … » et complété d'une infobulle s'il manque de place."""

    _full = ""

    def __init__(self, text: str = "", parent: QWidget | None = None, muted: bool = False, strong: bool = False) -> None:
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        if muted:
            self.setFont(getFont(12))
            self.setTextColor(*MUTED_COLORS)
        elif strong:
            self.setFont(getFont(14, QFont.Weight.DemiBold))
        self.setText(text)

    def setText(self, text: str) -> None:
        self._full = text
        self.setAccessibleName(text)
        self._elide()
        self.updateGeometry()

    def full_text(self) -> str:
        return self._full

    def is_cut(self) -> bool:
        return super().text() != self._full

    def _elide(self) -> None:
        width = max(0, self.contentsRect().width())
        shown = self.fontMetrics().elidedText(self._full, Qt.TextElideMode.ElideRight, width)
        super().setText(shown)
        set_tip(self, self._full if shown != self._full else "")

    def sizeHint(self) -> QSize:
        fm = self.fontMetrics()
        return QSize(fm.horizontalAdvance(self._full) + 4, fm.height() + 1)

    def minimumSizeHint(self) -> QSize:
        return QSize(min(24, self.sizeHint().width()), self.sizeHint().height())

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()


class WrapLabel(BodyLabel):
    """Texte brut qui passe à la ligne, et laisse sa place aux commandes voisines."""

    def __init__(self, text: str = "", parent: QWidget | None = None, size: int = 14, strong: bool = False) -> None:
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(True)
        if size != 14 or strong:
            self.setFont(getFont(size, QFont.Weight.DemiBold if strong else QFont.Weight.Normal))
        self.setText(text)

    def setText(self, text: str) -> None:
        super().setText(text)
        self.setAccessibleName(text)

    def full_text(self) -> str:
        return self.text()

    def sizeHint(self) -> QSize:
        width = min(140, self.fontMetrics().horizontalAdvance(self.text()) + 4)
        width = max(width, self.minimumSizeHint().width())
        return QSize(width, self.heightForWidth(width))


class MutedLabel(CaptionLabel):
    """Texte secondaire, sur plusieurs lignes si besoin."""

    def __init__(self, text: str = "", parent: QWidget | None = None, wrap: bool = False) -> None:
        super().__init__(parent)
        self.setTextFormat(Qt.TextFormat.PlainText)
        self.setWordWrap(wrap)
        self.setText(text)
        self.setTextColor(*MUTED_COLORS)


# ---------------- Boutons à texte ----------------


class FitText:
    """Bouton dont le texte rétrécit un peu si la place manque, puis finit par « … » avec une infobulle.

    Les textes traduits sont parfois bien plus longs que l'original. `text()` renvoie toujours le texte entier.
    """

    SHRINK = 2  # pixels
    _full = ""
    _tip = ""
    _size = 14
    _cut = False

    def setText(self, text: str) -> None:
        if not self.accessibleName() or self.accessibleName() == self._full:
            self.setAccessibleName(text)
        self._full = text
        self._fit()
        self.updateGeometry()

    def text(self) -> str:
        return self._full

    def is_cut(self) -> bool:
        return self._cut

    def setFont(self, font: QFont) -> None:
        size = font.pixelSize()  # -1 si la police est donnée en points
        self._size = size if size > 0 else QFontInfo(font).pixelSize()
        super().setFont(font)
        self._fit()

    def setToolTip(self, tip: str) -> None:
        self._tip = tip
        super().setToolTip(f"{self._full}\n{tip}".strip() if self._cut else tip)

    def _padding(self) -> int:
        return 52 if self.property("hasIcon") else 28  # marges de la feuille de style, bordure et icône

    def _metrics(self, size: int) -> QFontMetricsF:
        font = QFont(self.font())
        font.setPixelSize(size)
        # Largeurs exactes : arrondies, elles coupent le texte quand Windows agrandit l'affichage.
        return QFontMetricsF(font, self)

    def text_width(self, shrink: int = 0) -> int:
        """Largeur demandée par le texte entier, marges comprises."""
        return ceil(self._metrics(self._size - shrink).horizontalAdvance(self._full)) + self._padding()

    def _fit(self) -> None:
        room = max(0, self.width() - self._padding())
        for size in range(self._size, self._size - self.SHRINK - 1, -1):
            metrics = self._metrics(size)
            if metrics.horizontalAdvance(self._full) <= room:
                shown = self._full
                break
        else:
            shown = metrics.elidedText(self._full, Qt.TextElideMode.ElideRight, room)
        self._cut = shown != self._full
        if self.font().pixelSize() != size:
            font = QFont(self.font())
            font.setPixelSize(size)
            super().setFont(font)
        self._show_text(shown)
        if self._cut:
            set_tip(self, self._tip)
        elif self.toolTip() != self._tip:
            super().setToolTip(self._tip)

    def _show_text(self, text: str) -> None:
        super().setText(text.replace("&", "&&"))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._fit()

    def sizeHint(self) -> QSize:
        return QSize(self.text_width(), super().sizeHint().height())

    def minimumSizeHint(self) -> QSize:
        hint = super().minimumSizeHint()
        # Avec une icône, la bibliothèque se sert de cette taille pour la placer à côté du texte.
        return hint if self.property("hasIcon") else QSize(min(48, self.text_width()), hint.height())


class TextButton(FitText, PushButton):
    """Bouton ordinaire."""


class MainButton(FitText, PrimaryPushButton):
    """Bouton de l'action principale."""


class ToggleTextButton(FitText, TogglePushButton):
    """Bouton à deux états."""


# ---------------- Curseur ----------------


class FluentSlider(QSlider):
    """Curseur au style Fluent qui distingue l'utilisateur de la platine.

    `user_changed` n'est émis que par une action de l'utilisateur. `sync()` applique une valeur
    venue de la platine : elle est ignorée pendant un geste, puis `sync_needed` demande à la page
    de réappliquer l'état une fois le geste terminé.
    """

    user_changed = Signal(int)
    sync_needed = Signal()

    HANDLE = 20.0
    preferred_width = 0  # largeur souhaitée, 0 : celle de Qt

    def __init__(
        self,
        orientation: Qt.Orientation,
        low: int,
        high: int,
        name: str,
        origin: int | None = None,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(orientation, parent)
        # La valeur haute reste à droite en arabe et en hébreu, y compris pour les flèches du clavier.
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self._origin = low if origin is None else origin
        self._syncing = False
        self._grab = 0.0
        self._hover = False
        self._key_focus = False
        self.setRange(low, high)
        self.setSingleStep(1)
        self.setPageStep(max(1, (high - low) // 8))
        self.setValue(self._origin)
        self.setAccessibleName(name)
        # Pas de réglage par la molette sans clic préalable : elle sert à faire défiler la page.
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        if orientation == Qt.Orientation.Horizontal:
            self.setMinimumSize(48, 24)
        else:
            self.setMinimumSize(24, 60)
        self._settle = QTimer(self)
        self._settle.setSingleShot(True)
        self._settle.setInterval(400)
        self._settle.timeout.connect(self.sync_needed)
        self.valueChanged.connect(self._on_value_changed)
        self.sliderReleased.connect(self._settle.start)
        qconfig.themeChanged.connect(self._repaint)
        qconfig.themeColorChanged.connect(self._repaint)

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(self.preferred_width or hint.width(), hint.height())

    def _repaint(self, *_args) -> None:
        self.update()

    def is_held(self) -> bool:
        return self.isSliderDown() or self._settle.isActive()

    def release_hold(self) -> None:
        """Le curseur va représenter autre chose : ne plus attendre la fin du geste."""
        self._cancel_gesture()
        self._settle.stop()

    def sync(self, value: int, maximum: int | None = None) -> bool:
        """Applique la valeur de la platine ; False si l'utilisateur tient le curseur."""
        if self.is_held():
            return False
        self._syncing = True
        try:
            if maximum is not None and maximum != self.maximum():
                self.setMaximum(maximum)
            self.setValue(value)
        finally:
            self._syncing = False
        return True

    def _on_value_changed(self, value: int) -> None:
        self.update()
        if not self._syncing:
            self._settle.start()
            self.user_changed.emit(value)

    # Géométrie : la valeur haute est à droite ou en haut.
    def _center(self) -> float:
        span = max(1, self.maximum() - self.minimum())
        ratio = (self.value() - self.minimum()) / span
        return self._pos_for(ratio)

    def _pos_for(self, ratio: float) -> float:
        half = self.HANDLE / 2 + 1
        if self.orientation() == Qt.Orientation.Horizontal:
            return half + ratio * (self.width() - 2 * half)
        return self.height() - half - ratio * (self.height() - 2 * half)

    def _axis(self, event) -> float:
        pos = event.position()
        return pos.x() if self.orientation() == Qt.Orientation.Horizontal else pos.y()

    def _value_at(self, pos: float) -> int:
        start, end = self._pos_for(0.0), self._pos_for(1.0)
        ratio = (pos - start) / ((end - start) or 1.0)
        value = self.minimum() + max(0.0, min(1.0, ratio)) * (self.maximum() - self.minimum())
        return int(round(value))

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()
            return
        event.accept()
        pos = self._axis(event)
        offset = pos - self._center()
        on_handle = abs(offset) <= self.HANDLE / 2
        self._grab = offset if on_handle else 0.0
        self.setSliderDown(True)
        if not on_handle:
            self.setValue(self._value_at(pos))
        self.update()

    def mouseMoveEvent(self, event) -> None:
        if self.isSliderDown():
            self.setValue(self._value_at(self._axis(event) - self._grab))
            event.accept()

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.isSliderDown():
            self.setSliderDown(False)
            self.update()
            event.accept()

    def wheelEvent(self, event) -> None:
        if self.hasFocus():
            super().wheelEvent(event)
        else:
            event.ignore()

    def changeEvent(self, event) -> None:
        if event.type() == QEvent.Type.EnabledChange and not self.isEnabled():
            self._cancel_gesture()
        super().changeEvent(event)

    def hideEvent(self, event) -> None:
        self._cancel_gesture()
        super().hideEvent(event)

    def _cancel_gesture(self) -> None:
        if self.isSliderDown():
            self.setSliderDown(False)

    def focusInEvent(self, event) -> None:
        self._key_focus = event.reason() in (
            Qt.FocusReason.TabFocusReason,
            Qt.FocusReason.BacktabFocusReason,
        )
        super().focusInEvent(event)

    def enterEvent(self, event) -> None:
        self._hover = True
        self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self._hover = False
        self.update()
        super().leaveEvent(event)

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        horizontal = self.orientation() == Qt.Orientation.Horizontal
        enabled = self.isEnabled()
        accent = themeColor() if enabled else fg(0.30)
        span = max(1, self.maximum() - self.minimum())
        origin = self._pos_for((self._origin - self.minimum()) / span)
        first, last = sorted((self._pos_for(0.0), self._pos_for(1.0)))
        center = self._center()
        mid = (self.height() if horizontal else self.width()) / 2.0

        def bar(a: float, b: float) -> QRectF:
            a, b = min(a, b), max(a, b)
            return QRectF(a, mid - 2, b - a, 4) if horizontal else QRectF(mid - 2, a, 4, b - a)

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fg(0.42 if enabled else 0.16))
        painter.drawRoundedRect(bar(first, last), 2, 2)
        painter.setBrush(accent)
        painter.drawRoundedRect(bar(origin, center), 2, 2)
        if self._origin != self.minimum():  # repère 0 dB
            painter.setBrush(fg(0.55 if enabled else 0.2))
            for side in (-9, 6):
                rect = QRectF(origin - 0.75, mid + side, 1.5, 3) if horizontal else QRectF(mid + side, origin - 0.75, 3, 1.5)
                painter.drawRect(rect)

        point = QPointF(center, mid) if horizontal else QPointF(mid, center)
        painter.setPen(QPen(fg(0.16 if not isDarkTheme() else 0.10), 1))
        painter.setBrush(QColor(69, 69, 69) if isDarkTheme() else QColor(255, 255, 255))
        painter.drawEllipse(point, self.HANDLE / 2 - 0.5, self.HANDLE / 2 - 0.5)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(accent)
        radius = 4.5 if self.isSliderDown() else (6.5 if self._hover and enabled else 5.5)
        painter.drawEllipse(point, radius, radius)
        if self.hasFocus() and self._key_focus:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(fg(0.9), 1.6))
            painter.drawRoundedRect(QRectF(self.rect()).adjusted(1, 1, -1, -1), 5, 5)


# ---------------- Boutons ----------------


class WrapGrid(QWidget):
    """Grille de boutons de même largeur, sur moins de colonnes si la place manque."""

    def __init__(self, columns: tuple[int, ...], min_cell: int, spacing: int = 6, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._choices = columns  # de la plus large à la plus étroite
        self._min_cell = min_cell
        self._cells: list[QWidget] = []
        self._columns = 0
        self._preferred = 0
        self._grid = QGridLayout(self)
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._grid.setSpacing(spacing)

    def set_cells(self, cells: list[QWidget]) -> None:
        for old in self._cells:
            self._grid.removeWidget(old)
            if old not in cells:
                old.hide()
                old.deleteLater()
        self._cells = cells
        self._columns = 0
        self._place()

    def text_width(self, shrink: int = 0) -> int:
        """Largeur demandée par le plus long des textes."""
        return max((c.text_width(shrink) for c in self._cells if isinstance(c, FitText)), default=0)

    def prefer_width(self, low: int, high: int) -> None:
        """Largeur souhaitée, agrandie dans cette limite pour les textes longs ; réductible si la page est étroite."""
        gap = self._grid.spacing()
        columns = min(self._choices[0], len(self._cells) or 1)
        self._preferred = max(low, min(high, columns * (self.text_width() + gap) - gap))
        self.setMaximumWidth(self._preferred)
        self.updateGeometry()

    def sizeHint(self) -> QSize:
        hint = super().sizeHint()
        return QSize(self._preferred or hint.width(), hint.height())

    def _place(self) -> None:
        gap = self._grid.spacing()
        need = max(self._min_cell, self.text_width(FitText.SHRINK))
        fitting = [c for c in self._choices if (self.width() + gap) / c - gap >= need]
        columns = max(1, min(fitting[0] if fitting else self._choices[-1], len(self._cells) or 1))
        if columns == self._columns:
            return
        for i in range(self._grid.columnCount()):
            self._grid.setColumnStretch(i, 0)
        for i, cell in enumerate(self._cells):
            self._grid.addWidget(cell, i // columns, i % columns)
        for i in range(columns):
            self._grid.setColumnStretch(i, 1)
        self._columns = columns

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place()


class PillButton(ToggleTextButton):
    """Un des choix de `ChoicePills`."""

    def _padding(self) -> int:
        return 10


class ChoicePills(WrapGrid):
    """Choix exclusif. `picked` n'est émis que si l'utilisateur change de choix."""

    picked = Signal(object)

    def __init__(
        self,
        options: list[tuple[object, str]] = (),
        columns: tuple[int, ...] = (4, 2),
        min_cell: int = 90,
        height: int = 32,
        font_size: int = 13,
        parent: QWidget | None = None,
    ) -> None:
        super().__init__(columns, min_cell, parent=parent)
        self._height = height
        self._font_size = font_size
        self.buttons: dict[object, PillButton] = {}
        self._options: list[tuple[object, str]] = []
        self.current: object = None
        self.set_options(list(options))

    def set_options(self, options: list[tuple[object, str]]) -> None:
        if options == self._options:
            return
        self._options = options
        self.buttons = {}
        for key, label in options:
            btn = PillButton(self)
            btn.setText(label)
            btn.setFixedHeight(self._height)
            btn.setMinimumWidth(40)
            btn.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            font = btn.font()
            font.setPixelSize(self._font_size)
            btn.setFont(font)
            qss = "ToggleButton[hasIcon=false]{padding: 4px 3px 5px 3px;}"
            # Sans cela, le choix actif ne se distingue pas des autres quand il est grisé en sombre.
            dark = "ToggleButton:checked:disabled{background-color: rgb(84,84,84); border: 1px solid rgb(100,100,100); color: rgba(255,255,255,0.7);}"
            light = "ToggleButton:checked:disabled{background-color: rgb(190,190,190); border: 1px solid rgb(180,180,180); color: rgba(0,0,0,0.6);}"
            setCustomStyleSheet(btn, qss + light, qss + dark)
            btn.clicked.connect(lambda _checked=False, k=key: self._on_clicked(k))
            self.buttons[key] = btn
        self.set_cells(list(self.buttons.values()))
        self.set_current(self.current)

    def _on_clicked(self, key: object) -> None:
        changed = key != self.current
        self.set_current(key)
        if changed:
            self.picked.emit(key)

    def set_current(self, key: object) -> None:
        self.current = key
        for k, btn in self.buttons.items():
            btn.setChecked(k == key)


class SourcePills(ChoicePills):
    """Sélecteur de source, partagé par Écoute et le mode Mini."""

    def __init__(self, controller, height: int = 32, parent: QWidget | None = None) -> None:
        super().__init__(columns=(4, 2), min_cell=112, height=height, parent=parent)
        self.setAccessibleName(_("Audio source"))
        self._controller = controller
        self.picked.connect(self._on_picked)

    def sync(self) -> None:
        state = self._controller.state
        self.set_options([(s, source_label(s)) for s in state.sources if s in SOURCE_IDS])
        # En veille : aucune source active, on ne coche aucune pastille (les sources restent
        # cliquables et réveillent la platine sur la source choisie).
        self.set_current(None if state.standby else state.source)
        self.setEnabled(self._controller.controls_allowed and not self._controller.source_switching)

    def _on_picked(self, name: object) -> None:
        self._controller.set_source(name)
        self.sync()


class StateSwitch(SwitchButton):
    """Interrupteur : `user_toggled` n'est émis que par l'utilisateur."""

    user_toggled = Signal(bool)

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._syncing = False
        self.setOnText(_("On"))
        self.setOffText(_("Off"))
        self.setAccessibleName(name)
        self.indicator.setAccessibleName(name)
        self.checkedChanged.connect(self._on_checked)

    def sync(self, checked: bool) -> None:
        if checked == self.isChecked():
            return
        self._syncing = True
        try:
            self.setChecked(checked)
        finally:
            self._syncing = False

    def _on_checked(self, checked: bool) -> None:
        if not self._syncing:
            self.user_toggled.emit(checked)


class MuteButton(ToggleToolButton):
    """Sourdine : état et infobulle suivent la platine."""

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self.setFixedSize(34, 32)
        self.clicked.connect(self._on_clicked)
        self.sync()

    def sync(self) -> None:
        muted = self._controller.state.muted
        self.setChecked(muted)
        self.setIcon(FluentIcon.MUTE if muted else FluentIcon.VOLUME)
        set_accessible(self, _("Mute"), _("Unmute (M)") if muted else _("Mute (M)"))

    def _on_clicked(self, checked: bool) -> None:
        self._controller.set_muted(checked)
        self.sync()


class VolumeBar(QWidget):
    """Sourdine, −, curseur, + et compteur."""

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)  # « − » reste du côté bas du curseur
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(6)
        self.mute_btn = MuteButton(controller, self)
        self.minus_btn = icon_button(FluentIcon.REMOVE, _("Volume down"), _("Volume down (↓)"))
        self.slider = FluentSlider(Qt.Orientation.Horizontal, 0, 32, _("Volume"))
        self.plus_btn = icon_button(FluentIcon.ADD, _("Volume up"), _("Volume up (↑)"))
        self.value_label = BodyLabel("0 / 32", self)
        self.value_label.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self.value_label.setMinimumWidth(56)
        for w in (self.mute_btn, self.minus_btn):
            row.addWidget(w)
        row.addWidget(self.slider, 1)
        row.addWidget(self.plus_btn)
        row.addWidget(self.value_label)
        self.minus_btn.clicked.connect(lambda: controller.nudge_volume(-1))
        self.plus_btn.clicked.connect(lambda: controller.nudge_volume(+1))
        self.slider.user_changed.connect(self._on_user_changed)
        self.slider.sync_needed.connect(self.sync)
        self.sync()

    def _on_user_changed(self, value: int) -> None:
        self._controller.set_volume(value)
        self._show_value()

    def _show_value(self) -> None:
        self.value_label.setText(f"{self.slider.value()} / {self.slider.maximum()}")

    def sync(self) -> None:
        state = self._controller.state
        self.slider.sync(state.volume, state.volume_max)
        self._show_value()
        self.mute_btn.sync()


# ---------------- Écoute A/B de l'égaliseur ----------------


class EqAB(QObject):
    """Bascule entre la courbe personnelle (A) et le plat 0 dB (B).

    La courbe est copiée avant l'envoi du plat et gardée dans la configuration jusqu'à ce que la
    platine confirme l'avoir retrouvée : ni un événement tardif, ni une déconnexion, ni la fermeture
    de l'application ne peuvent la remplacer par le plat. Elle n'est jamais renvoyée d'office.
    """

    changed = Signal()

    # Pendant ce délai, un écho tardif du plat peut encore se trouver dans l'état de la platine.
    ECHO_S = 1.5

    def __init__(self, controller) -> None:
        super().__init__(controller)
        self._controller = controller
        self._stored = self._load()
        self.locked = False  # vrai pendant l'écoute à plat : bandes non modifiables
        self._returning = False
        self._device: list[int | None] = [None] * 7
        self._halves: set[int] = set()
        self._fresh = True
        self._last: tuple[dict, float] | None = None
        controller.event.connect(self._on_event)
        controller.connection_changed.connect(self._on_connection)

    @classmethod
    def of(cls, controller) -> EqAB:
        """Objet unique, partagé par toutes les pages d'un contrôleur."""
        found = controller.findChild(cls, "eqAB")
        if found is None:
            found = cls(controller)
            found.setObjectName("eqAB")
        return found

    @staticmethod
    def _valid(bands) -> list[int]:
        return [max(1, min(11, int(v))) for v in bands]

    # -- Sauvegarde --
    def _load(self) -> dict | None:
        raw = self._controller.config.data.get(EQ_BACKUP_KEY)
        try:
            bands = [int(v) for v in raw["bands"]]
            target = int(raw["target"])
        except (TypeError, KeyError, ValueError):
            return None
        if len(bands) != 7 or not all(1 <= v <= 11 for v in bands):
            return None
        return {"bands": bands, "target": target}

    def _store(self, value: dict | None) -> None:
        self._stored = value
        config = self._controller.config
        if value is None:
            if config.data.pop(EQ_BACKUP_KEY, None) is None:
                return
        else:
            config.data[EQ_BACKUP_KEY] = dict(value)
        try:
            config.save()
        except OSError as exc:
            log.warning("Courbe personnelle non enregistrée : %s", exc)

    # -- État --
    @property
    def ready(self) -> bool:
        """Vrai si la courbe de la platine a été lue depuis la connexion."""
        return None not in self._device

    @property
    def can_restore(self) -> bool:
        """Vrai si une courbe personnelle attend d'être retrouvée."""
        return self._stored is not None and not self._returning

    @property
    def personal_bands(self) -> list[int]:
        """Courbe personnelle, même pendant l'écoute à plat (valeurs brutes)."""
        if self._stored is not None and (self.locked or self._returning):
            return list(self._stored["bands"])
        return list(self._controller.state.bands)

    # -- Actions --
    def toggle(self) -> None:
        if self.can_restore:
            self.leave()
        else:
            self.enter()

    def enter(self) -> None:
        ctl = self._controller
        if not ctl.controls_allowed or not self.ready or self.can_restore:
            return
        if self._returning:
            curve = self._stored
        elif self._last and time.monotonic() - self._last[1] < self.ECHO_S:
            curve = self._last[0]
        else:
            curve = {"bands": self._valid(ctl.state.bands), "target": int(ctl.state.eq_target)}
        self._returning = False
        self.locked = True
        self._store(curve)
        ctl.set_bands(list(EQ_FLAT))
        self.changed.emit()

    def leave(self, target: int | None = None) -> None:
        """Renvoie la courbe personnelle, puis le style demandé (par défaut celui d'avant)."""
        ctl = self._controller
        if not ctl.controls_allowed or not self.can_restore:
            return
        curve = dict(self._stored)
        if target is not None:
            curve["target"] = target
            self._store(curve)
        self.locked = False
        self._returning = True
        self._halves = set()
        self._last = (curve, time.monotonic())
        ctl.set_bands(list(curve["bands"]))
        if curve["target"] != EQ_CUSTOM_BIT:
            ctl.set_eq_style(curve["target"])
        self.changed.emit()

    def set_style(self, bit: int) -> None:
        """Style choisi par l'utilisateur ; termine l'écoute à plat en rendant la courbe."""
        if self.locked:
            self.leave(target=bit)
            return
        if self._returning:
            self._store({**self._stored, "target": bit})
        self._controller.set_eq_style(bit)

    def edit_band(self, index: int, db: int) -> None:
        """Bande réglée par l'utilisateur : la courbe affichée devient la courbe personnelle."""
        ctl = self._controller
        if self.locked or not ctl.controls_allowed:
            return
        if self._last and time.monotonic() - self._last[1] < self.ECHO_S:
            ctl.state.bands = list(self._last[0]["bands"])  # un écho du plat a pu passer
        self.discard()
        ctl.set_band(index, db)

    def reset(self) -> None:
        if not self.locked and self._controller.controls_allowed:
            self.discard()
            self._controller.reset_eq()

    def apply_preset(self, name: str) -> None:
        ctl = self._controller
        if ctl.controls_allowed and name in ctl.config.get_eq_presets():
            self.discard()
            ctl.apply_preset(name)

    def discard(self) -> None:
        """L'utilisateur a choisi une autre courbe : l'ancienne n'a plus à être rendue."""
        self._last = None
        if self._stored is None:
            return
        self.locked = self._returning = False
        self._store(None)
        self.changed.emit()

    # -- Suivi de la platine --
    def _on_connection(self, _value: str) -> None:
        self._device = [None] * 7
        self._halves = set()
        self._fresh = True
        self._returning = False  # sans confirmation, la courbe reste proposée
        self._last = None
        self.changed.emit()

    def _on_event(self, ev: dict) -> None:
        kind = ev.get("type")
        was_ready = self.ready
        if kind == "sys2":
            bands = decode_system_state(ev["raw"]).get("eq_7band_nibbles")
            if not bands:
                return
            self._device = list(bands)
            self._halves = {1, 2}
        elif kind in ("eq_7band_low", "eq_7band_high", "eq_7band_ack"):
            low = kind == "eq_7band_low" or ev.get("part") == 1
            self._device[0 if low else 4 : 4 if low else 7] = ev["values"]
            self._halves.add(1 if low else 2)
        else:
            return
        if self._stored is not None and self.ready:
            same = self._valid(self._device) == self._stored["bands"]
            if self._returning:
                if same and self._halves == {1, 2}:
                    self._returning = False
                    self._store(None)
                    self.changed.emit()
            elif self._fresh:
                self.locked = not same and self._device == EQ_FLAT
                if same:
                    self._store(None)
                self.changed.emit()
        if self.ready:
            self._fresh = False
            if not was_ready:
                self.changed.emit()


# ---------------- Profils ----------------


class Combo(ComboBox):
    """Liste déroulante dont le texte est raccourci au besoin, avec la flèche à gauche en arabe et en hébreu."""

    _shown = ""

    def __init__(self, name: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setMinimumWidth(64)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setAccessibleName(name)

    def paintEvent(self, event) -> None:
        if not is_rtl():
            super().paintEvent(event)
            return
        QPushButton.paintEvent(self, event)  # Qt inverse lui-même les marges et l'alignement
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        color = {} if isDarkTheme() else {"fill": "#646464"}
        FluentIcon.ARROW_DOWN.render(painter, QRectF(12, self.height() / 2 - 5 + self.arrowAni.y, 10, 10), **color)

    def setText(self, text: str) -> None:
        self._shown = text
        self._elide()

    def _elide(self) -> None:
        text = self.fontMetrics().elidedText(self._shown, Qt.TextElideMode.ElideRight, max(20, self.width() - 46))
        super().setText(text.replace("&", "&&"))

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._elide()

    def sizeHint(self) -> QSize:
        return QSize(180, super().sizeHint().height())

    def _onItemClicked(self, index: int) -> None:
        # La bibliothèque retrouve l'élément par son texte : inconnu, elle renvoie -1.
        if index >= 0:
            super()._onItemClicked(index)


class PresetCombo(Combo):
    """Liste des profils EQ du PC ; la donnée de chaque élément est la clé du profil."""

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(_("Saved preset"), parent)
        self._controller = controller
        self._syncing = False
        controller.presets_changed.connect(self.reload)
        controller.preset_selected.connect(self._on_external_select)
        self.currentIndexChanged.connect(self._on_index_changed)
        self.reload()

    def reload(self, select: str | None = None) -> None:
        names = list(self._controller.config.get_eq_presets())
        wanted = select or self.current_name()
        self._syncing = True
        try:
            self.clear()
            for name in names:
                self.addItem(plain_name(self._controller.config.preset_label(name)), userData=name)
            if names:
                self.setCurrentIndex(names.index(wanted) if wanted in names else 0)
        finally:
            self._syncing = False

    def _names(self) -> list:
        return [self.itemData(i) for i in range(self.count())]

    def _on_index_changed(self, _idx: int) -> None:
        if self._syncing:
            return
        name = self.current_name()
        if name:
            self._controller.preset_selected.emit(name)

    def _on_external_select(self, name: str) -> None:
        names = self._names()
        if name in names and names.index(name) != self.currentIndex():
            self._syncing = True
            try:
                self.setCurrentIndex(names.index(name))
            finally:
                self._syncing = False

    def current_name(self) -> str | None:
        return self.currentData()


class PresetBar(QWidget):
    """Titre, liste des profils et bouton « Appliquer »."""

    def __init__(self, controller, title: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._controller = controller
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 0, 0, 0)
        self.row.setSpacing(8)
        self.row.addWidget(PlainLabel(title, self))
        self.combo = PresetCombo(controller, self)
        self.row.addWidget(self.combo, 1)
        self.apply_btn = MainButton(_("Apply"), self)
        self.apply_btn.clicked.connect(self._on_apply)
        self.row.addWidget(self.apply_btn)

    def _on_apply(self) -> None:
        name = self.combo.current_name()
        if name:
            self._controller.preset_selected.emit(name)
            EqAB.of(self._controller).apply_preset(name)


# ---------------- Mise en page ----------------


class Card(SimpleCardWidget):
    """Carte à lignes séparées par un filet."""

    def __init__(self, margins: tuple[int, int, int, int] = (12, 6, 12, 6), spacing: int = 6, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.box = QVBoxLayout(self)
        self.box.setContentsMargins(*margins)
        self.box.setSpacing(spacing)

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self.box.addWidget(widget, stretch)
        return widget


class SettingRow(QWidget):
    """Ligne de réglage : titre, sous-titre et commandes à droite.

    Un titre de l'application passe à la ligne ; un nom d'appareil ou de flux (`one_line`) est raccourci.
    """

    def __init__(
        self,
        title: str,
        subtitle: str = "",
        parent: QWidget | None = None,
        muted: bool = False,
        one_line: bool = False,
    ) -> None:
        super().__init__(parent)
        self.row = QHBoxLayout(self)
        self.row.setContentsMargins(0, 2, 0, 2)
        self.row.setSpacing(8)
        self.setMinimumHeight(38)
        texts = QVBoxLayout()
        texts.setSpacing(0)
        texts.addStretch(1)  # centre les textes ; un alignement leur donnerait une hauteur trop faible
        self.title = PlainLabel(title, self, muted=muted) if one_line or muted else WrapLabel(title, self)
        texts.addWidget(self.title)
        self.subtitle = PlainLabel(subtitle, self, muted=True)
        self.subtitle.setVisible(bool(subtitle))
        texts.addWidget(self.subtitle)
        texts.addStretch(1)
        self.row.addLayout(texts, 1)

    def set_subtitle(self, text: str) -> None:
        self.subtitle.setText(text)
        self.subtitle.setVisible(bool(text))

    def add(self, widget: QWidget, stretch: int = 0) -> QWidget:
        self.row.addWidget(widget, stretch, Qt.AlignmentFlag.AlignVCenter)
        return widget


def heading(text: str, parent: QWidget | None = None) -> WrapLabel:
    return WrapLabel(text, parent, strong=True)


class AskDialog(MessageBoxBase):
    """Question ou information en texte brut, avec une action facultative et un bouton pour fermer."""

    yesSignal = Signal()

    def __init__(self, title: str, body: str, action: str | None, parent: QWidget, close: str | None = None) -> None:
        super().__init__(parent)
        self.content = body
        self.title_label = WrapLabel(title, self.widget, size=20)
        self.body_label = WrapLabel(body, self.widget)
        self.viewLayout.addWidget(self.title_label)
        self.viewLayout.addWidget(self.body_label)
        self.yesButton.setText(action or "")
        self.cancelButton.setText(close or _("Cancel"))
        if action is None:
            self.hideYesButton()
        self.yesButton.clicked.connect(self.yesSignal)
        self.setAccessibleName(title)
        if parent.height() < 340:  # mode Mini
            self.viewLayout.setContentsMargins(16, 12, 16, 10)
            self.viewLayout.setSpacing(6)
            self.buttonLayout.setContentsMargins(16, 10, 16, 10)
            self.buttonGroup.setFixedHeight(53)
        buttons = [self.cancelButton] if action is None else [self.yesButton, self.cancelButton]
        for button in buttons:
            button.ensurePolished()
        m = self.buttonLayout.contentsMargins()
        need = len(buttons) * (max(b.sizeHint().width() for b in buttons) + self.buttonLayout.spacing())
        self._scroll: ScrollArea | None = None
        self.widget.setFixedWidth(min(parent.width() - 24, max(280, min(400, parent.width() - 40), need + m.left() + m.right())))


    def prefer_cancel(self) -> None:
        """Entrée et Échap ferment la question : l'action demande un clic."""
        self.yesButton.setAutoDefault(False)
        self.cancelButton.setDefault(True)
        self.cancelButton.setFocus()

    def showEvent(self, event) -> None:
        self._limit_height()
        super().showEvent(event)

    def _limit_height(self) -> None:
        """Fait défiler le texte si la question est plus haute que la fenêtre."""
        excess = self.widget.layout().heightForWidth(self.widget.width()) - (self.height() - 16)
        if excess <= 0 or self._scroll is not None:
            return
        margins = self.viewLayout.contentsMargins()
        width = self.widget.width() - margins.left() - margins.right()
        height = max(40, self.body_label.heightForWidth(width - 12) - excess)
        position = self.viewLayout.indexOf(self.body_label)
        self.viewLayout.removeWidget(self.body_label)
        self._scroll = scroll_wrap(self.body_label)
        self._scroll.setFixedHeight(height)
        self.viewLayout.insertWidget(position, self._scroll)


class ConsentRow(QWidget):
    """Case à cocher dont le texte, long, passe à la ligne."""

    def __init__(self, text: str, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        row = QHBoxLayout(self)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(4)
        self.box = CheckBox(self)
        self.box.setFixedWidth(26)
        self.box.setAccessibleName(text)
        self.label = WrapLabel(text, self)
        row.addWidget(self.box, 0, Qt.AlignmentFlag.AlignTop)
        row.addWidget(self.label, 1)

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.box.toggle()


class Toast(InfoBar):
    """Notification en texte brut, qui passe à la ligne selon la largeur réelle du texte."""

    ICONS = {"success": InfoBarIcon.SUCCESS, "warning": InfoBarIcon.WARNING, "error": InfoBarIcon.ERROR}

    def __init__(self, message: str, level: str, parent: QWidget) -> None:
        super().__init__(
            self.ICONS.get(level, InfoBarIcon.INFORMATION),
            "",
            message,
            duration=6000 if level in ("warning", "error") else 3000,
            position=InfoBarPosition.BOTTOM,
            parent=parent,
        )

    def _adjustText(self) -> None:
        label = self.contentLabel
        label.setTextFormat(Qt.TextFormat.PlainText)
        label.setWordWrap(True)
        label.setText(self.content)
        label.ensurePolished()
        lines = self.content.split("\n")
        natural = max(label.fontMetrics().horizontalAdvance(line) for line in lines) + 4
        width = max(120, min(natural, 560, self.parent().width() - 140))
        label.setFixedSize(width, label.heightForWidth(width))
        self.adjustSize()


def scroll_wrap(content: QWidget, max_width: int = CONTENT_MAX_WIDTH, center: bool = False) -> ScrollArea:
    """Défilement vertical seulement si nécessaire, contenu centré et de largeur bornée."""
    host = QWidget()
    host.setObjectName("scrollHost")
    row = QHBoxLayout(host)
    row.setContentsMargins(0, 0, 0, 0)
    content.setMaximumWidth(max_width)
    row.addStretch(1)
    row.addWidget(content, 1000, Qt.AlignmentFlag.AlignVCenter if center else Qt.AlignmentFlag.AlignTop)
    row.addStretch(1)
    area = ScrollArea()
    area.setWidgetResizable(True)
    area.setFrameShape(QFrame.Shape.NoFrame)
    area.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
    area.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    area.setWidget(host)
    area.setStyleSheet("QScrollArea{border:none;background:transparent}")
    area.viewport().setAutoFillBackground(False)
    host.setAutoFillBackground(False)
    return area


def focus_chain(root: QWidget) -> list[QWidget]:
    """Commandes atteignables par Tab, dans l'ordre visuel (celui des dispositions)."""
    if root.focusPolicy() & Qt.FocusPolicy.TabFocus:
        return [root]
    layout = root.layout()
    if isinstance(root, QScrollArea):
        children = [root.widget()]
    elif layout is not None:
        children = _layout_widgets(layout)
    else:
        children = [c for c in root.children() if isinstance(c, QWidget)]
    return [w for child in children for w in focus_chain(child)]


def _layout_widgets(layout) -> list[QWidget]:
    found: list[QWidget] = []
    for i in range(layout.count()):
        item = layout.itemAt(i)
        if item.widget() is not None:
            found.append(item.widget())
        elif item.layout() is not None:
            found += _layout_widgets(item.layout())
    return found


class PageBase(QWidget):
    """Page liée au contrôleur : `sync()` recopie l'état, sans jamais envoyer de commande."""

    def __init__(self, controller, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.controller = controller
        self._chain: list[QWidget] = []
        self.outer = QVBoxLayout(self)
        self.outer.setContentsMargins(0, 0, 0, 0)
        self.outer.setSpacing(0)

    def start(self) -> None:
        """À appeler une fois la page construite."""
        self.controller.state_changed.connect(self._on_state)
        self.controller.controls_enabled.connect(self._on_controls)
        self._on_controls(self.controller.controls_allowed)
        self.order_tabs()

    def _on_state(self) -> None:
        self.sync()
        self.order_tabs()

    def order_tabs(self) -> None:
        """Remet l'ordre de tabulation après l'ajout de boutons ou de lignes."""
        chain = focus_chain(self)
        if chain != self._chain:
            self._chain = chain
            for first, second in zip(chain, chain[1:]):
                QWidget.setTabOrder(first, second)

    def _on_controls(self, enabled: bool) -> None:
        self.set_controls(enabled)
        self.sync()

    def set_controls(self, enabled: bool) -> None:
        raise NotImplementedError

    def sync(self) -> None:
        raise NotImplementedError


# ---------------- Dessins ----------------


class EqCurve(QWidget):
    """Courbe lissée des 7 bandes (−5 à +5 dB), avec une courbe de rappel facultative."""

    def __init__(self, height: int = 64, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._values = [0.0] * 7
        self._ghost: list[float] | None = None
        self.setLayoutDirection(Qt.LayoutDirection.LeftToRight)
        self.setMinimumHeight(height)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)
        qconfig.themeChanged.connect(self._repaint)
        qconfig.themeColorChanged.connect(self._repaint)
        self.set_values(self._values)

    def _repaint(self, *_args) -> None:
        self.update()

    @staticmethod
    def _clean(values) -> list[float]:
        out = [max(-5.0, min(5.0, float(v))) for v in list(values)[:7]]
        return out + [0.0] * (7 - len(out))

    def values(self) -> list[float]:
        return list(self._values)

    def set_values(self, db_values, ghost=None) -> None:
        self._values = self._clean(db_values)
        self._ghost = None if ghost is None else self._clean(ghost)
        text = ", ".join(f"{_(f)} {format_db(int(v))}" for f, v in zip(EQ_7BAND_LABELS, self._values))
        self.setAccessibleName(_("Equalizer curve: {values}").format(values=text))
        self.update()

    def paintEvent(self, _event) -> None:
        width, height = self.width(), self.height()
        if width <= 60 or height <= 30:
            return
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        # Mêmes marges que les colonnes de curseurs : chaque point est au-dessus du sien.
        step = width / 7.0
        left, right = step / 2, width - step / 2
        top, bottom = 7.0, height - 7.0
        mid = (top + bottom) / 2

        def y_of(db: float) -> float:
            return mid - db / 5.0 * (bottom - top) / 2

        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fg(0.04))
        painter.drawRoundedRect(QRectF(0, 0, width, height), 4, 4)
        painter.setLayoutDirection(Qt.LayoutDirection.LeftToRight)  # « +5 », jamais « 5+ »
        font = QFont(self.font())
        font.setPixelSize(10)
        painter.setFont(font)
        for db, label in ((5, "+5"), (0, "0"), (-5, "−5")):
            y = y_of(db)
            painter.setPen(QPen(fg(0.30 if db == 0 else 0.13), 1.2 if db == 0 else 0.8))
            painter.drawLine(QPointF(24, y), QPointF(width - 6, y))
            painter.setPen(fg(0.65))
            painter.drawText(QRectF(2, y - 7, 18, 14), Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter, label)
        painter.setPen(QPen(fg(0.10), 0.7))
        xs = [left + i * (right - left) / 6 for i in range(7)]
        for x in xs:
            painter.drawLine(QPointF(x, top), QPointF(x, bottom))

        accent = themeColor() if self.isEnabled() else fg(0.35)
        if self._ghost is not None:
            pen = QPen(fg(0.55), 1.4, Qt.PenStyle.DashLine)
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(pen)
            painter.drawPath(self._spline([QPointF(x, y_of(v)) for x, v in zip(xs, self._ghost)]))
        points = [QPointF(x, y_of(v)) for x, v in zip(xs, self._values)]
        curve = self._spline(points)
        area = QPainterPath(curve)
        area.lineTo(points[-1].x(), mid)
        area.lineTo(points[0].x(), mid)
        area.closeSubpath()
        fill = QColor(accent)
        fill.setAlphaF(accent.alphaF() * 0.22)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(fill)
        painter.drawPath(area)
        painter.setBrush(Qt.BrushStyle.NoBrush)
        painter.setPen(QPen(accent, 2.2, Qt.PenStyle.SolidLine, Qt.PenCapStyle.RoundCap))
        painter.drawPath(curve)
        painter.setPen(Qt.PenStyle.NoPen)
        for point in points:
            painter.setBrush(accent)
            painter.drawEllipse(point, 3.6, 3.6)
            painter.setBrush(on_accent())
            painter.drawEllipse(point, 1.6, 1.6)

    @staticmethod
    def _spline(pts: list[QPointF]) -> QPainterPath:
        """Courbe de Catmull-Rom passant par tous les points."""
        path = QPainterPath(pts[0])
        for i in range(len(pts) - 1):
            p0, p1, p2, p3 = pts[max(0, i - 1)], pts[i], pts[i + 1], pts[min(len(pts) - 1, i + 2)]
            path.cubicTo(p1 + (p2 - p0) / 6.0, p2 - (p3 - p1) / 6.0, p2)
        return path


class DiamondRing(QWidget):
    """Contour en losange arrondi du pavé central de la télécommande."""

    def __init__(self, side: float = 148.0, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self._side = side
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        qconfig.themeChanged.connect(self._repaint)
        qconfig.themeColorChanged.connect(self._repaint)

    def _repaint(self, *_args) -> None:
        self.update()

    def paintEvent(self, _event) -> None:
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.translate(self.width() / 2.0, self.height() / 2.0)
        painter.rotate(45)
        painter.setPen(QPen(fg(0.18 if isDarkTheme() else 0.16), 1.6))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        half = self._side / 2
        painter.drawRoundedRect(QRectF(-half, -half, self._side, self._side), 28, 28)


def bands_to_db(bands: list[int]) -> list[int]:
    return [wire_to_db(v) for v in bands]
