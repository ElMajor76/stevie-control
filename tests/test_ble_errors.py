"""Tests du formatage des erreurs Bluetooth en messages compréhensibles."""

from __future__ import annotations

import os
from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from philips_stevie import i18n  # noqa: E402
from philips_stevie.ble_errors import clean_dbus, format_ble_error  # noqa: E402


class _WithMessage(Exception):
    """Imite GLib.Error, dont le texte utile est dans l'attribut `message`."""

    def __init__(self, message: str) -> None:
        super().__init__("")
        self.message = message


class FormatBleErrorTests(unittest.TestCase):
    def setUp(self) -> None:
        # L'état gettext est global et d'autres modules de test activent le français ;
        # on force l'anglais (source) le temps de ces vérifications de texte, puis on restaure.
        self._saved_env = os.environ.get("STEVIE_LANG")
        self._saved_lang = i18n.current_language()
        os.environ["STEVIE_LANG"] = "en"
        i18n.setup("en")

    def tearDown(self) -> None:
        if self._saved_env is None:
            os.environ.pop("STEVIE_LANG", None)
        else:
            os.environ["STEVIE_LANG"] = self._saved_env
        i18n.setup(self._saved_lang)

    CASES = [
        ("GDBus.Error:org.bluez.Error.InProgress: In Progress (36)", "already in progress"),
        ("org.bluez.Error.AlreadyConnected: Already Connected", "already connected"),
        ("le-connection-abort-by-local", "may still be connected"),
        ("Connected=True ServicesResolved=False", "may still be connected"),
        ("Bluetooth connection lost while reading the Bluetooth LE services.", "Bluetooth error"),
        ("org.bluez.Error.NotAuthorized: rejected", "refused access"),
        ("org.freedesktop.DBus.Error.NoReply: Did not receive a reply", "did not answer in time"),
        ("Timed out while reading the services.", "did not answer in time"),
        ("No Bluetooth adapter (org.bluez.Adapter1) found.", "No Bluetooth adapter"),
        ("org.bluez.Error.Failed: Software caused connection abort", "may still be connected"),
        ("some unexpected failure", "Bluetooth error"),
    ]

    def test_mapping(self) -> None:
        for text, expected in self.CASES:
            with self.subTest(text=text):
                self.assertIn(expected, format_ble_error(RuntimeError(text)))

    def test_reads_message_attribute(self) -> None:
        # Le texte utile de GLib.Error est dans `message`, pas dans str(exc).
        exc = _WithMessage("GDBus.Error:org.bluez.Error.InProgress: In Progress (36)")
        self.assertIn("already in progress", format_ble_error(exc))

    def test_services_resolved_mentions_mobile_app(self) -> None:
        msg = format_ble_error(RuntimeError("le-connection-abort-by-local"))
        self.assertIn("Philips mobile app", msg)

    def test_clean_dbus(self) -> None:
        self.assertEqual(
            clean_dbus("GDBus.Error:org.bluez.Error.InProgress: In Progress (36)"),
            "In Progress (36)",
        )


if __name__ == "__main__":
    unittest.main()
