"""Fabrique StevieControl.exe et stevie-ctl.exe (à lancer sous Windows).

    python packaging/build_windows.py [dossier_de_sortie]

Le dossier de sortie (dist par défaut) reçoit aussi la licence, les avis et les licences des composants.
"""
from __future__ import annotations

import os
from pathlib import Path
import shutil
import subprocess
import sys

import PyInstaller.__main__
from PIL import Image

ROOT = Path(__file__).resolve().parents[1]
OUT = Path(sys.argv[1]).resolve() if len(sys.argv) > 1 else ROOT / "dist"
WORK = OUT / "_build"
SIZES = [(n, n) for n in (16, 24, 32, 48, 64, 128, 256)]


def main() -> None:
    WORK.mkdir(parents=True, exist_ok=True)
    icon = WORK / "icon.ico"
    with Image.open(ROOT / "assets" / "io.github.philips_stevie.Control.png") as image:
        image.convert("RGBA").save(icon, sizes=SIZES)
    os.environ["STEVIE_ICON"] = str(icon)
    PyInstaller.__main__.run([
        "--noconfirm", "--clean", f"--distpath={OUT}", f"--workpath={WORK}",
        str(ROOT / "packaging" / "stevie.spec"),
    ])
    for name in ("LICENSE", "THIRD-PARTY-NOTICES.md"):
        shutil.copy2(ROOT / name, OUT / name)
    subprocess.run(
        [sys.executable, str(ROOT / "scripts" / "collect_licenses.py"), str(OUT / "THIRD-PARTY-LICENSES.txt")],
        check=True,
    )


if __name__ == "__main__":
    main()
