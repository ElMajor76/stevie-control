"""Constantes, style CSS et petits utilitaires partagés de l'interface."""

from __future__ import annotations

from pathlib import Path
import sys

import gi

gi.require_version("Gdk", "4.0")
gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, GLib, Gtk, Pango  # noqa: E402

from ..i18n import N_, _  # noqa: E402

APP_NAME = "Stevie Control"
PLAY_PAUSE_GLYPH = "▶⏸"

DEFAULT_SOURCES = ["PHONO", "BLUETOOTH", "AUDIO_IN", "AURA"]

SIDEBAR_SECTIONS: list[tuple[str, str, str]] = [
    # TRANSLATORS: title of the section with source, volume and playback
    ("listen", N_("Listen"), "audio-card-symbolic"),
    ("sound", N_("Sound & EQ"), "multimedia-volume-control-symbolic"),
    ("sonic", "Sonic", "weather-clear-night-symbolic"),
    ("broadcast", N_("Broadcast"), "bluetooth-active-symbolic"),
    ("remote", N_("Remote"), "input-gaming-symbolic"),
    ("device", N_("Turntable"), "system-software-update-symbolic"),
]

BROADCAST_TABS: list[tuple[str, str]] = [
    ("aura_rx", "Auracast™ RX"),
    ("aura_tx", "Auracast™ TX"),
    ("bt_out", "BT Out"),
    ("le_audio", "LE Audio"),
]

APP_CSS = """
.status-dot {
    min-width: 8px;
    min-height: 8px;
    border-radius: 99px;
}
.status-dot-on {
    background-color: #2ec27e;
}
.status-dot-off {
    background-color: color-mix(in srgb, var(--window-fg-color) 32%, transparent);
}
.philips-remote-card {
    border-radius: 18px;
    padding: 12px 18px;
    background-color: var(--card-bg-color);
    box-shadow: 0 2px 10px rgba(0, 0, 0, 0.08),
                inset 0 0 0 1px color-mix(in srgb, var(--window-fg-color) 10%, transparent);
}
.remote-source-box {
    border-radius: 8px;
    border: 1px solid color-mix(in srgb, var(--window-fg-color) 14%, transparent);
    padding: 10px 24px;
}
button.remote-disc {
    border-radius: 9999px;
    padding: 0;
    min-width: 0;
    min-height: 0;
    background-image: none;
    background-color: color-mix(in srgb, var(--window-fg-color) 9%, transparent);
    border: none;
    box-shadow: none;
    transition: background-color 140ms ease;
}
button.remote-disc:hover {
    background-color: color-mix(in srgb, var(--window-fg-color) 16%, transparent);
}
button.remote-disc:active {
    background-color: color-mix(in srgb, var(--window-fg-color) 24%, transparent);
}
button.remote-disc:disabled {
    background-color: color-mix(in srgb, var(--window-fg-color) 5%, transparent);
}
button.remote-power-btn {
    color: #c8102e;
}
.remote-disc-label {
    font-size: 10.5px;
    font-weight: 600;
    letter-spacing: 0.2px;
}
.remote-pairing-label {
    font-size: 9.5px;
    font-weight: 700;
    letter-spacing: 0.5px;
}
.sidebar-footer {
    border-top: 1px solid color-mix(in srgb, var(--window-fg-color) 8%, transparent);
    padding: 6px 10px;
}
.transport-play {
    min-width: 56px;
    min-height: 56px;
}
.transport-side {
    min-width: 42px;
    min-height: 42px;
}
.compact-vol-card {
    border-radius: 12px;
    background-color: var(--card-bg-color);
    box-shadow: 0 1px 3px rgba(0, 0, 0, 0.06),
                inset 0 0 0 1px color-mix(in srgb, var(--window-fg-color) 8%, transparent);
    padding: 8px 12px;
}
"""

_css_installed = False


def _ensure_css() -> None:
    global _css_installed
    if _css_installed:
        return
    display = Gdk.Display.get_default()
    if display is None:
        return
    provider = Gtk.CssProvider()
    provider.load_from_string(APP_CSS)
    Gtk.StyleContext.add_provider_for_display(
        display, provider, Gtk.STYLE_PROVIDER_PRIORITY_APPLICATION
    )
    # Dossier du projet, sinon emplacement utilisé par pip (voir pyproject.toml).
    assets_dir = Path(__file__).resolve().parents[3] / "assets"
    if not assets_dir.is_dir():
        assets_dir = Path(sys.prefix) / "share" / "philips-stevie" / "assets"
    if assets_dir.is_dir():
        icon_theme = Gtk.IconTheme.get_for_display(display)
        assets_str = str(assets_dir)
        if assets_str not in (icon_theme.get_search_path() or []):
            icon_theme.add_search_path(assets_str)
    _css_installed = True


def _format_db(db: int) -> str:
    return _("{value} dB").format(value=f"+{db}" if db > 0 else db)


def _format_percent(value: int) -> str:
    return _("{value}%").format(value=value)


def _tip(widget: Gtk.Widget, text: str) -> None:
    """Infobulle et nom accessible d'un bouton sans texte."""
    widget.set_tooltip_text(text)
    _name(widget, text)


def _name(widget: Gtk.Widget, text: str) -> None:
    widget.update_property([Gtk.AccessibleProperty.LABEL], [text])


def _on_query_cut_tooltip(widget: Gtk.Widget, _x: int, _y: int, _kbd: bool, tooltip: Gtk.Tooltip) -> bool:
    text = _cut_text(widget)
    tooltip.set_text(text)
    return bool(text)


def _cut_text(widget: Gtk.Widget) -> str:
    """Premier texte visible raccourci par « … » dans ce widget, ou chaîne vide."""
    if not widget.get_mapped():
        return ""
    if isinstance(widget, Gtk.Label) and widget.get_layout().is_ellipsized():
        return widget.get_text()
    child = widget.get_first_child()
    while child is not None:
        if text := _cut_text(child):
            return text
        child = child.get_next_sibling()
    return ""


def _tip_if_cut(widget: Gtk.Widget) -> None:
    widget.set_has_tooltip(True)
    widget.connect("query-tooltip", _on_query_cut_tooltip)


def _fit(widget: Gtk.Widget) -> Gtk.Widget:
    """Laisse un libellé ou un bouton se raccourcir ; l'infobulle donne alors le texte entier."""
    if isinstance(widget, Gtk.Button):
        widget.set_can_shrink(True)
    else:
        widget.set_ellipsize(Pango.EllipsizeMode.END)
    _tip_if_cut(widget)
    return widget


def _button(label: str) -> Gtk.Button:
    button = _fit(Gtk.Button(label=label))
    # Dans une ligne, le texte voisin passe à la ligne avant qu'un bouton court soit raccourci.
    button.set_size_request(min(BUTTON_KEEP_WIDTH, button.measure(Gtk.Orientation.HORIZONTAL, -1)[1]), -1)
    return button


def _toggle(label: str) -> Gtk.ToggleButton:
    return _fit(Gtk.ToggleButton(label=label))


def _group(title: str, description: str = "") -> Adw.PreferencesGroup:
    """Groupe dont les textes traduits ne sont pas lus comme du balisage Pango."""
    return Adw.PreferencesGroup(
        title=GLib.markup_escape_text(title), description=GLib.markup_escape_text(description) or None
    )


def _ltr(widget: Gtk.Widget) -> Gtk.Widget:
    """Garde de gauche à droite curseurs, commandes de lecture et télécommande (arabe, hébreu)."""
    widget.set_direction(Gtk.TextDirection.LTR)
    child = widget.get_first_child()
    while child is not None:
        _ltr(child)
        child = child.get_next_sibling()
    return widget


BUTTON_KEEP_WIDTH = 150
STACKED_ROW_WIDTH = 345  # au-delà, titre et boutons ne tiennent plus côte à côte dans la plus petite fenêtre


def _choice_row(title: str, choices: Gtk.Box, widest: Gtk.Box | None = None) -> Adw.PreferencesRow:
    """Titre et boutons liés sur une ligne, ou les boutons dessous si la langue est trop longue.

    `widest` sert à mesurer des boutons qui seront remplacés plus tard.
    """
    title_width = Gtk.Label(label=title).measure(Gtk.Orientation.HORIZONTAL, -1)[1]
    if title_width + (widest or choices).measure(Gtk.Orientation.HORIZONTAL, -1)[1] <= STACKED_ROW_WIDTH:
        row = Adw.ActionRow(title=title, use_markup=False)
        row.add_suffix(choices)
        return row
    box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=8)
    for edge in ("top", "bottom", "start", "end"):
        getattr(box, f"set_margin_{edge}")(12)
    box.append(Gtk.Label(label=title, xalign=0.0, wrap=True))
    child = choices.get_first_child()
    while child is not None:
        child.set_hexpand(True)
        child = child.get_next_sibling()
    box.append(choices)
    return Adw.PreferencesRow(title=title, use_markup=False, activatable=False, focusable=False, child=box)


def _wrap_scroll(child: Gtk.Widget) -> Gtk.ScrolledWindow:
    sw = Gtk.ScrolledWindow()
    sw.set_policy(Gtk.PolicyType.NEVER, Gtk.PolicyType.AUTOMATIC)
    sw.set_vexpand(True)
    sw.set_child(child)
    return sw
