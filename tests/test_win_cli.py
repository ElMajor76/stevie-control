"""Tests de la CLI Windows, de l'encodage de la console et des chemins, sans Bluetooth."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

os.environ["STEVIE_LANG"] = "fr"  # avant tout import de philips_stevie
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from test_win_reseau import setUpModule, tearDownModule  # noqa: E402, F401

from philips_stevie import cli_core, config, fota  # noqa: E402
from philips_stevie.config import ConfigStore, user_dirs  # noqa: E402
from philips_stevie.protocol import SOURCE_IDS, build_frame, parse_frame  # noqa: E402
from philips_stevie.win import ble, cli  # noqa: E402

MAC = "02:00:00:00:00:01"


def sys2(volume: int = 10, mute: int = 2) -> bytes:
    raw = bytearray(281)
    raw[26:28] = b"\x20\x00"
    raw[28], raw[30], raw[40], raw[42] = volume, mute, 6, 6
    raw[102:104] = SOURCE_IDS["PHONO"].to_bytes(4, "little")[:2]
    return build_frame(16, 3, 82, ext=bytes(raw[12:-1]))


class FakeClient:
    """Interface de StevieBleakClient ; l'horloge simulée livre les réponses."""

    def __init__(self) -> None:
        self.now = 0.0
        self.pending: list[tuple[float, object]] = []
        self.sent: list[bytes] = []
        self.macs: list = []
        self.closed = 0
        self.error: BaseException | None = None
        self.silent = self.power_cuts = False

    def __call__(self, on_packet=None, on_disconnect=None, on_write_error=None) -> FakeClient:
        self.on_packet, self.on_disconnect = on_packet, on_disconnect
        return self

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        due = [p for p in self.pending if p[0] <= self.now]
        self.pending = [p for p in self.pending if p[0] > self.now]
        for _when, item in due:
            if item is None:
                self.on_disconnect()
            else:
                self.on_packet(parse_frame(item))

    def connect_sync(self, last_mac=None, timeout_s=40.0):
        self.macs.append(last_mac)
        if self.error:
            raise self.error
        return "The Stevie-LE", MAC

    def write(self, frame: bytes) -> None:
        self.sent.append(frame)
        p = parse_frame(frame)
        if self.silent:
            return
        answer: object = build_frame(p.main, p.sub, p.cmd + 80, p.code_l, p.code_h, p.data_l, p.data_h)
        if (p.main, p.sub, p.cmd) == (16, 3, 2):
            answer = sys2()
        elif self.power_cuts and p.main == 9:
            answer = None
        self.pending.append((self.now + 0.1, answer))

    def close(self) -> None:
        self.closed += 1


class WinCliTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.path = Path(tmp.name) / "config.json"
        self.fake = FakeClient()
        for module, name, value in (
            (cli, "StevieBleakClient", self.fake), (cli, "time", self.fake), (cli_core, "time", self.fake),
            (config, "CONFIG_PATH", self.path),  # lu par ConfigStore() et saved_language()
        ):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def test_commands(self) -> None:
        for argv, expected in (
            (("vol", "12"), "Volume : 12\n"), (("vol", "+2"), "Volume : 12 / 32\n"),
            (("mute",), "Sourdine : activée\n"), (("eq", "clair"), "Style sonore : Clair\n"),
            (("preset", "apply", "rock"), "Profil appliqué : Rock\n"), (("sonic", "off"), "Mode Sonic : arrêté\n"),
            (("key", "next"), "Touche envoyée : NEXT\n"),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_cli(*argv), (0, expected, ""))
        self.assertEqual(self.fake.closed, 7)
        self.assertEqual(self.fake.macs[:2], [None, MAC])
        self.assertEqual(ConfigStore(self.path).last_name, "The Stevie-LE")

    def test_status_json(self) -> None:
        code, out, _err = self.run_cli("status", "--json")
        self.assertEqual((code, json.loads(out)["volume"], json.loads(out)["mac"]), (0, 10, MAC))

    def test_unconfirmed_and_power(self) -> None:
        self.fake.power_cuts = True
        self.assertEqual(self.run_cli("key", "power")[0], cli_core.EXIT_POWER_UNCONFIRMED)
        self.fake.silent = True
        code, _out, err = self.run_cli("vol", "12")
        self.assertEqual(code, 1)
        self.assertIn("non confirmée", err)

    def test_invalid_argument_does_not_connect(self) -> None:
        self.assertEqual(self.run_cli("vol", "33")[0], 1)
        self.assertEqual(self.fake.macs, [])

    def test_connection_errors_mention_the_app(self) -> None:
        for error in (ble.DeviceNotFoundError("Platine introuvable."), ble.ConnectFailedError("Impossible.")):
            self.fake.error = error
            code, out, err = self.run_cli("vol", "12")
            self.assertEqual((code, out), (1, ""))
            self.assertIn("Stevie Control est ouvert", err)
        self.fake.error = ble.BluetoothUnavailableError("Le Bluetooth est désactivé.")
        self.assertEqual(self.run_cli("vol", "12")[2], "Erreur : Le Bluetooth est désactivé.\n")
        self.fake.error = KeyboardInterrupt()
        self.assertEqual(self.run_cli("vol", "12")[0], 130)
        self.assertEqual(self.fake.closed, 4)

    def test_console_without_unicode(self) -> None:
        code = "from philips_stevie.win.cli import make_output_safe as m; m(); print('Sourdine activée ▶⏸')"
        for encoding in ("ascii", "cp850", "cp1252"):
            env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "PYTHONIOENCODING": encoding, "PYTHONUTF8": "0"}
            res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=30)
            self.assertEqual(res.returncode, 0, res.stderr)
            self.assertIn(b"Sourdine", res.stdout)

    def test_no_glib(self) -> None:
        code = ("import sys; sys.modules['gi'] = None; import philips_stevie.win.cli as c, philips_stevie.win.diag;"
                "sys.exit(c.main(['vol', '99']))")
        with tempfile.TemporaryDirectory() as tmp:
            env = {**os.environ, "PYTHONPATH": str(ROOT / "src"), "HOME": tmp,
                   **dict.fromkeys(("APPDATA", "LOCALAPPDATA", "XDG_CONFIG_HOME", "XDG_DATA_HOME"), tmp)}
            res = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, timeout=30)
        self.assertEqual(res.returncode, 1, res.stderr)
        self.assertIn(b"Volume invalide", res.stderr)


class PathTests(unittest.TestCase):
    def test_user_dirs(self) -> None:
        home = Path("maison")
        self.assertEqual(
            user_dirs("linux", {"APPDATA": "x"}, home),
            (home / ".config" / "philips-stevie", home / ".local" / "share" / "philips-stevie"),
        )
        self.assertEqual(
            user_dirs("linux", {"FLATPAK_ID": "x", "XDG_CONFIG_HOME": "c", "XDG_DATA_HOME": "d"}, home),
            (Path("c/philips-stevie"), Path("d/philips-stevie")),
        )
        self.assertEqual(
            user_dirs("win32", {"APPDATA": "roaming", "LOCALAPPDATA": "local"}, home),
            (Path("roaming/philips-stevie"), Path("local/philips-stevie")),
        )
        self.assertEqual(user_dirs("win32", {}, home)[0], home / "AppData" / "Roaming" / "philips-stevie")

    def test_defaults_for_this_system(self) -> None:
        self.assertEqual((config.CONFIG_PATH.name, config.CONFIG_PATH.parent), ("config.json", config.CONFIG_DIR))
        self.assertEqual(fota.FIRMWARE_CACHE_DIR, config.DATA_DIR / "firmware")
        self.assertEqual(fota.RESUME_STATE_PATH, config.DATA_DIR / "ota_resume.json")
        base = os.environ.get("APPDATA") if sys.platform == "win32" else (
            os.environ.get("XDG_CONFIG_HOME") or str(Path.home() / ".config"))
        self.assertEqual(config.CONFIG_DIR, Path(base) / "philips-stevie")


class ConfigFileTests(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = Path(tmp.name)
        self.path = self.dir / "sous-dossier" / "config.json"

    def test_new_file(self) -> None:
        store = ConfigStore(self.path)
        self.assertTrue(store.device_id.startswith("pc-windows-" if sys.platform == "win32" else "pc-linux-"))
        self.assertIn("Écoute de nuit", json.loads(self.path.read_text(encoding="utf-8"))["eq_presets"])
        self.assertEqual([p.name for p in self.path.parent.iterdir()], ["config.json"])

    def test_unknown_keys_and_existing_id_are_kept(self) -> None:
        self.path.parent.mkdir()
        data = {"device_id": "pc-linux-ancien", "eq_ab_backup": {"bands": [1]}, "futur": 3}
        self.path.write_text(json.dumps(data), encoding="utf-8-sig")
        ConfigStore(self.path).last_mac = MAC
        saved = json.loads(self.path.read_text(encoding="utf-8"))
        self.assertEqual({k: saved[k] for k in data}, data)
        self.assertEqual(saved["last_mac"], MAC)

    def test_failed_save_keeps_the_old_file(self) -> None:
        store = ConfigStore(self.path)
        before = self.path.read_bytes()
        with mock.patch.object(config.os, "replace", side_effect=PermissionError), \
                mock.patch.object(config, "time", mock.Mock()), self.assertRaises(PermissionError):
            store.last_mac = MAC
        self.assertEqual(self.path.read_bytes(), before)
        self.assertEqual(len(list(self.path.parent.iterdir())), 1)

    @unittest.skipUnless(sys.platform == "win32", "verrouillage propre à Windows")
    def test_file_briefly_open_elsewhere(self) -> None:
        import threading

        store = ConfigStore(self.path)
        handle = self.path.open("rb")
        threading.Timer(0.08, handle.close).start()
        start = time.monotonic()
        store.last_mac = MAC
        self.assertGreater(time.monotonic() - start, 0.04)
        self.assertEqual(ConfigStore(self.path).last_mac, MAC)

    @unittest.skipIf(sys.platform == "win32", "liens et droits POSIX")
    def test_symlink_and_mode_are_kept(self) -> None:
        ConfigStore(self.path)
        self.path.chmod(0o640)
        link = self.dir / "lien.json"
        link.symlink_to(self.path)
        ConfigStore(link).last_mac = MAC
        self.assertTrue(link.is_symlink())
        self.assertEqual(self.path.stat().st_mode & 0o777, 0o640)
        self.assertEqual(ConfigStore(self.path).last_mac, MAC)


if __name__ == "__main__":
    unittest.main()
