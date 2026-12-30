"""Widgets dessinés avec Cairo."""

from __future__ import annotations

import cairo
import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gtk  # noqa: E402


class EqCurveWidget(Gtk.DrawingArea):
    """Smooth Cairo curve visualizing the 7-band EQ response (-5..+5 dB)."""

    def __init__(self, height: int = 92) -> None:
        super().__init__()
        self._values: list[float] = [0.0] * 7
        self.set_content_height(height)
        self.set_hexpand(True)
        self.set_margin_top(6)
        self.set_margin_bottom(2)
        self.set_margin_start(8)
        self.set_margin_end(8)
        self.set_draw_func(self._on_draw)
        self.connect("state-flags-changed", lambda *_args: self.queue_draw())  # grisée ou non

    def set_values(self, db_values: list[int]) -> None:
        self._values = [max(-5.0, min(5.0, float(v))) for v in db_values[:7]]
        while len(self._values) < 7:
            self._values.append(0.0)
        self.queue_draw()

    def _on_draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, width: int, height: int) -> None:
        if width <= 20 or height <= 20:
            return
        dark = Adw.StyleManager.get_default().get_dark()
        if dark:
            grid_rgba = (1.0, 1.0, 1.0, 0.25)
            zero_rgba = (1.0, 1.0, 1.0, 0.50)
            text_rgba = (1.0, 1.0, 1.0, 0.80)
            accent_rgb = (0.38, 0.65, 0.98)
            bg_rgba = (1.0, 1.0, 1.0, 0.04)
        else:
            grid_rgba = (0.0, 0.0, 0.0, 0.20)
            zero_rgba = (0.0, 0.0, 0.0, 0.45)
            text_rgba = (0.0, 0.0, 0.0, 0.75)
            accent_rgb = (0.11, 0.44, 0.85)
            bg_rgba = (0.0, 0.0, 0.0, 0.03)

        pad_l, pad_r, pad_t, pad_b = 30.0, 14.0, 10.0, 12.0
        plot_w = max(10.0, width - pad_l - pad_r)
        plot_h = max(10.0, height - pad_t - pad_b)
        mid_y = pad_t + plot_h / 2.0

        def db_to_y(db: float) -> float:
            return mid_y - (db / 5.0) * (plot_h / 2.0)

        def idx_to_x(idx: int) -> float:
            return pad_l + (idx / 6.0) * plot_w

        cr.push_group()
        cr.set_source_rgba(*bg_rgba)
        cr.rectangle(pad_l - 4, pad_t - 4, plot_w + 8, plot_h + 8)
        cr.fill()

        cr.select_font_face("Sans", cairo.FONT_SLANT_NORMAL, cairo.FONT_WEIGHT_NORMAL)
        cr.set_font_size(9.0)
        for db, lbl in ((5, "+5"), (0, "0"), (-5, "−5")):
            y = db_to_y(db)
            cr.set_source_rgba(*(zero_rgba if db == 0 else grid_rgba))
            cr.set_line_width(1.2 if db == 0 else 0.8)
            cr.move_to(pad_l, y)
            cr.line_to(pad_l + plot_w, y)
            cr.stroke()
            cr.set_source_rgba(*text_rgba)
            cr.move_to(4, y + 3.0)
            cr.show_text(lbl)

        cr.set_source_rgba(*grid_rgba)
        cr.set_line_width(0.6)
        for i in range(7):
            x = idx_to_x(i)
            cr.move_to(x, pad_t)
            cr.line_to(x, pad_t + plot_h)
            cr.stroke()

        pts = [(idx_to_x(i), db_to_y(self._values[i])) for i in range(7)]

        def trace_curve() -> None:
            cr.move_to(*pts[0])
            for i in range(len(pts) - 1):
                p0 = pts[max(0, i - 1)]
                p1 = pts[i]
                p2 = pts[i + 1]
                p3 = pts[min(len(pts) - 1, i + 2)]
                c1x = p1[0] + (p2[0] - p0[0]) / 6.0
                c1y = p1[1] + (p2[1] - p0[1]) / 6.0
                c2x = p2[0] - (p3[0] - p1[0]) / 6.0
                c2y = p2[1] - (p3[1] - p1[1]) / 6.0
                cr.curve_to(c1x, c1y, c2x, c2y, p2[0], p2[1])

        trace_curve()
        cr.line_to(pts[-1][0], mid_y)
        cr.line_to(pts[0][0], mid_y)
        cr.close_path()
        cr.set_source_rgba(*accent_rgb, 0.22)
        cr.fill()

        trace_curve()
        cr.set_source_rgba(*accent_rgb, 0.95)
        cr.set_line_width(2.2)
        cr.set_line_cap(cairo.LINE_CAP_ROUND)
        cr.stroke()

        for x, y in pts:
            cr.arc(x, y, 3.6, 0, 2.0 * 3.141592653589793)
            cr.set_source_rgba(*accent_rgb, 1.0)
            cr.fill()
            cr.arc(x, y, 1.7, 0, 2.0 * 3.141592653589793)
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.9 if not dark else 0.25)
            cr.fill()
        cr.pop_group_to_source()
        cr.paint_with_alpha(1.0 if self.is_sensitive() else 0.5)


class RemoteDiamondRing(Gtk.DrawingArea):
    """45°-rotated rounded-square outline framing the D-pad buttons."""

    def __init__(self, width: int = 268, height: int = 204, center_y: float = 96.0) -> None:
        super().__init__()
        self._center_y = center_y
        self.set_content_width(width)
        self.set_content_height(height)
        self.set_size_request(width, height)
        self.set_can_target(False)
        self.set_draw_func(self._on_draw)

    def _on_draw(self, _area: Gtk.DrawingArea, cr: cairo.Context, width: int, height: int) -> None:
        if width <= 20 or height <= 20:
            return
        dark = Adw.StyleManager.get_default().get_dark()
        if dark:
            cr.set_source_rgba(1.0, 1.0, 1.0, 0.18)
        else:
            cr.set_source_rgba(0xDC / 255.0, 0xDC / 255.0, 0xDC / 255.0, 1.0)
        cr.set_line_width(1.6)

        cx = width / 2.0
        cy = self._center_y
        side = 148.0
        half = side / 2.0
        r = 28.0
        pi = 3.141592653589793

        cr.save()
        cr.translate(cx, cy)
        cr.rotate(pi / 4.0)
        cr.new_sub_path()
        cr.arc(half - r, -half + r, r, -pi / 2.0, 0.0)
        cr.arc(half - r, half - r, r, 0.0, pi / 2.0)
        cr.arc(-half + r, half - r, r, pi / 2.0, pi)
        cr.arc(-half + r, -half + r, r, pi, 1.5 * pi)
        cr.close_path()
        cr.stroke()
        cr.restore()
