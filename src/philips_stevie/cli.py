"""Command-line controller (`stevie-ctl`) for Philips TAV3000 ("The Stevie"), sous Linux (BlueZ).

Les commandes sont dans ``cli_core`` ; ce module ne fournit que la liaison Bluetooth.
"""

from __future__ import annotations

import sys
import time
from typing import Callable

from gi.repository import GLib

from .ble_client import (
    CACHED_LINK_TIMEOUT_S,
    CACHED_TIMEOUT_S,
    DiscoveredDevice,
    StevieBleClient,
    find_cached_philips_device,
    scan_devices,
)
from .cli_core import BaseSession, run
from .config import ConfigStore
from .i18n import _

IN_PROGRESS_ATTEMPTS = 4
IN_PROGRESS_DELAY_S = 0.5


def _pump(ctx: GLib.MainContext, duration_s: float) -> None:
    end = time.monotonic() + duration_s
    while time.monotonic() < end:
        while ctx.pending():
            ctx.iteration(False)
        time.sleep(0.01)


def _is_in_progress(exc: Exception) -> bool:
    return "org.bluez.Error.InProgress" in str(exc)


def _retry_in_progress(action: Callable[[], None]) -> None:
    """Réessaie de façon bornée quand BlueZ refuse l'opération avec InProgress, et seulement alors."""
    for attempt in range(1, IN_PROGRESS_ATTEMPTS + 1):
        try:
            action()
            return
        except Exception as exc:
            if attempt == IN_PROGRESS_ATTEMPTS or not _is_in_progress(exc):
                raise
        _pump(GLib.MainContext.default(), IN_PROGRESS_DELAY_S)


class Session(BaseSession):
    """Session BlueZ.

    Une liaison Bluetooth établie avant la CLI (application graphique ouverte) est conservée.
    """

    def __init__(self, config: ConfigStore) -> None:
        super().__init__(config)
        self._owns_link = False
        self.client = StevieBleClient(on_packet=self._on_packet, on_disconnect=self._on_disconnect)

    def _close(self) -> None:
        if self._owns_link:
            # L'application a pu se raccrocher à notre liaison entre-temps : dans ce cas, la garder.
            self.client.disconnect_if_unused()
        else:
            self.client.disconnect(close_link=False)

    def _connect_to(self, dev: DiscoveredDevice, timeout_s: float, link_timeout_s: float | None = None) -> None:
        # En cas d'échec, connect() referme lui-même la liaison qu'il aurait ouverte.
        _retry_in_progress(lambda: self.client.connect(dev.path, timeout_s=timeout_s, link_timeout_s=link_timeout_s))
        # Si le programme qui a ouvert le lien part avant nous, c'est à nous de le refermer.
        self._owns_link = not self.client.was_already_connected or self.client.joined_program
        self.link_lost = False
        self.dev = dev

    def _connect(self) -> None:
        cached = find_cached_philips_device(self.config.last_mac)
        if cached is not None:
            try:
                self._connect_to(cached, CACHED_TIMEOUT_S, CACHED_LINK_TIMEOUT_S)
            except Exception as exc:
                if _is_in_progress(exc):
                    raise RuntimeError(
                        _("Bluetooth is busy with another connection. Try again in a few seconds.")
                    ) from exc
        if self.dev is None:
            matches = [d for d in scan_devices(timeout_s=10.0, stop_on_match=True) if d.is_philips_match]
            if not matches:
                raise RuntimeError(
                    _(
                        "The Philips turntable was not found over Bluetooth. Check that it is on and disconnected "
                        "from the mobile app, then press the Play/Pause button (▶⏸) on the turntable to pair it."
                    )
                )
            self._connect_to(matches[0], timeout_s=15.0)

    def pump(self, duration_s: float) -> None:
        _pump(GLib.MainContext.default(), duration_s)

    def _send(self, frame: bytes) -> None:
        _retry_in_progress(lambda: self.client.write(frame))


def main(argv: list[str] | None = None) -> int:
    return run(argv, Session)


if __name__ == "__main__":
    sys.exit(main())
