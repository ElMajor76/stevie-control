"""Ligne de commande Windows : mêmes commandes que ``stevie-ctl`` sous Linux, avec bleak."""

from __future__ import annotations

from dataclasses import dataclass
import sys
import time

from ..cli_core import BaseSession, run
from ..config import ConfigStore
from ..i18n import N_, _
from .ble import ConnectFailedError, DeviceNotFoundError, StevieBleakClient

SHARED_LINK_HINT = N_(
    "If Stevie Control is open on this PC, close it or disconnect it there, then try again."
)


@dataclass(frozen=True)
class ConnectedDevice:
    """Platine connectée, telle que la CLI l'affiche et la mémorise."""

    address: str
    display_name: str


class Session(BaseSession):
    """Session bleak ; les événements arrivent du thread BLE."""

    def __init__(self, config: ConfigStore) -> None:
        super().__init__(config)
        self.client = StevieBleakClient(on_packet=self._on_packet, on_disconnect=self._on_disconnect)

    def _connect(self) -> None:
        try:
            name, mac = self.client.connect_sync(self.config.last_mac)
        except DeviceNotFoundError as exc:
            press = _("Press the Play/Pause button (▶⏸) on the turntable to pair it.")
            raise DeviceNotFoundError("\n".join((str(exc), press, _(SHARED_LINK_HINT)))) from exc
        except ConnectFailedError as exc:
            raise ConnectFailedError("\n".join((str(exc), _(SHARED_LINK_HINT)))) from exc
        self.dev = ConnectedDevice(mac, name)

    def _close(self) -> None:
        self.client.close()

    def _send(self, frame: bytes) -> None:
        self.client.write(frame)

    def pump(self, duration_s: float) -> None:
        time.sleep(duration_s)


def make_output_safe() -> None:
    """Remplace les caractères absents de l'encodage de la console (« ▶⏸ ») au lieu d'échouer."""
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is not None:
            reconfigure(errors="replace")


def main(argv: list[str] | None = None) -> int:
    make_output_safe()
    return run(argv, Session)


if __name__ == "__main__":
    sys.exit(main())
