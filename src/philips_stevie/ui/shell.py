"""Fenêtre, barre latérale, mode Mini, navigation et raccourcis."""

from __future__ import annotations

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, Gdk, Gio, GObject, Gtk  # noqa: E402

from ..protocol import PLAYBACK_PLAY_PAUSE, SOURCE_LABELS
from ..i18n import AUTO, LANGUAGES, _, keep_ltr
from .common import APP_NAME, PLAY_PAUSE_GLYPH, SIDEBAR_SECTIONS, _button, _fit, _ltr, _name, _tip, _tip_if_cut


class ShellMixin:
    """Fenêtre, barre latérale, mode Mini, navigation et raccourcis."""

    _compact_height = 0

    def _build_ui(self) -> None:
        self.toast_overlay = Adw.ToastOverlay()
        self.set_content(self.toast_overlay)

        self.root_stack = Gtk.Stack()
        self.root_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        # Le mode Mini garde sa propre taille, plus petite que celle de la vue complète.
        self.root_stack.set_hhomogeneous(False)
        self.root_stack.set_vhomogeneous(False)
        self.toast_overlay.set_child(self.root_stack)

        # ---- Full view: Adw.OverlaySplitView (barre latérale rétractable) ----
        self.split_view = Adw.OverlaySplitView()
        self.split_view.set_min_sidebar_width(185)
        self.split_view.set_max_sidebar_width(240)
        self.split_view.set_sidebar_width_fraction(0.28)
        self.split_view.set_show_sidebar(True)
        self.split_view.set_sidebar(self._build_sidebar_page())
        self.split_view.set_content(self._build_content_page())

        bp = Adw.Breakpoint.new(Adw.BreakpointCondition.parse("max-width: 600sp"))
        bp.add_setter(self.split_view, "collapsed", True)
        self.add_breakpoint(bp)

        self.root_stack.add_named(self.split_view, "full")
        self.root_stack.add_named(self._build_compact_page(), "compact")
        self.root_stack.set_visible_child_name("full")

    def _build_sidebar_page(self) -> Gtk.Widget:
        toolbar = Adw.ToolbarView()

        # Top header bar: compact connect button + refresh
        header = Adw.HeaderBar()
        header.set_show_title(False)
        toolbar.add_top_bar(header)

        self.connect_btn = Gtk.Button()
        self.connect_btn.add_css_class("suggested-action")
        self.connect_btn.connect("clicked", self._on_connect_clicked)
        conn_inner = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        self.conn_dot = Gtk.Box()
        self.conn_dot.add_css_class("status-dot")
        self.conn_dot.add_css_class("status-dot-off")
        self.conn_dot.set_valign(Gtk.Align.CENTER)
        self.spinner = Gtk.Spinner()
        self.spinner.set_visible(False)
        self.conn_btn_label = Gtk.Label(label=_("Connect"))
        conn_inner.append(self.conn_dot)
        conn_inner.append(self.spinner)
        conn_inner.append(_fit(self.conn_btn_label))
        self.connect_btn.set_child(conn_inner)
        header.pack_start(self.connect_btn)

        self.refresh_btn = Gtk.Button.new_from_icon_name("view-refresh-symbolic")
        _tip(self.refresh_btn, _("Refresh status (Ctrl+R)"))
        self.refresh_btn.connect("clicked", lambda _b: self._query_all_state())
        self.refresh_btn.set_sensitive(False)
        header.pack_end(self.refresh_btn)

        self.mini_btn = Gtk.Button.new_from_icon_name("view-restore-symbolic")
        self.mini_btn.add_css_class("flat")
        _tip(self.mini_btn, _("Mini mode (Ctrl+M)"))
        self.mini_btn.connect("clicked", lambda _b: self._set_compact_mode(True))
        header.pack_end(self.mini_btn)

        # Navigation ListBox
        self.sidebar_list = Gtk.ListBox()
        self.sidebar_list.set_selection_mode(Gtk.SelectionMode.SINGLE)
        self.sidebar_list.add_css_class("navigation-sidebar")
        self.sidebar_list.set_vexpand(True)

        for section_id, title, icon_name in SIDEBAR_SECTIONS:
            row = Gtk.ListBoxRow()
            row._section_id = section_id  # type: ignore[attr-defined]
            box = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=10)
            box.set_margin_top(6)
            box.set_margin_bottom(6)
            box.set_margin_start(6)
            box.set_margin_end(6)
            img = Gtk.Image.new_from_icon_name(icon_name)
            lbl = Gtk.Label(label=_(title), xalign=0.0, hexpand=True)
            _fit(lbl)
            box.append(img)
            box.append(lbl)
            row.set_child(box)
            self.sidebar_list.append(row)
            self._sidebar_rows[section_id] = row

        self.sidebar_list.connect("row-selected", self._on_sidebar_row_selected)
        # En fenêtre étroite, la section déjà choisie doit pouvoir être rouverte.
        self.sidebar_list.connect("row-activated", self._on_sidebar_row_selected)
        toolbar.set_content(self.sidebar_list)

        # Bottom bar: connection status dot + subtitle
        footer = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=6)
        footer.add_css_class("sidebar-footer")

        self.footer_dot = Gtk.Box()
        self.footer_dot.add_css_class("status-dot")
        self.footer_dot.add_css_class("status-dot-off")
        self.footer_dot.set_valign(Gtk.Align.CENTER)
        footer.append(self.footer_dot)

        self.sidebar_status_label = Gtk.Label(label=_("Not connected"), xalign=0.0, hexpand=True)
        self.sidebar_status_label.add_css_class("caption")
        self.sidebar_status_label.add_css_class("dim-label")
        _fit(self.sidebar_status_label)
        footer.append(self.sidebar_status_label)

        toolbar.add_bottom_bar(footer)
        return toolbar

    def _build_content_page(self) -> Gtk.Widget:
        toolbar = Adw.ToolbarView()

        header = Adw.HeaderBar()
        self.content_title = Adw.WindowTitle(title=_("Listen"), subtitle=_("Not connected"))
        header.set_title_widget(self.content_title)

        # Bouton pour replier/déplier la barre latérale (voir aussi F9).
        self.sidebar_toggle_btn = Gtk.ToggleButton(icon_name="sidebar-show-symbolic")
        _tip(self.sidebar_toggle_btn, _("Toggle navigation"))
        self.split_view.bind_property(
            "show-sidebar",
            self.sidebar_toggle_btn,
            "active",
            GObject.BindingFlags.BIDIRECTIONAL | GObject.BindingFlags.SYNC_CREATE,
        )
        header.pack_start(self.sidebar_toggle_btn)

        # Menu principal style GNOME : empaqueté en premier pour rester tout à droite,
        # juste à côté des boutons de fenêtre et devant le bouton Power.
        self._install_menu_actions()
        self.menu_btn = Gtk.MenuButton(
            icon_name="open-menu-symbolic", primary=True, menu_model=self._build_main_menu()
        )
        _tip(self.menu_btn, _("Main menu"))
        header.pack_end(self.menu_btn)

        self.power_btn = Gtk.Button.new_from_icon_name("system-shutdown-symbolic")
        self.power_btn.add_css_class("destructive-action")
        self.power_btn.add_css_class("circular")
        _tip(self.power_btn, _("Standby / Power"))
        self.power_btn.connect("clicked", lambda _b: self._send_remote_key("POWER"))
        self.power_btn.set_sensitive(False)
        header.pack_end(self.power_btn)

        toolbar.add_top_bar(header)

        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        toolbar.set_content(body)

        self.banner = self._pairing_banner()
        body.append(self.banner)

        self.standby_banner = self._make_standby_banner()
        body.append(self.standby_banner)

        self.section_stack = Gtk.Stack()
        self.section_stack.set_transition_type(Gtk.StackTransitionType.CROSSFADE)
        self.section_stack.set_vexpand(True)
        body.append(self.section_stack)

        self.section_stack.add_named(self._build_listen_page(), "listen")
        self.section_stack.add_named(self._build_sound_page(), "sound")
        self.section_stack.add_named(self._build_sonic_page(), "sonic")
        self.section_stack.add_named(self._build_broadcast_page(), "broadcast")
        self.section_stack.add_named(self._build_remote_page(), "remote")
        self.section_stack.add_named(self._build_device_page(), "device")

        return toolbar

    def _install_menu_actions(self) -> None:
        language = Gio.SimpleAction.new("language", None)
        language.connect("activate", lambda *_a: self._open_language_dialog())
        self.add_action(language)
        about = Gio.SimpleAction.new("about", None)
        about.connect("activate", lambda *_a: self._show_about_dialog())
        self.add_action(about)

    def _build_main_menu(self) -> Gio.Menu:
        menu = Gio.Menu()
        menu.append(_("Language…"), "win.language")
        menu.append(_("About Stevie Control"), "win.about")
        return menu

    def _open_language_dialog(self) -> None:
        self._language_codes = [AUTO, *LANGUAGES]
        self.language_row = Adw.ComboRow(
            title=_("Language"),
            subtitle=_("Applies after restart"),
            model=Gtk.StringList.new([_("Automatic (system)"), *LANGUAGES.values()]),
            use_markup=False,
            expression=Gtk.PropertyExpression.new(Gtk.StringObject, None, "string"),
            enable_search=True,
        )
        _tip_if_cut(self.language_row)
        self._select_language_row()
        self.language_row.connect("notify::selected", self._on_language_selected)

        group = Adw.PreferencesGroup()
        group.add(self.language_row)
        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        box.set_margin_top(12)
        box.set_margin_bottom(18)
        box.set_margin_start(12)
        box.set_margin_end(12)
        box.append(group)

        view = Adw.ToolbarView()
        view.add_top_bar(Adw.HeaderBar())
        view.set_content(Adw.Clamp(maximum_size=440, child=box))

        dialog = Adw.Dialog()
        dialog.set_title(_("Language"))
        dialog.set_content_width(460)
        dialog.set_child(view)
        dialog.present(self)

    def _select_language_row(self) -> None:
        code = self.config.language
        self.language_row.set_selected(self._language_codes.index(code) if code in self._language_codes else 0)

    def _on_language_selected(self, row: Adw.ComboRow, _pspec: object) -> None:
        idx = row.get_selected()
        if idx >= len(self._language_codes) or self._language_codes[idx] == self.config.language:
            return
        try:
            self.config.language = self._language_codes[idx]
        except OSError:
            self._toast(_("The language could not be saved."))
            return
        self._toast(_("The new language will be used the next time you start the app."), timeout=5)

    def _pairing_banner(self) -> Adw.Banner:
        banner = Adw.Banner(use_markup=False)
        banner.set_title(
            _("Pairing required: press the Play/Pause button ({key}) on the turntable to allow this computer.").format(key=PLAY_PAUSE_GLYPH)
        )
        banner.set_button_label(_("I pressed it"))
        banner.connect("button-clicked", self._on_banner_clicked)
        banner.set_revealed(False)
        return banner

    def _make_standby_banner(self) -> Adw.Banner:
        banner = Adw.Banner(use_markup=False)
        banner.set_title(_("The turntable is in standby."))
        banner.set_button_label(_("Wake"))
        banner.connect("button-clicked", self._on_standby_banner_clicked)
        banner.set_revealed(False)
        return banner

    def _on_standby_banner_clicked(self, _banner: Adw.Banner) -> None:
        self._send_remote_key("POWER")

    def _update_standby_banner(self) -> None:
        reveal = self.client.is_connected and self._standby and not self.ota.is_active
        self.standby_banner.set_revealed(reveal)

    def _build_compact_page(self) -> Gtk.Widget:
        toolbar = Adw.ToolbarView()

        header = Adw.HeaderBar()
        self.compact_title = Adw.WindowTitle(title=APP_NAME, subtitle=_("Not connected"))
        header.set_title_widget(self.compact_title)

        exit_mini_btn = Gtk.Button.new_from_icon_name("view-fullscreen-symbolic")
        _tip(exit_mini_btn, _("Full view (Ctrl+M)"))
        exit_mini_btn.connect("clicked", lambda _b: self._set_compact_mode(False))
        header.pack_start(exit_mini_btn)

        self.compact_power_btn = Gtk.Button.new_from_icon_name("system-shutdown-symbolic")
        self.compact_power_btn.add_css_class("destructive-action")
        self.compact_power_btn.add_css_class("circular")
        _tip(self.compact_power_btn, _("Standby / Power"))
        self.compact_power_btn.connect("clicked", lambda _b: self._send_remote_key("POWER"))
        header.pack_end(self.compact_power_btn)

        self.compact_connect_btn = Gtk.Button.new_from_icon_name("bluetooth-active-symbolic")
        self.compact_connect_btn.add_css_class("suggested-action")
        _tip(self.compact_connect_btn, _("Connect / Disconnect"))
        self.compact_connect_btn.connect("clicked", self._on_connect_clicked)
        header.pack_end(self.compact_connect_btn)

        toolbar.add_top_bar(header)

        box = Gtk.Box(orientation=Gtk.Orientation.VERTICAL, spacing=10)
        box.set_margin_top(10)
        box.set_margin_bottom(12)
        box.set_margin_start(12)
        box.set_margin_end(12)

        # Source pills
        self._compact_src_flow = Gtk.FlowBox()
        self._compact_src_flow.set_selection_mode(Gtk.SelectionMode.NONE)
        self._compact_src_flow.set_column_spacing(6)
        self._compact_src_flow.set_row_spacing(6)
        self._compact_src_flow.set_homogeneous(True)
        self._compact_src_flow.set_min_children_per_line(2)
        self._compact_src_flow.set_max_children_per_line(4)
        box.append(self._compact_src_flow)

        # Volume card
        vol_card = Gtk.Box(orientation=Gtk.Orientation.HORIZONTAL, spacing=4)
        vol_card.add_css_class("compact-vol-card")

        self.compact_mute_btn = Gtk.ToggleButton()
        self.compact_mute_btn.set_icon_name("audio-volume-high-symbolic")
        self.compact_mute_btn.add_css_class("flat")
        _tip(self.compact_mute_btn, _("Mute (M)"))
        self.compact_mute_btn.connect("toggled", self._on_mute_btn_toggled)
        vol_card.append(self.compact_mute_btn)

        minus_btn = Gtk.Button.new_from_icon_name("list-remove-symbolic")
        minus_btn.add_css_class("flat")
        _tip(minus_btn, _("Volume down (↓)"))
        minus_btn.connect("clicked", lambda _b: self._nudge_volume(-1))
        vol_card.append(minus_btn)

        self.compact_vol_scale = Gtk.Scale.new_with_range(Gtk.Orientation.HORIZONTAL, 0, 32, 1)
        self.compact_vol_scale.set_hexpand(True)
        _name(self.compact_vol_scale, _("Volume"))
        self.compact_vol_scale.set_draw_value(False)
        self.compact_vol_scale.connect("value-changed", self._on_volume_changed)
        vol_card.append(self.compact_vol_scale)

        plus_btn = Gtk.Button.new_from_icon_name("list-add-symbolic")
        plus_btn.add_css_class("flat")
        _tip(plus_btn, _("Volume up (↑)"))
        plus_btn.connect("clicked", lambda _b: self._nudge_volume(+1))
        vol_card.append(plus_btn)

        self.compact_vol_label = Gtk.Label(label="0 / 32")
        self.compact_vol_label.add_css_class("numeric")
        self.compact_vol_label.set_width_chars(7)
        vol_card.append(self.compact_vol_label)
        box.append(_ltr(vol_card))

        # Quick EQ preset dropdown + Apply
        preset_list = Gtk.ListBox()
        preset_list.set_selection_mode(Gtk.SelectionMode.NONE)
        preset_list.add_css_class("boxed-list")
        self.compact_preset_row = Adw.ComboRow(title=_("EQ preset"), model=self.preset_model, use_markup=False)
        _tip_if_cut(self.compact_preset_row)
        apply_btn = _button(_("Apply"))
        apply_btn.add_css_class("suggested-action")
        apply_btn.set_valign(Gtk.Align.CENTER)
        apply_btn.connect("clicked", lambda _b: self._apply_selected_preset(self.compact_preset_row))
        self.compact_preset_row.add_suffix(apply_btn)
        preset_list.append(self.compact_preset_row)
        box.append(preset_list)

        self._sensitive_groups.extend([self._compact_src_flow, vol_card, preset_list])
        # Même bannière que dans la vue complète, qui est cachée en mode Mini.
        self.compact_banner = self._pairing_banner()
        self.banner.bind_property("revealed", self.compact_banner, "revealed", GObject.BindingFlags.SYNC_CREATE)
        self.compact_banner.connect("notify::revealed", self._on_compact_banner_revealed)
        self.compact_standby_banner = self._make_standby_banner()
        self.standby_banner.bind_property(
            "revealed", self.compact_standby_banner, "revealed", GObject.BindingFlags.SYNC_CREATE
        )
        self.compact_standby_banner.connect("notify::revealed", self._on_compact_banner_revealed)
        body = Gtk.Box(orientation=Gtk.Orientation.VERTICAL)
        body.append(self.compact_banner)
        body.append(self.compact_standby_banner)
        body.append(box)
        toolbar.set_content(body)
        return toolbar

    def _on_sidebar_row_selected(self, _lb: Gtk.ListBox, row: Gtk.ListBoxRow | None) -> None:
        if row is None:
            return
        section_id = getattr(row, "_section_id", "listen")
        self._select_section(section_id, show_content=True)

    def _select_section(self, section_id: str, show_content: bool = True) -> None:
        if section_id not in self._sidebar_rows:
            return
        self._active_section = section_id
        self.section_stack.set_visible_child_name(section_id)
        title = self._section_titles.get(section_id, APP_NAME)
        self.content_title.set_title(title)
        target_row = self._sidebar_rows[section_id]
        if self.sidebar_list.get_selected_row() is not target_row:
            self.sidebar_list.select_row(target_row)
        # En mode replié, la barre latérale est un calque : la refermer révèle le contenu.
        if show_content and self.split_view.get_collapsed():
            self.split_view.set_show_sidebar(False)

    def _set_compact_mode(self, compact: bool, persist: bool = True) -> None:
        self._compact_mode = compact
        if compact:
            self.root_stack.set_visible_child_name("compact")
            self._compact_height = self._needed_compact_height()
            self.set_size_request(360, self._compact_height)
            self.set_default_size(380, self._compact_height)
            if self.compact_banner.get_revealed() or self.compact_standby_banner.get_revealed():
                self._on_compact_banner_revealed()
        else:
            self.root_stack.set_visible_child_name("full")
            self.set_size_request(400, 380)
            self.set_default_size(760, 540)
        if persist:
            self.config.compact_mode = compact

    def _needed_compact_height(self) -> int:
        page = self.root_stack.get_child_by_name("compact")
        return max(260, page.measure(Gtk.Orientation.VERTICAL, 380)[0])

    def _on_compact_banner_revealed(self, *_args: object) -> None:
        if not self._compact_mode:
            return
        # Mesurée une fois l'animation de la bannière terminée (250 ms).
        self._later("compact_fit", 300, self._fit_compact_height)

    def _fit_compact_height(self) -> None:
        """La fenêtre ne s'agrandit pas d'elle-même : sans cela, la bannière cacherait le bas du mode Mini."""
        if not self._compact_mode:
            return
        previous, self._compact_height = self._compact_height, self._needed_compact_height()
        self.set_size_request(360, self._compact_height)
        height = self.get_height()
        if height == previous or height < self._compact_height:  # sinon, hauteur choisie par l'utilisateur
            self.set_default_size(max(360, self.get_width()), self._compact_height)

    def _update_connection_indicators(self) -> None:
        connected = self.client.is_connected
        dot_on = "status-dot-on"
        dot_off = "status-dot-off"
        for dot in (self.conn_dot, self.footer_dot):
            dot.remove_css_class(dot_on if not connected else dot_off)
            dot.add_css_class(dot_on if connected else dot_off)

        if connected:
            name = self._connected_name or "The Stevie"
            if self._standby:
                src_label = _("Standby")
            else:
                src_label = keep_ltr(_(SOURCE_LABELS.get(self._current_source, self._current_source)))
            self.sidebar_status_label.set_label(name)
            self.content_title.set_subtitle(f"{name} • {src_label}")
            self.compact_title.set_subtitle(src_label)
            self.compact_connect_btn.remove_css_class("suggested-action")
            self.compact_connect_btn.set_icon_name("bluetooth-active-symbolic")
        else:
            self.sidebar_status_label.set_label(_("Not connected"))
            self.content_title.set_subtitle(_("Not connected"))
            self.compact_title.set_subtitle(_("Not connected"))
            self.compact_connect_btn.add_css_class("suggested-action")
            self.compact_connect_btn.set_icon_name("bluetooth-disconnected-symbolic")
        self._update_standby_banner()

    def _install_shortcuts(self) -> None:
        ctrl = Gtk.EventControllerKey()
        ctrl.connect("key-pressed", self._on_key_pressed)
        self.add_controller(ctrl)

    def _on_key_pressed(self, _ctrl: Gtk.EventControllerKey, keyval: int, _keycode: int, state: Gdk.ModifierType) -> bool:
        focus = self.get_focus()
        if self.preset_popover.get_visible() or isinstance(focus, (Gtk.Editable, Gtk.Text)):
            return False
        if keyval == Gdk.KEY_F9 and not self._compact_mode:
            self.split_view.set_show_sidebar(not self.split_view.get_show_sidebar())
            return True
        ctrl_mod = bool(state & Gdk.ModifierType.CONTROL_MASK)
        if ctrl_mod and keyval in (Gdk.KEY_m, Gdk.KEY_M):
            self._set_compact_mode(not self._compact_mode)
            return True
        if ctrl_mod and keyval in (Gdk.KEY_r, Gdk.KEY_R):
            if self.client.is_connected and not self.ota.is_active:
                self._query_all_state()
            return True
        if ctrl_mod:
            nav_map = {
                Gdk.KEY_1: "listen",
                Gdk.KEY_2: "sound",
                Gdk.KEY_3: "sonic",
                Gdk.KEY_4: "broadcast",
                Gdk.KEY_5: "remote",
                Gdk.KEY_6: "device",
            }
            if keyval in nav_map:
                if self._compact_mode:
                    self._set_compact_mode(False)
                self._select_section(nav_map[keyval], show_content=True)
                return True
        if not self.client.is_connected or self.ota.is_active:
            return False
        if state & (Gdk.ModifierType.CONTROL_MASK | Gdk.ModifierType.ALT_MASK | Gdk.ModifierType.SUPER_MASK):
            return False
        if keyval in (Gdk.KEY_Up, Gdk.KEY_Down) and focus is not None and focus.is_ancestor(self.sidebar_list):
            return False  # au bout de la liste des sections, ces touches ne doivent pas régler le volume
        if keyval in (Gdk.KEY_plus, Gdk.KEY_equal, Gdk.KEY_KP_Add, Gdk.KEY_Up):
            self._nudge_volume(+1)
            return True
        if keyval in (Gdk.KEY_minus, Gdk.KEY_KP_Subtract, Gdk.KEY_Down):
            self._nudge_volume(-1)
            return True
        if keyval in (Gdk.KEY_m, Gdk.KEY_M):
            self._toggle_mute()
            return True
        if keyval == Gdk.KEY_space:
            self._send_playback(PLAYBACK_PLAY_PAUSE)
            return True
        src_map = {
            Gdk.KEY_1: 0,
            Gdk.KEY_2: 1,
            Gdk.KEY_3: 2,
            Gdk.KEY_4: 3,
        }
        if keyval in src_map:
            if self._source_switch.pending:
                return True
            idx = src_map[keyval]
            if idx < len(self._available_sources):
                src = self._available_sources[idx]
                btn = self._source_buttons.get(src)
                if btn is not None:
                    btn.set_active(True)
                    return True
        return False

    def _set_controls_sensitive(self, sensitive: bool) -> None:
        allow = sensitive and not self.ota.is_active
        for grp in self._sensitive_groups:
            grp.set_sensitive(allow)
        self.refresh_btn.set_sensitive(allow)
        self.power_btn.set_sensitive(allow)
        self.compact_power_btn.set_sensitive(allow)
        self._update_firmware_buttons(allow)
        if allow:
            self._update_dynamic_sensitivity()

    def _update_dynamic_sensitivity(self) -> None:
        allow = self.client.is_connected and not self.ota.is_active
        switching = self._source_switch.pending
        src_allow = allow and not switching
        self._src_flow.set_sensitive(src_allow)
        self._compact_src_flow.set_sensitive(src_allow)
        for btn in self._remote_source_buttons:
            btn.set_sensitive(src_allow)
        self.le_audio_row.set_sensitive(
            src_allow and self._current_source == "BLUETOOTH" and not self._auracast_active
        )
        bass_grey = bool(self._grey_bass_mask & self._eq_target_bit)
        treble_grey = bool(self._grey_treble_mask & self._eq_target_bit)
        self.bass_row.set_sensitive(not bass_grey)
        self.treble_row.set_sensitive(not treble_grey)
        self.eq7_group.set_sensitive(allow)
        self.aura_mode_row.set_sensitive(self.client.is_connected and not self._auracast_active)
        self.aura_pw_row.set_sensitive(self.client.is_connected and not self._auracast_active)

    def _toast(self, message: str, timeout: int = 3) -> None:
        toast = Adw.Toast.new(message)
        toast.set_use_markup(False)
        toast.set_timeout(timeout)
        self.toast_overlay.add_toast(toast)
