#!/usr/bin/env python3
"""Réunit les licences des paquets Python installés, à fournir avec les programmes Windows.

    python scripts/collect_licenses.py [fichier_de_sortie]

À lancer avec le Python qui fabrique les .exe. Par défaut : dist/THIRD-PARTY-LICENSES.txt.
"""
from __future__ import annotations

import hashlib
import importlib.metadata as metadata
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
LICENSE_NAME = re.compile(r"(licen[cs]e|copying|notice|authors)[^/]*$", re.I)
LICENSE_DIR = re.compile(r"(^|/)licen[cs]es/", re.I)
# Empreintes des textes officiels de gnu.org (voir text_digest). Des paquets comme PySide6 et shiboken6
# déclarent ces licences sans en fournir le texte : il est repris d'un autre composant.
GNU_TEXTS = {
    "LGPL-3.0": "8c07513caccd4e5c02f2b1a06311f355e9b0cff3efba3130a83c3e5a8f1c1556",
    "GPL-3.0": "f34c89ea25d468726caa3180e2876fd2f5f6df03a49280f4d4b148463341ff43",
}


def text_digest(text: str) -> str:
    """Empreinte sans la mise en page ni les adresses web, qui varient d'une copie officielle à l'autre."""
    return hashlib.sha256(" ".join(re.sub(r"https?://\S+", "", text).split()).encode()).hexdigest()


def license_files(dist: metadata.Distribution) -> list[Path]:
    """Fichiers de licence d'un paquet : déclarés (License-File), au nom connu ou rangés dans « licenses/ »."""
    declared = set(dist.metadata.get_all("License-File") or [])
    found = []
    for file in dist.files or []:
        name = file.as_posix()
        folder, _sep, inner = name.partition("/")
        known = LICENSE_NAME.search(name) or LICENSE_DIR.search(name)
        if not known and not (folder.endswith(".dist-info") and inner in declared):
            continue
        path = Path(dist.locate_file(file))
        # La licence commerciale de Qt est une autre offre, qui ne concerne pas ce programme.
        if file.suffix not in (".py", ".pyc") and "Commercial" not in file.name and path.is_file():
            found.append(path)
    return found


def gnu_licenses(declared: str) -> list[str]:
    """Licences de GNU_TEXTS citées par une licence déclarée (« LGPL-3.0-only OR … »)."""
    return [name for name in GNU_TEXTS if re.search(rf"\b{re.escape(name)}\b", declared)]


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "THIRD-PARTY-LICENSES.txt"
    sections = []
    # Textes disponibles, avec leur provenance.
    available = [("the LICENSE file of Stevie Control", (ROOT / "LICENSE").read_text("utf-8"))]
    wanted: dict[str, list[str]] = {}
    python = Path(sys.base_prefix) / "LICENSE.txt"
    if python.is_file():
        sections.append((f"Python {sys.version.split()[0]}", python.read_text("utf-8", "replace")))
    else:
        print(f"Attention : licence de Python introuvable ({python}).", file=sys.stderr)
    for dist in sorted(metadata.distributions(), key=lambda d: d.metadata["Name"].lower()):
        title = f"{dist.metadata['Name']} {dist.version}"
        texts = [path.read_text("utf-8", "replace") for path in license_files(dist)]
        available += [(f"the package {title}", text) for text in texts]
        if not texts:
            declared = dist.metadata.get("License-Expression") or dist.metadata.get("License") or "?"
            note = f"No license file in the package. Declared license: {declared}"
            names = gnu_licenses(declared)
            if names:
                note += f"\nFull text at the end of this file: {', '.join(names)}"
            for name in names:
                wanted.setdefault(name, []).append(title)
            texts = [note]
        sections.append((title, "\n\n".join(texts)))
    components = len(sections)
    missing = []
    for name, digest in GNU_TEXTS.items():
        if name not in wanted:
            continue
        source, text = next(((s, t) for s, t in available if text_digest(t) == digest), (None, None))
        if text is None:
            missing.append(name)
            continue
        note = f"Declared, without its text, by: {', '.join(wanted[name])}\nThis copy comes from {source}."
        sections.append((f"Full text of {name}", f"{note}\n\n{text}"))
    if missing:
        print(f"Texte de licence introuvable : {', '.join(missing)}. Fichier non créé.", file=sys.stderr)
        return 1
    out.parent.mkdir(parents=True, exist_ok=True)
    line = "=" * 78
    out.write_text("\n\n".join(f"{line}\n{t}\n{line}\n\n{b.strip()}" for t, b in sections) + "\n", encoding="utf-8")
    print(f"{components} composants : {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
