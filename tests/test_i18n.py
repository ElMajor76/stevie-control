"""Tests des traductions : choix de la langue, catalogues complets et textes du code."""

from __future__ import annotations

import ast
import ctypes
import gettext
import importlib.util
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import tomllib
import unittest
from unittest import mock
from xml.etree import ElementTree

ROOT = Path(__file__).resolve().parents[1]
SRC = ROOT / "src" / "philips_stevie"
os.environ["STEVIE_LANG"] = "fr"  # avant tout import de philips_stevie
sys.path.insert(0, str(ROOT / "src"))

import philips_stevie  # noqa: E402
from philips_stevie import cli_core, config, fota, i18n, protocol  # noqa: E402

LOCALE_VARS = ("LC_ALL", "LC_MESSAGES", "LANG", "LANGUAGE", "STEVIE_LANG")
METAINFO = ROOT / "packaging" / "linux" / "io.github.philips_stevie.Control.metainfo.xml"
OTHERS = [code for code in i18n.LANGUAGES if code != "en"]


class LanguageTestCase(unittest.TestCase):
    """Environnement sans langue imposée, rétabli après chaque test."""

    def setUp(self) -> None:
        clean = {k: v for k, v in os.environ.items() if k not in LOCALE_VARS}
        self.addCleanup(i18n.setup)  # exécuté après le retour de l'environnement d'origine
        patcher = mock.patch.dict(os.environ, clean, clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)


class DetectionTests(LanguageTestCase):
    def detect(self, **env: str) -> str:
        with mock.patch.object(sys, "platform", "linux"), mock.patch.dict(os.environ, env):
            return i18n.system_language()

    def test_linux(self) -> None:
        for env, expected in (
            ({}, "en"),
            ({"LANG": "C.UTF-8", "LANGUAGE": "fr"}, "en"),
            ({"LANG": "fr_CA.UTF-8"}, "fr"),
            ({"LANG": "de_DE.UTF-8", "LC_MESSAGES": "it_IT.UTF-8"}, "it"),
            ({"LANG": "de_DE.UTF-8", "LC_ALL": "es_ES.UTF-8"}, "es"),
            ({"LANG": "fr_FR.UTF-8", "LANGUAGE": "eo:sv:fr"}, "sv"),
            ({"LANG": "eo_XX.UTF-8"}, "en"),
            ({"LANG": "fr_FR.UTF-8", "LANGUAGE": "C"}, "en"),
            ({"LANG": "fr_FR.UTF-8", "LANGUAGE": "eo:POSIX:de"}, "en"),
            ({"LANG": "fr_FR.UTF-8", "LANGUAGE": "de:C"}, "de"),
        ):
            with self.subTest(env):
                self.assertEqual(self.detect(**env), expected)

    def test_windows(self) -> None:
        for lcid, expected in ((0x040C, "fr"), (0x0C0C, "fr"), (0x0416, "pt_BR"), (0x0816, "pt"), (0x0414, "nb"),
                               (0x0804, "zh_CN"), (0x0404, "zh_TW"), (0x0409, "en"), (0xFFFF, "en")):
            windll = mock.Mock()
            windll.kernel32.GetUserDefaultUILanguage.return_value = lcid
            with self.subTest(hex(lcid)), mock.patch.object(sys, "platform", "win32"), \
                    mock.patch.object(ctypes, "windll", windll, create=True):
                self.assertEqual(i18n.system_language(), expected)

    def test_closest_language(self) -> None:
        for tag, expected in (
            ("zh-Hant-HK", "zh_TW"), ("zh_TW.UTF-8", "zh_TW"), ("zh_HK", "zh_TW"), ("zh-Hans-CN", "zh_CN"), ("zh", "zh_CN"),
            ("pt_BR", "pt_BR"), ("pt-br", "pt_BR"), ("pt_PT", "pt"), ("pt", "pt"),
            ("no", "nb"), ("nn_NO", "nb"), ("nb-NO", "nb"), ("iw", "he"), ("sr@latin", "sr"), ("eo", None), ("", None),
        ):
            with self.subTest(tag):
                self.assertEqual(i18n.match_language(tag), expected)

    def test_setup(self) -> None:
        self.assertEqual(i18n.setup("fr"), "fr")
        self.assertEqual(i18n.setup("xx"), "en")
        with mock.patch.object(i18n, "system_language", return_value="ar"):
            self.assertEqual((i18n.setup("auto"), i18n.is_rtl()), ("ar", True))
        os.environ["STEVIE_LANG"] = "ja"
        self.assertEqual((i18n.setup("fr"), i18n.current_language(), i18n.is_rtl()), ("ja", "ja", False))


class TranslationTests(LanguageTestCase):
    def test_english_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as empty, mock.patch.object(i18n, "locale_dir", return_value=Path(empty)):
            i18n.setup("de")
            self.assertEqual(i18n._("Optical"), "Optical")
            self.assertEqual(i18n.ngettext("one", "many", 2), "many")
            # Sans catalogue, l'anglais affiché ne doit pas passer de droite à gauche.
            self.assertEqual((i18n.setup("ar"), i18n.current_language(), i18n.is_rtl()), ("en", "en", False))
        i18n.setup("fr")
        self.assertEqual(i18n._("No such text"), "No such text")
        self.assertEqual(i18n._(""), "")  # et non l'en-tête du catalogue

    def test_french_singular(self) -> None:
        i18n.setup("fr")
        texts = [i18n.ngettext("Size: {size} byte", "Size: {size} bytes", n).format(size=n) for n in (1, 2)]
        self.assertEqual(texts, ["Taille : 1 octet", "Taille : 2 octets"])

    def test_marked_constants_follow_the_language(self) -> None:
        texts = []
        for code in ("en", "fr", "en"):
            i18n.setup(code)
            texts.append((i18n._(protocol.SOURCE_LABELS["OPTICAL"]), i18n._(protocol.EQ_SIMPLE_PRESETS[0][2]),
                          i18n._(protocol.SONIC_TYPES[2][2])))
        self.assertEqual(texts, [("Optical", "Balanced", "Pink noise"), ("Optique", "Équilibré", "Bruit rose"),
                                 ("Optical", "Balanced", "Pink noise")])

    def test_trademark_sign_stays_after_the_name(self) -> None:
        for code, expected in (("he", "Auracast™\u200e"), ("ar", "Auracast™\u200e"), ("fr", "Auracast™")):
            i18n.setup(code)
            self.assertEqual(i18n.keep_ltr("Auracast™"), expected)
            self.assertEqual(i18n.keep_ltr("Bluetooth"), "Bluetooth")

    def test_every_language_loads(self) -> None:
        for code in OTHERS:
            with self.subTest(code):
                self.assertTrue(gettext.find(i18n.DOMAIN, i18n.locale_dir(), [code]), "catalogue absent")
                self.assertEqual(i18n.setup(code), code)
                # Phrase longue : une traduction identique à l'anglais serait un oubli.
                self.assertNotIn(i18n._(fota.FIRMWARE_WARNING), ("", fota.FIRMWARE_WARNING))
                for n in (0, 1, 2, 5, 21):
                    text = i18n.ngettext("{count} byte", "{count} bytes", n)
                    self.assertTrue(text.format(count=n))  # « {count} byte » est aussi correct en italien
                    if n >= 5:
                        self.assertIn(str(n), text.format(count=n))

    def test_command_line_is_the_same_in_every_language(self) -> None:
        argv = ["sonic", "mask", "--timer", "64", "--vol", "20"]
        i18n.setup("en")
        expected = cli_core.build_parser().parse_args(argv)
        for code in i18n.LANGUAGES:
            with self.subTest(code):
                i18n.setup(code)
                parser = cli_core.build_parser()
                self.assertEqual(parser.parse_args(argv), expected)
                self.assertIn("fw-check", parser.format_help())


class ConfigTests(LanguageTestCase):
    def setUp(self) -> None:
        super().setUp()
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.json"

    def test_language(self) -> None:
        store = config.ConfigStore(self.path)
        self.assertEqual((store.language, config.saved_language(self.path)), ("auto", "auto"))
        store.language = "pt_BR"
        self.assertEqual((config.ConfigStore(self.path).language, config.saved_language(self.path)), ("pt_BR", "pt_BR"))
        store.language = "klingon"
        self.assertEqual(store.language, "auto")

    def test_unknown_values_and_keys(self) -> None:
        for value in ("xx", 3, None, ["fr"]):
            self.path.write_text(json.dumps({"language": value, "futur": {"a": 1}}), encoding="utf-8")
            with self.subTest(value):
                self.assertEqual(config.saved_language(self.path), "auto")
                store = config.ConfigStore(self.path)
                self.assertEqual(store.language, "auto")
                store.language = "fr"
                self.assertEqual(json.loads(self.path.read_text(encoding="utf-8"))["futur"], {"a": 1})
        self.path.write_text("[]", encoding="utf-8")
        self.assertEqual(config.saved_language(self.path), "auto")

    def test_reading_the_language_creates_nothing(self) -> None:
        self.assertEqual(config.saved_language(self.path), "auto")
        self.assertFalse(self.path.exists())

    def test_default_presets(self) -> None:
        self.assertEqual(set(config.DEFAULT_EQ_PRESET_LABELS), set(config.DEFAULT_EQ_PRESETS))
        store = config.ConfigStore(self.path)
        i18n.setup("en")
        self.assertEqual(store.preset_label("Écoute de nuit"), "Night listening")
        self.assertEqual(store.preset_label("Mon profil"), "Mon profil")
        i18n.setup("fr")
        self.assertEqual([store.preset_label(key) for key in store.get_eq_presets()], list(config.DEFAULT_EQ_PRESETS))

    def test_saving_a_displayed_name_replaces_that_preset(self) -> None:
        store = config.ConfigStore(self.path)
        i18n.setup("en")
        self.assertEqual(store.save_eq_preset(" Night listening ", [1] * 7, 0, 0), "Écoute de nuit")
        self.assertEqual(set(store.get_eq_presets()), set(config.DEFAULT_EQ_PRESETS))
        self.assertEqual(store.get_eq_presets()["Écoute de nuit"]["bands"], [1] * 7)

    def test_same_name_saved_in_another_language_stays_distinct(self) -> None:
        store = config.ConfigStore(self.path)
        i18n.setup("fr")
        self.assertEqual(store.save_eq_preset("Night listening", [2] * 7, 0, 0), "Night listening")
        i18n.setup("en")
        labels = [store.preset_label(key) for key in store.get_eq_presets()]
        self.assertEqual(len(labels), len(set(labels)))
        self.assertEqual(store.save_eq_preset("Night listening", [3] * 7, 0, 0), "Night listening")
        self.assertEqual(store.get_eq_presets()["Écoute de nuit"], config.DEFAULT_EQ_PRESETS["Écoute de nuit"])


class VersionTests(unittest.TestCase):
    @unittest.skipUnless((ROOT / "pyproject.toml").exists(), "pyproject.toml absent")
    def test_same_version_everywhere(self) -> None:
        project = tomllib.loads((ROOT / "pyproject.toml").read_text(encoding="utf-8"))["project"]
        self.assertEqual(project["version"], philips_stevie.__version__)

    @unittest.skipUnless(METAINFO.exists(), "metainfo absent")
    def test_metainfo_announces_this_version_first(self) -> None:
        releases = ElementTree.parse(METAINFO).getroot().findall("releases/release")
        self.assertEqual(releases[0].get("version"), philips_stevie.__version__)


@unittest.skipUnless((ROOT / "po").is_dir() and (ROOT / "scripts" / "i18n.py").exists(), "sources des traductions absentes")
class CatalogTests(unittest.TestCase):
    def load_script(self):
        spec = importlib.util.spec_from_file_location("stevie_i18n_script", ROOT / "scripts" / "i18n.py")
        script = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(script)
        return script

    def test_same_text_in_two_contexts(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            po = Path(tmp) / "x.po"
            po.write_text('msgctxt "mute"\nmsgid "off"\nmsgstr "a"\n\nmsgctxt "Sonic mode"\nmsgid "off"\nmsgstr "b"\n\n'
                          'msgid "off"\nmsgstr "c"\n', encoding="utf-8")
            sources = [source for source, _t, _f in self.load_script().entries(po)]
        self.assertEqual(sources, ["mute\x04off", "Sonic mode\x04off", "off"])

    @unittest.skipUnless(shutil.which("xgettext"), "xgettext absent")
    def test_complete_with_the_same_variables(self) -> None:
        problems = self.load_script().check(OTHERS)
        self.assertFalse(problems, "\n".join([f"{len(problems)} problèmes", *problems[:30]]))

    @unittest.skipUnless(shutil.which("msgfmt"), "msgfmt absent")
    def test_compiled_files_are_up_to_date(self) -> None:
        def texts(path: Path) -> dict:
            with path.open("rb") as fh:
                return gettext.GNUTranslations(fh)._catalog

        with tempfile.TemporaryDirectory() as tmp:
            for po in sorted((ROOT / "po").glob("*.po")):
                with self.subTest(po.stem):
                    fresh = Path(tmp) / f"{po.stem}.mo"
                    subprocess.run(["msgfmt", "-o", fresh, po], check=True, capture_output=True)
                    built = i18n.locale_dir() / po.stem / "LC_MESSAGES" / f"{i18n.DOMAIN}.mo"
                    self.assertTrue(built.exists(), "fichier .mo absent")
                    self.assertTrue(texts(built) == texts(fresh), "lancer scripts/i18n.py compile")


FRENCH = re.compile(
    r"[àâçèéêëîïôùûœÀÂÇÈÉÊËÎÏÔÙÛŒ«»]|\b(?:les|des|une|est|pas|avec|dans|sur|aucune?|votre|cette|vous|du|"
    r"platine|sourdine|connexion|erreur|lecture|graves|aigus|mise|recherche|annuler|fermer|appliquer|octets?)\b",
    re.IGNORECASE,
)
# Valeurs volontairement en français : clés enregistrées et valeurs acceptées par la ligne de commande.
ALLOWED_FRENCH = {*config.DEFAULT_EQ_PRESETS, *cli_core.SOURCE_ALIASES, *cli_core.EQ_ALIASES, *cli_core.SONIC_ALIASES}
LOG_METHODS = {"debug", "info", "warning", "error", "exception", "critical"}
FUNCTIONS = (ast.FunctionDef, ast.AsyncFunctionDef, ast.Lambda)


def _is_log(node: ast.AST) -> bool:
    return (
        isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr in LOG_METHODS
        and isinstance(node.func.value, ast.Name) and node.func.value.id in ("logger", "logging", "log")
    )


def _calls_gettext(node: ast.AST) -> bool:
    return isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id in ("_", "ngettext", "pgettext")


class SourceTests(unittest.TestCase):
    """Contrôle statique de tout le paquet, interfaces comprises."""

    def setUp(self) -> None:
        self.trees = {
            path: ast.parse(path.read_text(encoding="utf-8")) for path in sorted(SRC.rglob("*.py")) if path.name != "i18n.py"
        }

    def assert_none(self, found: list[tuple[Path, ast.AST, str]]) -> None:
        found.sort(key=lambda f: (str(f[0]), f[1].lineno))
        self.assertFalse(found, "\n" + "\n".join(f"{p.relative_to(ROOT)}:{n.lineno} {text}" for p, n, text in found))

    def test_no_french_text_left(self) -> None:
        found = []
        for path, tree in self.trees.items():
            stack: list[ast.AST] = [tree]
            while stack:
                node = stack.pop()
                if _is_log(node) or (isinstance(node, ast.Expr) and isinstance(node.value, ast.Constant)):
                    continue  # journal, docstring
                if isinstance(node, ast.Constant) and isinstance(node.value, str):
                    if FRENCH.search(node.value) and node.value not in ALLOWED_FRENCH:
                        found.append((path, node, repr(node.value[:90])))
                stack.extend(ast.iter_child_nodes(node))
        self.assert_none(found)

    def test_translated_when_called(self) -> None:
        """`_()` figerait la langue dans une constante, un corps de classe ou une valeur par défaut."""
        found = []

        def visit(path: Path, node: ast.AST) -> None:
            if _calls_gettext(node):
                found.append((path, node, "traduit à l'import"))
            if isinstance(node, FUNCTIONS):
                return  # exécuté à l'appel ; valeurs par défaut vues plus bas
            for child in ast.iter_child_nodes(node):
                visit(path, child)

        for path, tree in self.trees.items():
            visit(path, tree)
            for node in ast.walk(tree):
                if isinstance(node, FUNCTIONS):
                    for default in [*node.args.defaults, *filter(None, node.args.kw_defaults)]:
                        found += [(path, n, "valeur par défaut traduite") for n in ast.walk(default) if _calls_gettext(n)]
        self.assert_none(found)

    def test_literal_texts_only(self) -> None:
        """Une f-string ou un `.format()` à l'intérieur de `_()` empêche de retrouver la traduction."""
        found = []
        for path, tree in self.trees.items():
            for node in filter(_calls_gettext, ast.walk(tree)):
                for arg in node.args:
                    if isinstance(arg, (ast.JoinedStr, ast.BinOp)) or (
                        isinstance(arg, ast.Call) and isinstance(arg.func, ast.Attribute) and arg.func.attr == "format"
                    ):
                        found.append((path, node, "texte construit avant la traduction"))
        self.assert_none(found)

    def test_underscore_is_not_shadowed(self) -> None:
        """Une variable locale « _ » masque la fonction de traduction dans toute la fonction."""
        found = []
        scopes = (*FUNCTIONS, ast.ListComp, ast.SetComp, ast.DictComp, ast.GeneratorExp)

        def own_nodes(func: ast.AST):
            stack = list(ast.iter_child_nodes(func))
            while stack:
                node = stack.pop()
                yield node
                if not isinstance(node, scopes):
                    stack.extend(ast.iter_child_nodes(node))

        for path, tree in self.trees.items():
            for func in ast.walk(tree):
                if not isinstance(func, FUNCTIONS):
                    continue
                args = func.args
                names = {a.arg for a in (*args.posonlyargs, *args.args, *args.kwonlyargs, args.vararg, args.kwarg) if a}
                names |= {n.id for n in own_nodes(func) if isinstance(n, ast.Name) and isinstance(n.ctx, ast.Store)}
                if "_" in names:
                    found += [(path, n, "« _ » est une variable ici") for n in ast.walk(func)
                              if isinstance(n, ast.Call) and isinstance(n.func, ast.Name) and n.func.id == "_"]
        self.assert_none(found)


if __name__ == "__main__":
    unittest.main()
