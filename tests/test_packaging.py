"""Tests des commandes installées, de l'archive des sources, des licences et des paquets."""

from __future__ import annotations

import contextlib
import importlib.util
import io
import os
from pathlib import Path
import sys
import tarfile
import tempfile
import tomllib
import types
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from philips_stevie import entry  # noqa: E402

PROJECT = tomllib.loads((ROOT / "pyproject.toml").read_text("utf-8"))


def load_script(name: str) -> types.ModuleType:
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EntryPointTest(unittest.TestCase):
    def test_commands_start_the_interface_of_the_system(self) -> None:
        for platform, folder in (("linux", ""), ("win32", "win.")):
            for command, target in ((entry.app, "app"), (entry.ctl, "cli")):
                with self.subTest(platform=platform, target=target):
                    name = f"philips_stevie.{folder}{target}"
                    fake = mock.Mock(main=mock.Mock(return_value=7))
                    with mock.patch.dict(sys.modules, {name: fake}), mock.patch.object(sys, "platform", platform):
                        self.assertEqual(command(), 7)
                    fake.main.assert_called_once_with()

    def test_installed_commands(self) -> None:
        for table, command in (("scripts", "stevie-ctl"), ("gui-scripts", "philips-stevie")):
            module, _sep, function = PROJECT["project"][table][command].partition(":")
            self.assertEqual(module, entry.__name__)
            self.assertTrue(callable(getattr(entry, function)))


class DependencyTest(unittest.TestCase):
    def test_windows_versions_are_bounded_and_consistent(self) -> None:
        extra = PROJECT["project"]["optional-dependencies"]["windows"]
        for requirement in extra:
            self.assertRegex(requirement, r">=\d.*,<\d")
        lines = (ROOT / "packaging" / "requirements-windows.txt").read_text("utf-8").splitlines()
        self.assertEqual([line for line in lines if "<" in line], extra)


class DataFilesTest(unittest.TestCase):
    def data_files(self, platform: str) -> dict[str, list[str]]:
        setup = mock.Mock()
        source = (ROOT / "setup.py").read_text("utf-8")
        with mock.patch.dict(sys.modules, {"setuptools": mock.Mock(setup=setup)}), mock.patch.object(sys, "platform", platform):
            exec(compile(source, "setup.py", "exec"), {})
        return dict(setup.call_args.kwargs["data_files"])

    def test_desktop_files_are_installed_on_linux_only(self) -> None:
        if not (ROOT / "setup.py").is_file():
            self.skipTest("setup.py absent")
        windows, linux = self.data_files("win32"), self.data_files("linux")
        self.assertEqual(list(windows), ["share/philips-stevie/assets"])
        self.assertEqual(windows["share/philips-stevie/assets"], linux["share/philips-stevie/assets"])
        self.assertIn("share/applications", linux)
        self.assertIn("share/metainfo", linux)
        for files in linux.values():
            for name in files:
                self.assertTrue((ROOT / name).is_file(), name)
        self.assertNotIn("data-files", PROJECT["tool"]["setuptools"])  # l'emporterait sur setup.py


class WindowsRecipeTest(unittest.TestCase):
    """packaging/stevie.spec exécuté avec un PyInstaller simulé."""

    def programs(self, environ: dict[str, str]) -> dict[str, tuple[mock.Mock, list]]:
        fakes = {name: mock.MagicMock() for name in (
            "PyInstaller", "PyInstaller.utils", "PyInstaller.utils.hooks", "PyInstaller.utils.win32",
            "PyInstaller.utils.win32.versioninfo",
        )}
        analyses: list = []
        names: dict = {}

        def analysis(*_args, datas, **_kwargs) -> mock.Mock:
            analyses.append(datas)
            return mock.Mock(binaries=[], datas=[], pure=[], scripts=[])

        def exe(*_args, name, icon, **_kwargs) -> None:
            names[name] = (icon, analyses[-1])

        path = ROOT / "packaging" / "stevie.spec"
        scope = {"SPECPATH": str(path.parent), "Analysis": analysis, "EXE": exe, "PYZ": mock.Mock()}
        with mock.patch.dict(sys.modules, fakes), mock.patch.dict(os.environ, environ), \
                contextlib.redirect_stdout(io.StringIO()):
            if not environ:
                os.environ.pop("STEVIE_ICON", None)
            exec(compile(path.read_text("utf-8"), str(path), "exec"), scope)
        return names

    def test_icon_is_optional(self) -> None:
        for environ, icon in (({}, None), ({"STEVIE_ICON": "icone.ico"}, "icone.ico")):
            with self.subTest(icon=icon):
                programs = self.programs(environ)
                self.assertEqual(set(programs), {"StevieControl", "stevie-ctl"})
                used, datas = programs["StevieControl"]
                self.assertEqual(used, icon)
                self.assertNotIn(None, [source for source, _target in datas])
                self.assertEqual(("icone.ico", "assets") in datas, icon is not None)


class LinuxPackagesTest(unittest.TestCase):
    def setUp(self) -> None:
        self.script = (ROOT / "packaging" / "linux" / "build_packages.sh").read_text("utf-8")

    def test_debian_maintainer_has_an_address(self) -> None:
        self.assertRegex(self.script, r"(?m)^Maintainer: [^<>@]+ <[^<>@\s/]+@[A-Za-z0-9.-]+\.[a-z]+>$")

    def test_flatpak_name_has_the_architecture(self) -> None:
        self.assertIn("stevie-control-$VERSION-$(flatpak --default-arch).flatpak", self.script)

    def test_translations_are_compiled_before_the_copy(self) -> None:
        self.assertLess(self.script.index('i18n.py" compile'), self.script.index("-name '*.mo'"))


class LicenseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.licenses = load_script("collect_licenses")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.lgpl = "GNU LESSER, texte de test"
        self.gpl = (ROOT / "LICENSE").read_text("utf-8")

    def add_package(self, name: str, metadata: str, files: dict[str, str]) -> None:
        info = f"{name}-1.0.dist-info"
        files = {f"{info}/METADATA": f"Metadata-Version: 2.4\nName: {name}\nVersion: 1.0\n{metadata}", **files}
        for path, text in files.items():
            target = self.dir / path.replace("INFO", info)
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, "utf-8")
        record = "".join(f"{path.replace('INFO', info)},,\n" for path in files)
        (self.dir / info / "RECORD").write_text(record, "utf-8")

    def collect(self) -> tuple[int, str]:
        out = self.dir / "licences.txt"
        found = list(self.licenses.metadata.distributions(path=[str(self.dir)]))
        texts = {**self.licenses.GNU_TEXTS, "LGPL-3.0": self.licenses.text_digest(self.lgpl)}
        with mock.patch.object(self.licenses.metadata, "distributions", return_value=found), \
                mock.patch.object(self.licenses, "GNU_TEXTS", texts), \
                mock.patch.object(sys, "argv", ["collect_licenses.py", str(out)]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = self.licenses.main()
        return code, out.read_text("utf-8") if out.exists() else ""

    def test_declared_files_and_license_folders(self) -> None:
        self.add_package("a", "License-File: EULA.txt\n", {"INFO/EULA.txt": "texte déclaré"})
        self.add_package("b", "", {
            "INFO/licenses/LGPL-3.0-only.txt": "texte du dossier", "b/licences/MIT.txt": "texte anglais",
            "b/licenses/__init__.py": "code = 1",
        })
        code, text = self.collect()
        self.assertEqual(code, 0)
        for expected in ("texte déclaré", "texte du dossier", "texte anglais"):
            self.assertIn(expected, text)
        self.assertNotIn("code = 1", text)

    def test_missing_gnu_texts_are_added_with_their_source(self) -> None:
        self.add_package("qt", "License-Expression: LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only\n"
                               "License-File: LicenseRef-Qt-Commercial.txt\n",
                         {"INFO/licenses/LicenseRef-Qt-Commercial.txt": "offre commerciale"})
        self.assertEqual(self.collect(), (1, ""))  # aucun composant ne fournit la LGPL
        self.add_package("cadre", "", {"INFO/LICENSE": self.lgpl})
        code, text = self.collect()
        self.assertEqual(code, 0)
        self.assertNotIn("offre commerciale", text)
        self.assertIn("Declared license: LGPL-3.0-only OR GPL-2.0-only OR GPL-3.0-only\n"
                      "Full text at the end of this file: LGPL-3.0, GPL-3.0", text)
        lgpl = text.partition("Full text of LGPL-3.0\n")[2]
        self.assertIn("by: qt 1.0\nThis copy comes from the package cadre 1.0.\n\n" + self.lgpl, lgpl)
        self.assertIn("the LICENSE file of Stevie Control.\n\n" + self.gpl.rstrip(), text)

    def test_project_license_is_the_official_text(self) -> None:
        self.assertEqual(self.licenses.text_digest(self.gpl), self.licenses.GNU_TEXTS["GPL-3.0"])


class ReleaseTest(unittest.TestCase):
    def setUp(self) -> None:
        self.release = load_script("make_release")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)

    def build(self, stamp: str = "1700000000", content: str = "texte") -> tuple[int, bytes]:
        (self.dir / "pyproject.toml").write_text('[project]\nversion = "9.8.7"\n', "utf-8")
        (self.dir / "stevie-ctl").write_text(content, "utf-8")
        archive = self.dir / "dist" / "stevie-control-9.8.7-source.tar.gz"
        archive.unlink(missing_ok=True)
        with mock.patch.multiple(
            self.release, ROOT=self.dir, collect=lambda: (["pyproject.toml", "stevie-ctl"], []),
            private_words=lambda: [], missing_translations=lambda _names: [],
        ), mock.patch.dict(os.environ, {"SOURCE_DATE_EPOCH": stamp}), mock.patch.object(sys, "argv", ["make_release.py"]), \
                contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(io.StringIO()):
            code = self.release.main()
        return code, archive.read_bytes() if archive.exists() else b""

    def test_archive_is_reproducible(self) -> None:
        with mock.patch("time.time", return_value=1.0):
            first = self.build()
        with mock.patch("time.time", return_value=2_000_000_000.0):
            self.assertEqual(self.build(), first)
        self.assertEqual(first[0], 0)
        self.assertEqual(first[1][3] & 0x08, 0)  # aucun nom de fichier dans l'en-tête gzip
        with tarfile.open(fileobj=io.BytesIO(first[1])) as tar:
            members = {m.name.partition("/")[2]: m for m in tar}
        self.assertEqual(set(members), {"pyproject.toml", "stevie-ctl"})
        self.assertEqual((members["stevie-ctl"].mode, members["stevie-ctl"].mtime), (0o755, 1700000000))
        self.assertEqual((members["stevie-ctl"].uid, members["stevie-ctl"].uname), (0, ""))

    def test_sensitive_content_stops_the_archive(self) -> None:
        self.assertEqual(self.build(content="/home/" + "quelqu.un/projet"), (1, b""))

    def scan(self, name: str, text: str) -> list[str]:
        return self.release.scan(name, text.encode(), [])

    def test_sensitive_patterns(self) -> None:
        private = "rev" + "erse/"
        for text in (f"voir {private}notes.json", "C0:11" + ":22:33:44:55", "quelqu.un" + "@exemple.fr", "/home/" + "moi/x"):
            with self.subTest(text=text):
                self.assertEqual(len(self.scan("docs/protocol.md", text)), 1)
        for text in ("02:00:00:00:00:01", "LL@li.org", "in rev" + "erse order"):
            self.assertEqual(self.scan("docs/protocol.md", text), [])

    def test_only_the_ignore_rule_may_name_the_private_folder(self) -> None:
        private = "rev" + "erse/"
        self.assertEqual(self.scan(".gitignore", f"dist/\n{private}\n"), [])
        self.assertEqual(len(self.scan(".gitignore", f"{private}notes.json\n")), 1)
        self.assertEqual(len(self.scan("README.md", f"{private}\n")), 1)

    def test_packaging_files_pass_the_scan(self) -> None:
        for name in ("packaging/linux/build_packages.sh", "tests/test_packaging.py"):
            self.assertEqual(self.scan(name, (ROOT / name).read_text("utf-8")), [])


if __name__ == "__main__":
    unittest.main()
