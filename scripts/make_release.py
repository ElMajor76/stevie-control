#!/usr/bin/env python3
"""Crée l'archive des sources à publier : dist/stevie-control-<version>-source.tar.gz et son dossier.

    python3 scripts/make_release.py [--check | --draft]

    --check   contrôle les fichiers sans rien écrire
    --draft   accepte des traductions manquantes (essais)

Seuls les fichiers de la liste blanche sont pris. Rien n'est écrit si une adresse Bluetooth réelle,
un chemin personnel ou un autre motif sensible est trouvé. Des mots propres à votre machine peuvent
être ajoutés, un par ligne, dans scripts/release_private_words.txt (jamais publié).
"""
from __future__ import annotations

import argparse
import getpass
import gzip
import io
import os
from pathlib import Path
import re
import shutil
import socket
import sys
import tarfile
import time
import tomllib

ROOT = Path(__file__).resolve().parents[1]
PRIVATE_WORDS = ROOT / "scripts" / "release_private_words.txt"

REQUIRED = (
    "LICENSE", "THIRD-PARTY-NOTICES.md", "README.md", "README.fr.md",
    "CONTRIBUTING.md", "CONTRIBUTING.fr.md", "pyproject.toml",
    "setup.py", ".gitignore", "philips-stevie", "stevie-ctl",
    "docs/protocol.md", "docs/protocol.fr.md",
    "docs/firmware.md", "docs/firmware.fr.md",
    "docs/custom-firmware.md", "docs/custom-firmware.fr.md",
    "docs/alternative-icons/README.md", "docs/alternative-icons/README.fr.md",
    "assets/auracast-symbolic.svg", "assets/io.github.philips_stevie.Control.png",
    "scripts/i18n.py", "scripts/make_release.py", "scripts/collect_licenses.py",
    "scripts/patch_firmware.py", "scripts/spk_handler.s", "po/philips-stevie.pot",
)
PATTERNS = (
    "docs/alternative-icons/*.svg", "docs/alternative-icons/*.png", "docs/screenshots/*.png", ".github/ISSUE_TEMPLATE/*.md",
    "src/philips_stevie/**/*.py", "src/philips_stevie/locale/*/LC_MESSAGES/philips-stevie.mo",
    "tests/test_*.py", "po/*.po",
    "packaging/*.py", "packaging/*.spec", "packaging/*.txt", "packaging/linux/*.desktop", "packaging/linux/*.xml",
    "packaging/linux/*.spec", "packaging/linux/*.sh",
)
EXECUTABLE = {"philips-stevie", "stevie-ctl", "packaging/linux/build_packages.sh"}
FORBIDDEN_PARTS = {"reverse", "tools", "dist", "build", "__pycache__", "WINDOWS_HANDOFF.md"}
BINARY = {".png", ".mo"}

MAC = re.compile(r"(?<![0-9A-Za-z:_-])(?:[0-9A-Fa-f]{2}([:_-]))(?:[0-9A-Fa-f]{2}\1){4}[0-9A-Fa-f]{2}(?![0-9A-Za-z])")
DEV_PATH_MAC = re.compile(r"dev_((?:[0-9A-Fa-f]{2}_){5}[0-9A-Fa-f]{2})")
# Adresses d'exemple : 02:00:00:…, AA:BB:CC:…, suites évidentes ou octet répété.
EXAMPLE_MAC = re.compile(r"02:00:00:.*|AA:BB:CC:.*|11:22:33:44:55:66|00:11:22:33:44:55|(..)(:\1){5}")
ALLOWED = {
    "LL@li.org",  # équipe fictive de l'en-tête gettext
    "109105025+ElMajor76@users.noreply.github.com",  # adresse masquée de GitHub, champ Maintainer du .deb
}
SENSITIVE = {
    "chemin personnel": re.compile(r"/home/[A-Za-z0-9._]+|/Users/[A-Za-z0-9._]+|[A-Z]:\\+Users\\+[A-Za-z0-9._]+"),
    "adresse électronique": re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9-]+(?:\.[A-Za-z0-9-]+)*\.[A-Za-z]{2,}"),
    "clé ou jeton": re.compile(
        r"-----BEGIN [A-Z ]*PRIVATE KEY|\bgh[pousr]_[A-Za-z0-9]{20,}|\bAKIA[0-9A-Z]{16}\b"
        r"|\beyJ[A-Za-z0-9_-]{20,}\.|Bearer [A-Za-z0-9._-]{20,}"
    ),
    "machine virtuelle": re.compile(r"\bvirsh\b|qemu|libvirt", re.I),
    "code d'origine": re.compile(r"\bDEV_FEATURE_|\bjadx\b|\bPlayFi|\bBleApi\b|com\.tpvision|\w+\.java\b"),
    "dossier privé": re.compile(r"\breverse/"),
}
IGNORED_LINES = {(".gitignore", "reverse/")}  # règle qui empêche justement de publier ce dossier


def collect() -> tuple[list[str], list[str]]:
    missing = [name for name in REQUIRED if not (ROOT / name).is_file()]
    names = {name for name in REQUIRED if name not in missing}
    for pattern in PATTERNS:
        names.update(p.relative_to(ROOT).as_posix() for p in ROOT.glob(pattern) if p.is_file())
    problems = [f"fichier obligatoire absent : {name}" for name in missing]
    for name in sorted(names):
        path = ROOT / name
        if path.is_symlink() or not path.resolve().is_relative_to(ROOT):
            problems.append(f"{name} : lien hors du projet")
        if FORBIDDEN_PARTS & set(name.split("/")):
            problems.append(f"{name} : emplacement interdit")
    return sorted(names), problems


def private_words() -> list[str]:
    words = {getpass.getuser(), socket.gethostname().split(".")[0]} - {"root", "localhost", "fedora", "ubuntu", "debian"}
    if PRIVATE_WORDS.is_file():
        words.update(line.strip() for line in PRIVATE_WORDS.read_text(encoding="utf-8").splitlines())
    return sorted(w for w in words if len(w) >= 4)


def scan(name: str, data: bytes, words: list[str]) -> list[str]:
    """Motifs sensibles d'un fichier ; make_release.py contient les siens, seuls les mots privés y sont cherchés."""
    found = []
    text = data.decode("utf-8" if Path(name).suffix not in BINARY else "latin-1", "replace")
    for number, line in enumerate(text.splitlines(), 1):
        hits = [("mot privé", word) for word in words if word.lower() in line.lower()]
        if Path(name).suffix != ".png" and name != "scripts/make_release.py":
            macs = [m[0] for m in MAC.finditer(line)] + [m[1] for m in DEV_PATH_MAC.finditer(line)]
            hits += [
                ("adresse Bluetooth", mac) for mac in macs
                if not EXAMPLE_MAC.fullmatch(mac.upper().replace("_", ":").replace("-", ":"))
            ]
            hits += [(kind, m[0]) for kind, regex in SENSITIVE.items() for m in regex.finditer(line)
                     if m[0] not in ALLOWED and (name, line) not in IGNORED_LINES]
        found += [f"{name}:{number} : {kind} : {value}" for kind, value in hits]
    return found


def missing_translations(names: list[str]) -> list[str]:
    sys.path.insert(0, str(ROOT / "src"))
    sys.dont_write_bytecode = True
    from philips_stevie.i18n import LANGUAGES

    wanted = [f for code in LANGUAGES if code != "en"
              for f in (f"po/{code}.po", f"src/philips_stevie/locale/{code}/LC_MESSAGES/philips-stevie.mo")]
    return [f"traduction absente : {f}" for f in wanted if f not in names]


def main() -> int:
    parser = argparse.ArgumentParser(description="Crée l'archive des sources à publier.")
    parser.add_argument("--check", action="store_true", help="contrôler sans rien écrire")
    parser.add_argument("--draft", action="store_true", help="accepter des traductions manquantes")
    args = parser.parse_args()

    names, problems = collect()
    words = private_words()
    contents = {name: (ROOT / name).read_bytes() for name in names}
    for name, data in contents.items():
        problems += scan(name, data, words)
    translations = missing_translations(names)
    if args.draft:
        print("\n".join(translations))
    else:
        problems += translations
    if problems:
        print("\n".join(problems), file=sys.stderr)
        print(f"\nArchive refusée : {len(problems)} problème(s).", file=sys.stderr)
        return 1
    placeholders = [n for n, d in contents.items() if b"REPOSITORY_URL" in d and n != "scripts/make_release.py"]
    if placeholders:
        print(f"À compléter avant publication : REPOSITORY_URL dans {', '.join(placeholders)}")
    if args.check:
        print(f"{len(names)} fichiers contrôlés, rien n'a été écrit.")
        return 0

    version = tomllib.loads(contents["pyproject.toml"].decode())["project"]["version"]
    base = f"stevie-control-{version}-source"
    folder = ROOT / "dist" / base
    archive = ROOT / "dist" / f"{base}.tar.gz"
    if folder.exists():
        shutil.rmtree(folder)
    stamp = int(os.environ.get("SOURCE_DATE_EPOCH") or time.time())
    folder.mkdir(parents=True)
    # En-tête gzip sans nom ni heure de fabrication : même archive pour un même SOURCE_DATE_EPOCH.
    with (
        archive.open("wb") as fh,
        gzip.GzipFile(filename="", mode="wb", fileobj=fh, mtime=stamp) as gz,
        tarfile.open(fileobj=gz, mode="w") as tar,
    ):
        for name, data in contents.items():
            mode = 0o755 if name in EXECUTABLE else 0o644
            target = folder / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
            target.chmod(mode)
            # Ni nom d'utilisateur ni identifiant de cette machine dans l'archive.
            info = tarfile.TarInfo(f"{base}/{name}")
            info.size, info.mode, info.mtime = len(data), mode, stamp
            tar.addfile(info, io.BytesIO(data))
    print(f"{len(names)} fichiers : {archive.relative_to(ROOT)} ({archive.stat().st_size // 1024} Kio)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
