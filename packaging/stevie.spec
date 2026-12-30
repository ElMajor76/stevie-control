"""Recette PyInstaller des deux programmes Windows ; lancée par build_windows.py."""
import os
from pathlib import Path
import re
import tomllib

from PyInstaller.utils.hooks import collect_submodules
from PyInstaller.utils.win32.versioninfo import (
    FixedFileInfo, StringFileInfo, StringStruct, StringTable, VarFileInfo, VarStruct, VSVersionInfo,
)

ROOT = Path(SPECPATH).parent
ICON = os.environ.get("STEVIE_ICON")  # absent : icône par défaut de PyInstaller
PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))["project"]
LOCALE = ROOT / "src" / "philips_stevie" / "locale"

# Modules que l'application n'utilise pas.
UNUSED = ["gi", "tkinter", "PIL", "win32evtlog", "win32evtlogutil"] + [
    f"PySide6.Qt{name}" for name in ("Pdf", "PdfWidgets", "Qml", "Quick", "QuickWidgets", "VirtualKeyboard", "OpenGL",
                                     "OpenGLWidgets", "WebEngineCore", "WebEngineWidgets", "Multimedia")
]
# Bibliothèques que PyInstaller ajoute à cause de greffons de Qt : lecture de PDF comme image, clavier virtuel de
# Qt (celui de Windows reste disponible), et rendu OpenGL logiciel, dont les Widgets n'ont pas besoin.
UNUSED_FILES = re.compile(
    r"(^|[\\/])(Qt6(Pdf|Qml|Quick|VirtualKeyboard|OpenGL)[^\\/]*\.dll|qpdf\.dll|qtvirtualkeyboardplugin\.dll"
    r"|opengl32sw\.dll)$|[\\/]PySide6[\\/]qml[\\/]", re.I)
# Parmi les textes fournis avec Qt, seuls ceux de qtbase servent, et seulement dans nos langues.
QT_TEXTS = re.compile(r"[\\/]translations[\\/](?P<name>[^\\/]+)\.qm$", re.I)
KEPT_TEXTS = {f"qtbase_{folder.name}" for folder in LOCALE.iterdir()} | {"qtbase_en"}


def version_info(name: str, description: str) -> VSVersionInfo:
    version = PROJECT["version"]
    numbers = (*(int(n) for n in re.findall(r"\d+", version)[:4]), 0, 0, 0, 0)[:4]
    texts = {
        "CompanyName": "Stevie Control contributors",
        "FileDescription": description,
        "FileVersion": version,
        "InternalName": name,
        "LegalCopyright": "Stevie Control contributors, GPL-3.0-or-later. Third-party artwork: see THIRD-PARTY-NOTICES.md",
        "Comments": "Unofficial app, not affiliated with or endorsed by Philips",
        "OriginalFilename": f"{name}.exe",
        "ProductName": "Stevie Control",
        "ProductVersion": version,
    }
    return VSVersionInfo(
        ffi=FixedFileInfo(filevers=numbers, prodvers=numbers),
        kids=[
            StringFileInfo([StringTable("040904B0", [StringStruct(k, v) for k, v in texts.items()])]),
            VarFileInfo([VarStruct("Translation", [0x0409, 1200])]),
        ],
    )


def wanted(entry) -> bool:
    target = entry[0]
    text = QT_TEXTS.search(target)
    return not UNUSED_FILES.search(target) and (text is None or text["name"] in KEPT_TEXTS)


def program(name: str, script: str, description: str, console: bool, data=(), excludes=()) -> None:
    analysis = Analysis(
        [str(ROOT / "packaging" / script)],
        pathex=[str(ROOT / "src")],
        datas=[
            (str(LOCALE), "locale"),
            (str(ROOT / "LICENSE"), "."),
            (str(ROOT / "THIRD-PARTY-NOTICES.md"), "."),
            *data,
        ],
        hiddenimports=collect_submodules("winrt"),
        excludes=[*UNUSED, *excludes],
    )
    removed = sorted({Path(e[0]).name for e in (*analysis.binaries, *analysis.datas) if not wanted(e)})
    print(f"{name} : fichiers écartés : {', '.join(removed) or 'aucun'}")
    EXE(
        PYZ(analysis.pure),
        analysis.scripts,
        [e for e in analysis.binaries if wanted(e)],
        [e for e in analysis.datas if wanted(e)],
        name=name,
        console=console,
        icon=ICON,
        version=version_info(name, description),
        upx=False,
    )


program(
    "StevieControl", "app_entry.py", "Stevie Control (unofficial app)", console=False,
    data=[(str(ROOT / "assets"), "assets"), *([(ICON, "assets")] if ICON else [])],
)
program(
    "stevie-ctl", "cli_entry.py", "Stevie Control command line (unofficial app)", console=True,
    excludes=["PySide6", "shiboken6", "qfluentwidgets"],
)
