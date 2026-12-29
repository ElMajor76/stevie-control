#!/usr/bin/env python3
"""Réunit les licences des paquets Python installés, à fournir avec les programmes Windows.

    python scripts/collect_licenses.py [fichier_de_sortie]

À lancer avec le Python qui fabrique les .exe. Par défaut : dist/THIRD-PARTY-LICENSES.txt.
"""
from __future__ import annotations

import importlib.metadata as metadata
from pathlib import Path
import re
import sys

ROOT = Path(__file__).resolve().parents[1]
LICENSE_NAME = re.compile(r"(licen[cs]e|copying|notice|authors)[^/]*$", re.I)


def main() -> int:
    out = Path(sys.argv[1]) if len(sys.argv) > 1 else ROOT / "dist" / "THIRD-PARTY-LICENSES.txt"
    sections = []
    python = Path(sys.base_prefix) / "LICENSE.txt"
    if python.is_file():
        sections.append((f"Python {sys.version.split()[0]}", python.read_text("utf-8", "replace")))
    else:
        print(f"Attention : licence de Python introuvable ({python}).", file=sys.stderr)
    for dist in sorted(metadata.distributions(), key=lambda d: d.metadata["Name"].lower()):
        files = [f for f in dist.files or [] if LICENSE_NAME.search(f.as_posix()) and f.suffix not in (".py", ".pyc")]
        texts = [
            Path(dist.locate_file(f)).read_text("utf-8", "replace") for f in files if "Commercial" not in f.name
        ]
        if not texts:
            declared = dist.metadata.get("License-Expression") or dist.metadata.get("License") or "?"
            texts = [f"No license file in the package. Declared license: {declared}"]
        sections.append((f"{dist.metadata['Name']} {dist.version}", "\n\n".join(texts)))
    out.parent.mkdir(parents=True, exist_ok=True)
    line = "=" * 78
    out.write_text("\n\n".join(f"{line}\n{t}\n{line}\n\n{b.strip()}" for t, b in sections) + "\n", encoding="utf-8")
    print(f"{len(sections)} composants : {out}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
