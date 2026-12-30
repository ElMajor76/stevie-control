"""Traductions (gettext), communes à Linux, Windows et la ligne de commande.

Les textes du code sont en anglais ; `po/<langue>.po` contient les traductions, compilées dans
`src/philips_stevie/locale` par `scripts/i18n.py`. Une langue absente donne donc l'anglais.
"""

from __future__ import annotations

import gettext
import locale
import os
from pathlib import Path
import sys

DOMAIN = "philips-stevie"
AUTO = "auto"
ENV_VAR = "STEVIE_LANG"  # prioritaire sur le réglage de l'application (essais, dépannage)

# Nom de chaque langue dans cette langue, dans l'ordre du menu.
LANGUAGES: dict[str, str] = {
    "en": "English",
    "id": "Bahasa Indonesia",
    "ca": "Català",
    "cs": "Čeština",
    "da": "Dansk",
    "de": "Deutsch",
    "et": "Eesti",
    "es": "Español",
    "fr": "Français",
    "hr": "Hrvatski",
    "it": "Italiano",
    "lv": "Latviešu",
    "lt": "Lietuvių",
    "hu": "Magyar",
    "nl": "Nederlands",
    "nb": "Norsk bokmål",
    "pl": "Polski",
    "pt": "Português",
    "pt_BR": "Português (Brasil)",
    "ro": "Română",
    "sk": "Slovenčina",
    "sl": "Slovenščina",
    "fi": "Suomi",
    "sv": "Svenska",
    "vi": "Tiếng Việt",
    "tr": "Türkçe",
    "el": "Ελληνικά",
    "bg": "Български",
    "ru": "Русский",
    "sr": "Српски",
    "uk": "Українська",
    "he": "עברית",
    "ar": "العربية",
    "hi": "हिन्दी",
    "th": "ไทย",
    "ko": "한국어",
    "ja": "日本語",
    "zh_CN": "简体中文",
    "zh_TW": "繁體中文",
}
RTL_LANGUAGES = frozenset({"ar", "he"})

_current = "en"
_translation: gettext.NullTranslations = gettext.NullTranslations()


def locale_dir() -> Path:
    bundled = getattr(sys, "_MEIPASS", None)
    return Path(bundled) / "locale" if bundled else Path(__file__).with_name("locale")


def match_language(tag: str) -> str | None:
    """Langue disponible la plus proche de « fr_CA.UTF-8 », « zh-Hant-HK », « no »…"""
    parts = tag.split(".")[0].split("@")[0].replace("-", "_").split("_")
    base = parts[0].lower()
    if base == "zh":
        rest = {p.lower() for p in parts[1:]}
        return "zh_TW" if rest & {"hant", "tw", "hk", "mo"} else "zh_CN"
    if base == "pt" and any(p.lower() == "br" for p in parts[1:]):
        return "pt_BR"
    base = {"no": "nb", "nn": "nb", "iw": "he", "in": "id"}.get(base, base)
    return base if base in LANGUAGES else None


def system_language() -> str:
    """Langue d'affichage du système, ou l'anglais si elle n'est pas disponible."""
    if sys.platform == "win32":
        import ctypes

        tags = [locale.windows_locale.get(ctypes.windll.kernel32.GetUserDefaultUILanguage(), "")]
    else:
        env = os.environ
        first = env.get("LC_ALL") or env.get("LC_MESSAGES") or env.get("LANG") or ""
        # Comme GNU gettext : LANGUAGE est ignoré avec la locale « C ».
        wanted = env.get("LANGUAGE", "").split(":") if first.split(".")[0] not in ("", "C", "POSIX") else []
        tags = [*wanted, first]
    for tag in tags:
        if tag.split(".")[0] in ("C", "POSIX"):  # textes d'origine demandés : ne pas chercher plus loin
            return "en"
        if tag and (found := match_language(tag)):
            return found
    return "en"


def setup(language: str = AUTO) -> str:
    """Active une langue (« auto » : celle du système) et renvoie son code."""
    global _current, _translation
    wanted = os.environ.get(ENV_VAR) or language or AUTO
    code = system_language() if wanted == AUTO else (match_language(wanted) or "en")
    _translation = gettext.translation(DOMAIN, locale_dir(), [code], fallback=True)
    if not isinstance(_translation, gettext.GNUTranslations):
        code = "en"  # catalogue absent : l'anglais, écrit de gauche à droite
    _current = code
    return code


def current_language() -> str:
    return _current


def is_rtl() -> bool:
    return _current in RTL_LANGUAGES


def keep_ltr(text: str) -> str:
    """Garde le « ™ » final à droite du nom de marque dans une interface de droite à gauche."""
    return f"{text}\u200e" if is_rtl() and text.endswith("™") else text


def _(message: str) -> str:
    """Traduit au moment de l'appel."""
    return _translation.gettext(message) if message else ""


def ngettext(singular: str, plural: str, n: int) -> str:
    return _translation.ngettext(singular, plural, n)


def pgettext(context: str, message: str) -> str:
    """Pour un même texte anglais dont le sens change selon l'endroit."""
    return _translation.pgettext(context, message)


def N_(message: str) -> str:
    """Marque une constante à traduire ; appeler `_()` sur sa valeur au moment de l'afficher."""
    return message


setup()
