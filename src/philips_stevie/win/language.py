"""Langue de l'interface Windows : sens de lecture, polices et textes fournis par Qt et qfluentwidgets."""

from __future__ import annotations

from pathlib import Path

import PySide6
from PySide6.QtCore import QLibraryInfo, Qt, QTranslator
from PySide6.QtWidgets import QApplication
from qfluentwidgets import setFontFamilies

from ..i18n import N_, _, current_language, is_rtl

# Segoe UI couvre les alphabets latin, grec, cyrillique, arabe et hébreu. Pour les autres, choisir la
# police évite le repli de Qt, qui prendrait par exemple des formes chinoises pour du japonais.
SCRIPT_FONTS = {
    "hi": ["Nirmala UI"],
    "ja": ["Yu Gothic UI", "Meiryo UI"],
    "ko": ["Malgun Gothic"],
    "th": ["Leelawadee UI"],
    "zh_CN": ["Microsoft YaHei UI", "Microsoft YaHei"],
    "zh_TW": ["Microsoft JhengHei UI", "Microsoft JhengHei"],
}

# Menu contextuel des champs de saisie et des textes : la bibliothèque n'est traduite qu'en chinois.
MENU_CONTEXTS = ("EditMenu", "LabelContextMenu")
MENU_TEXTS = {
    "Cut": N_("Cut"),
    "Copy": N_("Copy"),
    "Paste": N_("Paste"),
    "Cancel": N_("Undo"),  # la bibliothèque appelle ainsi l'annulation de la saisie
    "Select all": N_("Select all"),
}


class MenuTranslator(QTranslator):
    """Traduit les menus contextuels de qfluentwidgets avec les textes de l'application."""

    def isEmpty(self) -> bool:
        return False

    def translate(self, context, source, _disambiguation=None, _n=-1):
        if context in MENU_CONTEXTS and source in MENU_TEXTS:
            return _(MENU_TEXTS[source])
        return None  # laisse la main aux autres traducteurs


def qt_translation(code: str) -> QTranslator | None:
    """Textes propres à Qt dans cette langue, si PySide6 les fournit."""
    folders = (
        QLibraryInfo.path(QLibraryInfo.LibraryPath.TranslationsPath),
        str(Path(PySide6.__file__).with_name("translations")),
    )
    for folder in folders:
        translator = QTranslator()
        if translator.load(f"qtbase_{code}", folder):
            return translator
    return None


def apply_language(app: QApplication) -> None:
    """À appeler après `i18n.setup()` et avant de créer la fenêtre."""
    code = current_language()
    for translator in (qt_translation(code), MenuTranslator()):
        if translator is not None:
            translator.setParent(app)  # Qt ne garde pas les traducteurs lui-même
            app.installTranslator(translator)
    app.setLayoutDirection(Qt.LayoutDirection.RightToLeft if is_rtl() else Qt.LayoutDirection.LeftToRight)
    setFontFamilies(["Segoe UI", *SCRIPT_FONTS.get(code, []), "Segoe UI Symbol"])


def ltr(text: object) -> str:
    """Nombre, adresse ou version : toujours lu de gauche à droite, même dans une phrase arabe."""
    return f"\u2066{text}\u2069" if is_rtl() else str(text)


def isolate(text: str) -> str:
    """Nom venu d'ailleurs, dont le sens de lecture ne doit pas bouleverser la phrase autour."""
    return f"\u2068{text}\u2069" if is_rtl() else text
