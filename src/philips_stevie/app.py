"""Native GTK 4 / Libadwaita control app for Philips TAV3000 ("The Stevie")."""

from __future__ import annotations

import argparse
import locale
import os
import sys

import gi

gi.require_version("Gtk", "4.0")
gi.require_version("Adw", "1")
from gi.repository import Adw, GLib, Gtk  # noqa: E402

from .ble_client import StevieBleClient
from .config import ConfigStore
from .i18n import _
from . import i18n
from .fota import BleOtaManager, FotaCheckResult
from .protocol import AuracastBroadcastEntry
from .source_switch import LeAudioSwitch, SourceSwitch
from .ui.broadcast import BroadcastPageMixin
from .ui.common import APP_NAME, DEFAULT_SOURCES, SIDEBAR_SECTIONS, _ensure_css
from .ui.connection import ConnectionMixin
from .ui.device import DevicePageMixin
from .ui.events import EventsMixin
from .ui.listen import ListenPageMixin
from .ui.remote import RemotePageMixin
from .ui.shell import ShellMixin
from .ui.sonic import SonicPageMixin
from .ui.sound import SoundPageMixin
from .ui.widgets import RemoteDiamondRing  # noqa: F401  (réexporté)


class StevieWindow(
    ShellMixin,
    ListenPageMixin,
    SoundPageMixin,
    SonicPageMixin,
    BroadcastPageMixin,
    RemotePageMixin,
    DevicePageMixin,
    ConnectionMixin,
    EventsMixin,
    Adw.ApplicationWindow,
):
    """Fenêtre principale : état de la platine, assemblé à partir des mixins de `ui/`."""

    def __init__(self, app: Adw.Application, auto_connect: bool = True, smoke_test: bool = False) -> None:
        super().__init__(application=app, title=APP_NAME)
        _ensure_css()
        self.set_default_size(760, 540)
        self.set_size_request(400, 380)

        self.config = ConfigStore()
        i18n.setup(self.config.language)
        # GTK et libadwaita (textes propres, sens de lecture) suivent la langue de l'application.
        os.environ["LANGUAGE"] = i18n.current_language()
        try:
            locale.setlocale(locale.LC_MESSAGES, "")  # fait oublier à gettext les textes déjà lus
        except locale.Error:
            pass
        direction = Gtk.TextDirection.RTL if i18n.is_rtl() else Gtk.TextDirection.LTR
        Gtk.Widget.set_default_direction(direction)
        self.client = StevieBleClient(
            on_packet=self._on_packet,
            on_disconnect=self._on_ble_disconnect,
        )
        self.client.set_write_error_handler(self._on_write_error)

        self.ota = BleOtaManager(
            write_fn=self._ota_write_sync,
            get_mtu_fn=lambda: self.client.char_mtu,
            on_progress=self._on_ota_progress_thread,
            on_complete=self._on_ota_complete_thread,
        )

        # Device state
        self._updating_ui = False
        self._busy = False
        self._compact_mode = False
        self._tried_scan_fallback = False
        self._connected_name: str | None = None
        self._connected_mac: str | None = None
        self._sys_raw: dict[str, bytes] = {}
        self._volume_max = 32
        self._current_volume = 0
        self._muted = False
        self._current_source = "PHONO"
        self._standby = False
        self._source_switch = SourceSwitch(initial="PHONO")
        self._le_audio_switch = LeAudioSwitch(initial=False)
        self._available_sources = list(DEFAULT_SOURCES)
        self._eq_type = 1
        self._eq_target_bit = 0x80
        self._grey_bass_mask = 0
        self._grey_treble_mask = 0
        self._eq_7band_wire = [6, 6, 6, 6, 6, 6, 6]
        self._bt_out_enabled = False
        self._auracast_active = False
        self._auracast_stopped_at: float | None = None
        self._auracast_private = False
        self._playback_playing = False
        self._speakers_on = True
        self._speakers_jack = False
        self._speakers_queried = False
        self._fw_short_version = ""
        self._fw_all_version = ""
        self._last_fota_result: FotaCheckResult | None = None
        self._pending_auracast_rx: AuracastBroadcastEntry | None = None
        self._active_section = "listen"

        # Sonic state
        self._sonic_selected_type = 1
        self._sonic_playing_type: int | None = None
        self._sonic_timers: dict[int, int] = {1: 4, 2: 4, 4: 16}
        self._sonic_volumes: dict[int, int] = {1: 50, 2: 50, 4: 50}

        # Actions différées en attente (voir _later)
        self._timers: dict[str, int] = {}

        # Shared preset model
        self.preset_model = Gtk.StringList()
        self._preset_names: list[str] = []

        # Dynamic widget maps
        self._sidebar_rows: dict[str, Gtk.ListBoxRow] = {}
        self._section_titles: dict[str, str] = {s_id: _(title) for s_id, title, _ico in SIDEBAR_SECTIONS}
        self._source_buttons: dict[str, Gtk.ToggleButton] = {}
        self._compact_source_buttons: dict[str, Gtk.ToggleButton] = {}
        self._eq_buttons: dict[int, Gtk.ToggleButton] = {}
        self._eq7_scales: list[Gtk.Scale] = []
        self._eq7_labels: list[Gtk.Label] = []
        self._bt_paired_rows: list[Gtk.Widget] = []
        self._bt_disc_rows: list[Gtk.Widget] = []
        self._aura_rx_rows: list[Gtk.Widget] = []
        self._sonic_mode_buttons: dict[int, Gtk.ToggleButton] = {}
        self._sonic_timer_buttons: list[tuple[int, Gtk.ToggleButton]] = []
        self._broadcast_tab_btns: dict[str, Gtk.ToggleButton] = {}
        self._remote_source_buttons: list[Gtk.Button] = []
        self._sensitive_groups: list[Gtk.Widget] = []
        self._bt_long_pressed = False

        self._build_ui()
        self._rebuild_source_buttons(self._available_sources)
        self._install_shortcuts()
        self._set_controls_sensitive(False)
        self._refresh_preset_models()
        self._rebuild_sonic_timer_buttons()
        self._update_connection_indicators()
        self._select_section("listen", show_content=False)

        if self.config.compact_mode:
            self._set_compact_mode(True, persist=False)

        if smoke_test:
            print("SMOKE_TEST_ACTIVATED", flush=True)
            GLib.timeout_add(300, lambda: (self.get_application().quit(), False)[1])
        elif auto_connect:
            GLib.idle_add(self._start_connect_flow)

    def do_close_request(self) -> bool:
        if self.ota.is_active:
            self._toast(_("A firmware update is in progress. Please wait or cancel it."))
            return True
        self._cancel_timers()
        self._stop_ota_verify_timer()
        self._release_ota_inhibit()
        # Sans effet s'il n'y a rien à fermer ; annule aussi une connexion en cours.
        self.client.disconnect()
        return False


class StevieApplication(Adw.Application):
    def __init__(self, auto_connect: bool = True, smoke_test: bool = False) -> None:
        super().__init__(application_id="io.github.philips_stevie.Control")
        self._auto_connect = auto_connect
        self._smoke_test = smoke_test
        self._win: StevieWindow | None = None

    def do_activate(self) -> None:
        Gtk.Window.set_default_icon_name("io.github.philips_stevie.Control")
        if self._win is None:
            self._win = StevieWindow(
                self, auto_connect=self._auto_connect, smoke_test=self._smoke_test
            )
        self._win.present()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=_("Control the Philips TAV3000 “The Stevie” turntable"))
    parser.add_argument("--no-autoconnect", action="store_true", help=_("Do not connect automatically at startup"))
    parser.add_argument("--smoke-test", action="store_true", help=_("Build the window, then quit"))
    args, remaining = parser.parse_known_args(argv)
    GLib.set_application_name(APP_NAME)
    app = StevieApplication(
        auto_connect=not args.no_autoconnect,
        smoke_test=args.smoke_test,
    )
    return app.run([sys.argv[0], *remaining])


if __name__ == "__main__":
    sys.exit(main())
