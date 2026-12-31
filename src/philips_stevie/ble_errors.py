"""Transforme une erreur Bluetooth/D-Bus brute en message compréhensible.

Module volontairement pur : aucune dépendance à un toolkit (GTK/GLib) ni à un OS, pour
garder la parité Linux/Windows et rester testable partout. Les appelants passent une
exception (``GLib.Error`` sous Linux, erreur Bleak/Qt sous Windows, ``RuntimeError``…) et
reçoivent une phrase déjà traduite via :func:`philips_stevie.i18n._`.
"""

from __future__ import annotations

import re

from .i18n import N_, _

# Message partagé par le cas « liaison inachevée » et le cas générique : il suggère qu'un
# autre appareil (l'app mobile Philips) tient peut-être encore la connexion.
# N_() marque les littéraux pour l'extraction ; _() les traduit au moment de l'affichage.
_ANOTHER_DEVICE_SETUP = N_(
    "Connected, but the turntable did not finish setting up. Another device — such as "
    "the Philips mobile app — may still be connected to it. Disconnect that device, then "
    "try again."
)
_GENERIC = N_(
    "Bluetooth error. Check that the turntable is on and that no other device — such as "
    "the Philips mobile app — is connected."
)

# (motifs recherchés, message anglais source i18n). Ordre du plus spécifique au plus général :
# la première famille dont un motif apparaît dans le texte de l'exception l'emporte.
_RULES: tuple[tuple[tuple[str, ...], str], ...] = (
    (
        ("inprogress", "operation already in progress"),
        N_("A Bluetooth operation is already in progress. Please wait a moment and try again."),
    ),
    (
        ("alreadyconnected", "already connected"),
        N_("The turntable is already connected."),
    ),
    (
        (
            "le-connection-abort-by-local",
            "software caused connection abort",
            "connectionabort",
            "servicesresolved",
            "services could not",
            "did not finish",
        ),
        _ANOTHER_DEVICE_SETUP,
    ),
    (
        ("notpermitted", "notauthorized", "not authorized", "authentication", "access denied", "rejected"),
        N_("The turntable refused access. Press Play/Pause on it to allow this computer, and check that no other device is connected."),
    ),
    (
        ("timeout", "timed out", "noreply", "did not receive a reply", "no reply"),
        N_("The turntable did not answer in time. Check that it is on and nearby."),
    ),
    (
        ("no bluetooth adapter", "adapter1", "no adapter", "powered off", "rfkill", "no powered adapter"),
        N_("No Bluetooth adapter is available. Check that Bluetooth is turned on."),
    ),
)


def _error_text(exc: BaseException) -> str:
    """Texte exploitable d'une exception, quel que soit son type."""
    message = getattr(exc, "message", None)
    return str(message) if message else str(exc)


def clean_dbus(text: str) -> str:
    """Retire le préfixe « GDBus.Error:org.bluez.Error.X: » d'un message D-Bus brut."""
    return re.sub(r"^(?:GDBus\.Error:)?(?:[\w.]+:\s*)?", "", text).strip()


def format_ble_error(exc: BaseException) -> str:
    """Renvoie un message humain traduit décrivant une erreur Bluetooth."""
    lowered = _error_text(exc).lower()
    for patterns, message in _RULES:
        if any(pattern in lowered for pattern in patterns):
            return _(message)
    return _(_GENERIC)
