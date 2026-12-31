"""Section Télécommande."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Gtk  # noqa: E402

from ..protocol import REMOTE_KEYS, cmd_remote_key
from ..source_switch import REMOTE_SOURCE_MAP
from ..i18n import _, keep_ltr
from .common import _ltr, _tip, _wrap_scroll
from .widgets import RemoteDiamondRing


class RemotePageMixin:
    """Section Télécommande."""

    def _build_remote_page(self) -> Gtk.Widget:
        wrapper = Gtk.Box(
            orientation=Gtk.Orientation.VERTICAL,
            valign=Gtk.Align.CENTER,
            halign=Gtk.Align.CENTER,
        )
        wrapper.set_margin_top(8)
        wrapper.set_margin_bottom(8)
        wrapper.set_margin_start(14)
        wrapper.set_margin_end(14)

        card = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        card.add_css_class("philips-remote-card")
        card.set_size_request(320, -1)

        def make_icon_disc(
            key_name: str,
            icon_name: str,
            tooltip: str,
            size: int = 48,
            pixel_size: int = 20,
            css: tuple[str, ...] = (),
            connect_click: bool = True,
        ) -> Gtk.Button:
            b = Gtk.Button()
            b.set_size_request(size, size)
            b.set_halign(Gtk.Align.CENTER)
            b.set_valign(Gtk.Align.CENTER)
            _tip(b, tooltip)
            b.add_css_class("remote-disc")
            for cls in css:
                b.add_css_class(cls)
            inner = Gtk.Box(
                orientation=Gtk.Orientation.HORIZONTAL,
                halign=Gtk.Align.CENTER,
                valign=Gtk.Align.CENTER,
            )
            img = Gtk.Image.new_from_icon_name(icon_name)
            img.set_pixel_size(pixel_size)
            inner.append(img)
            b.set_child(inner)
            if connect_click:
                b.connect("clicked", lambda _b, kn=key_name: self._send_remote_key(kn))
            return b

        def make_text_disc(
            key_name: str,
            label: str,
            tooltip: str,
            size: int = 50,
            css: tuple[str, ...] = (),
        ) -> Gtk.Button:
            b = Gtk.Button()
            b.set_size_request(size, size)
            b.set_halign(Gtk.Align.CENTER)
            b.set_valign(Gtk.Align.CENTER)
            _tip(b, tooltip)
            b.add_css_class("remote-disc")
            for cls in css:
                b.add_css_class(cls)
            lbl = Gtk.Label(label=label)
            lbl.set_justify(Gtk.Justification.CENTER)
            lbl.set_halign(Gtk.Align.CENTER)
            lbl.set_valign(Gtk.Align.CENTER)
            lbl.add_css_class("remote-disc-label")
            b.set_child(lbl)
            b.connect("clicked", lambda _b, kn=key_name: self._send_remote_key(kn))
            return b

        # Row 1: Power (top-left, red) & Mute (top-right)
        r1 = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL)
        r1.append(
            make_icon_disc(
                "POWER",
                "system-shutdown-symbolic",
                _("Power / Standby"),
                size=48,
                pixel_size=22,
                css=("remote-power-btn",),
            )
        )
        spacer = Gtk.Box(hexpand=True)
        r1.append(spacer)
        r1.append(
            make_icon_disc(
                "MUTE",
                "audio-volume-muted-symbolic",
                _("Mute"),
                size=48,
                pixel_size=20,
            )
        )
        card.append(r1)

        # Section 2: Source Box (2x2 with subtle border & PAIRING caption beneath BT)
        src_box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, halign=Gtk.Align.CENTER)
        src_box.add_css_class("remote-source-box")
        src_box.set_margin_start(6)
        src_box.set_margin_end(6)

        src_grid = Gtk.Grid()
        src_grid.set_column_spacing(78)
        src_grid.set_row_spacing(2)
        src_grid.set_halign(Gtk.Align.CENTER)

        phono_btn = make_text_disc("PHONO", "PHONO", _("Phono (Vinyl)"), size=50)
        src_grid.attach(phono_btn, 0, 0, 1, 1)

        bt_btn = make_icon_disc(
            "BT",
            "bluetooth-symbolic",
            _("Bluetooth (long press: pairing mode)"),
            size=50,
            pixel_size=21,
            connect_click=False,
        )
        self._bt_long_pressed = False
        bt_long = Gtk.GestureLongPress()
        bt_long.set_propagation_phase(Gtk.PropagationPhase.CAPTURE)

        def _on_bt_begin(_g: Gtk.GestureLongPress, _seq: object) -> None:
            self._bt_long_pressed = False

        def _on_bt_long_press(_g: Gtk.GestureLongPress, _x: float, _y: float) -> None:
            self._bt_long_pressed = True
            self._send_remote_key("BT", long_press=True)
            self._toast(_("Bluetooth pairing command sent"))

        def _on_bt_clicked(_b: Gtk.Button) -> None:
            if self._bt_long_pressed:
                self._bt_long_pressed = False
                return
            self._send_remote_key("BT")

        bt_long.connect("begin", _on_bt_begin)
        bt_long.connect("pressed", _on_bt_long_press)
        bt_btn.add_controller(bt_long)
        bt_btn.connect("clicked", _on_bt_clicked)
        src_grid.attach(bt_btn, 1, 0, 1, 1)

        pairing_lbl = Gtk.Label(label="PAIRING")
        pairing_lbl.add_css_class("remote-pairing-label")
        pairing_lbl.set_halign(Gtk.Align.CENTER)
        pairing_lbl.set_margin_top(2)
        pairing_lbl.set_margin_bottom(2)
        src_grid.attach(pairing_lbl, 1, 1, 1, 1)

        audio_in_btn = make_text_disc("AUDIO_IN", "AUDIO\nIN", _("Audio In (3.5 mm)"), size=50)
        src_grid.attach(audio_in_btn, 0, 2, 1, 1)

        aura_btn = make_icon_disc(
            "AURACAST",
            "auracast-symbolic",
            keep_ltr("Auracast™"),
            size=50,
            pixel_size=24,
        )
        src_grid.attach(aura_btn, 1, 2, 1, 1)
        self._remote_source_buttons = [phono_btn, bt_btn, audio_in_btn, aura_btn]

        src_box.append(src_grid)
        card.append(src_box)

        # Section 3: Rounded-Diamond D-Pad + flanking SOUND & BT OUT discs
        overlay_w, overlay_h = 268, 204
        overlay = Gtk.Overlay()
        overlay.set_halign(Gtk.Align.CENTER)
        overlay.set_valign(Gtk.Align.CENTER)
        overlay.set_size_request(overlay_w, overlay_h)

        diamond = RemoteDiamondRing(width=overlay_w, height=overlay_h, center_y=96.0)
        overlay.set_child(diamond)

        def place_overlay(widget: Gtk.Widget, center_x: int, center_y: int, size: int) -> None:
            widget.set_halign(Gtk.Align.START)
            widget.set_valign(Gtk.Align.START)
            widget.set_margin_start(center_x - size // 2)
            widget.set_margin_top(center_y - size // 2)
            overlay.add_overlay(widget)

        cx, cy = overlay_w // 2, 96  # (134, 96)
        place_overlay(make_text_disc("VOL_UP", "VOL+", _("Volume +"), size=48), cx, cy - 62, 48)
        place_overlay(make_icon_disc("PREV", "media-skip-backward-symbolic", _("Previous"), size=48, pixel_size=20), cx - 62, cy, 48)
        self.remote_play_btn = make_icon_disc(
            "PLAY_PAUSE",
            "media-playback-start-symbolic",
            _("Play / Pause"),
            size=60,
            pixel_size=24,
        )
        place_overlay(self.remote_play_btn, cx, cy, 60)
        place_overlay(make_icon_disc("NEXT", "media-skip-forward-symbolic", _("Next"), size=48, pixel_size=20), cx + 62, cy, 48)
        place_overlay(make_text_disc("VOL_DOWN", "VOL-", _("Volume −"), size=48), cx, cy + 62, 48)

        # Flanking bottom corner buttons
        place_overlay(make_text_disc("EQ", "SOUND", _("Sound style (EQ)"), size=52), 50, 174, 52)
        place_overlay(make_text_disc("BT_OUT", "BT OUT", _("Bluetooth output (BT Out)"), size=52), overlay_w - 50, 174, 52)

        card.append(overlay)
        wrapper.append(_ltr(card))  # même disposition que la vraie télécommande dans toutes les langues

        self._sensitive_groups.append(card)
        return _wrap_scroll(wrapper)

    def _send_remote_key(self, key_name: str, long_press: bool = False) -> None:
        code = REMOTE_KEYS.get(key_name)
        if code is None:
            return
        if not long_press and key_name in REMOTE_SOURCE_MAP:
            self._begin_source_switch(REMOTE_SOURCE_MAP[key_name], cmd_remote_key(code))
            return
        self._send(cmd_remote_key(code, long_press=long_press))
        if key_name == "POWER" and not long_press:
            # Un appui POWER réveille la platine (ou la met en veille) : on relit l'état une
            # fois qu'elle a changé d'état, en deux temps car le réveil peut être un peu lent.
            self._later("wake_reread_1", 800, self._query_all_state)
            self._later("wake_reread_2", 2000, self._query_all_state)
