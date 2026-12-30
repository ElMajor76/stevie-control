#!/usr/bin/env python3
"""Gestion des traductions (demande les outils GNU gettext).

    python3 scripts/i18n.py extract            met à jour po/philips-stevie.pot
    python3 scripts/i18n.py update [langue…]   extrait puis met à jour ou crée les fichiers .po
    python3 scripts/i18n.py compile            crée les fichiers .mo utilisés par l'application
    python3 scripts/i18n.py check [langue…]    signale textes manquants, douteux et variables erronées
"""
from __future__ import annotations

from pathlib import Path
import re
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src"
PO = ROOT / "po"
POT = PO / "philips-stevie.pot"
sys.path.insert(0, str(SRC))
from philips_stevie.i18n import DOMAIN, LANGUAGES  # noqa: E402

PLURALS = {
    **dict.fromkeys(("id", "ja", "ko", "th", "vi", "zh_CN", "zh_TW"), "nplurals=1; plural=0;"),
    **dict.fromkeys(("fr", "pt_BR", "hi"), "nplurals=2; plural=(n > 1);"),
    "lv": "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n != 0 ? 1 : 2);",
    "lt": "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n%10>=2 && (n%100<10 || n%100>=20) ? 1 : 2);",
    "pl": "nplurals=3; plural=(n==1 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2);",
    "ro": "nplurals=3; plural=(n==1 ? 0 : (n==0 || (n%100 > 0 && n%100 < 20)) ? 1 : 2);",
    **dict.fromkeys(("cs", "sk"), "nplurals=3; plural=(n==1) ? 0 : (n>=2 && n<=4) ? 1 : 2;"),
    "sl": "nplurals=4; plural=(n%100==1 ? 0 : n%100==2 ? 1 : n%100==3 || n%100==4 ? 2 : 3);",
    **dict.fromkeys(
        ("ru", "uk", "sr", "hr"),
        "nplurals=3; plural=(n%10==1 && n%100!=11 ? 0 : n%10>=2 && n%10<=4 && (n%100<10 || n%100>=20) ? 1 : 2);",
    ),
    "ar": "nplurals=6; plural=(n==0 ? 0 : n==1 ? 1 : n==2 ? 2 : n%100>=3 && n%100<=10 ? 3 : n%100>=11 ? 4 : 5);",
}


def run(*args: object) -> str:
    result = subprocess.run([str(a) for a in args], cwd=ROOT, capture_output=True, text=True)
    if result.returncode:
        sys.exit(result.stderr or f"échec : {args[0]}")
    return result.stdout


def extract(target: Path = POT) -> None:
    files = sorted(str(p.relative_to(ROOT)) for p in SRC.rglob("*.py") if p.name != "i18n.py")
    run(
        "xgettext", "--language=Python", "--from-code=UTF-8", "--keyword=N_", "--keyword=pgettext:1c,2",
        "--add-comments=TRANSLATORS", "--package-name=philips-stevie", "--no-wrap", "--sort-by-file",
        "--add-location=file", "-o", target, *files,
    )
    text = target.read_text(encoding="utf-8").replace("charset=CHARSET", "charset=UTF-8")
    target.write_text(re.sub(r'"POT-Creation-Date:.*\n', "", text), encoding="utf-8")


def update(codes: list[str]) -> None:
    extract()
    for code in codes:
        po = PO / f"{code}.po"
        if po.exists():
            run("msgmerge", "--quiet", "--update", "--backup=none", "--no-wrap", "--previous", po, POT)
            continue
        text = POT.read_text(encoding="utf-8")
        header = text[: text.index("\n\n", text.index('msgid ""')) + 2]
        header = re.sub(r"^#.*\n", "", header, flags=re.M)
        header = re.sub(r'"(Last-Translator|Language-Team|PO-Revision-Date|Report-Msgid-Bugs-To|Plural-Forms):.*\n', "", header)
        header = header.replace('"Language: \\n"', f'"Language: {code}\\n"')
        plural = PLURALS.get(code, "nplurals=2; plural=(n != 1);")
        header = header.rstrip("\n") + f'\n"Plural-Forms: {plural}\\n"\n\n'
        po.write_text(header, encoding="utf-8")
        run("msgmerge", "--quiet", "--update", "--backup=none", "--no-wrap", "--no-fuzzy-matching", po, POT)


def compile_all(out: Path = SRC / "philips_stevie" / "locale") -> None:
    for po in sorted(PO.glob("*.po")):
        mo = out / po.stem / "LC_MESSAGES" / f"{DOMAIN}.mo"
        mo.parent.mkdir(parents=True, exist_ok=True)
        run("msgfmt", "--check", "-o", mo, po)


def entries(po: Path) -> list[tuple[str, list[str], bool]]:
    """(contexte et texte anglais, traductions, douteux) pour chaque texte utilisé d'un fichier .po."""
    result = []
    for block in re.split(r"\n\s*\n", po.read_text(encoding="utf-8")):
        fields: list[list[str]] = []
        for line in block.splitlines():
            if m := re.match(r'(msgctxt|msgid|msgid_plural|msgstr(?:\[\d+\])?) "(.*)"$', line):
                fields.append([m[1], m[2]])
            elif fields and (m := re.match(r'"(.*)"$', line)):
                fields[-1][1] += m[1]
        source = "\n".join(v for k, v in fields if k.startswith("msgid"))
        if source:
            # Même séparateur que gettext : un texte anglais peut exister dans plusieurs contextes.
            source = "".join(f"{v}\x04" for k, v in fields if k == "msgctxt") + source
            result.append((source, [v for k, v in fields if k.startswith("msgstr")], ", fuzzy" in block))
    return result


def placeholders(text: str) -> set[str]:
    return set(re.findall(r"\{[^{}]*\}|%(?:\(\w+\))?[sd]", text))


def check(codes: list[str]) -> list[str]:
    problems = []
    with tempfile.TemporaryDirectory() as tmp:
        fresh = Path(tmp) / "fresh.pot"
        extract(fresh)
        wanted = {source for source, _t, _f in entries(fresh)}
    for code in codes:
        po = PO / f"{code}.po"
        if not po.exists():
            problems.append(f"{code} : fichier absent")
            continue
        found = entries(po)
        problems += [f"{code} : texte non repris : {s!r}" for s in sorted(wanted - {s for s, _t, _f in found})]
        for source, translations, fuzzy in found:
            if fuzzy or not translations or not all(translations):
                problems.append(f"{code} : non traduit ou douteux : {source!r}")
                continue
            expected = placeholders(source)
            for text in translations:
                got = placeholders(text)
                # Une forme plurielle peut se passer du nombre (« un appareil »).
                if got != expected and not (len(translations) > 1 and got < expected):
                    problems.append(f"{code} : variables {sorted(got)} au lieu de {sorted(expected)} : {source!r}")
                if source.count("\\n") != text.count("\\n") and "\n" not in source:
                    problems.append(f"{code} : retours à la ligne différents : {source!r}")
    return problems


def main() -> int:
    if len(sys.argv) < 2 or sys.argv[1] not in ("extract", "update", "compile", "check"):
        sys.exit(__doc__)
    command, codes = sys.argv[1], sys.argv[2:] or [c for c in LANGUAGES if c != "en"]
    if command == "extract":
        extract()
    elif command == "update":
        update(codes)
    elif command == "compile":
        compile_all()
    else:
        problems = check(codes)
        print("\n".join(problems) or "Traductions complètes.")
        return bool(problems)
    return 0


if __name__ == "__main__":
    sys.exit(main())
