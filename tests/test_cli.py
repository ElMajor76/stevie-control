"""Tests de stevie-ctl avec un client BLE, une horloge et une configuration simulés."""

from __future__ import annotations

import contextlib
import io
import json
import os
from pathlib import Path
import socket
import sys
import tempfile
import unittest
from unittest import mock

os.environ["STEVIE_LANG"] = "fr"  # avant tout import de philips_stevie
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

from philips_stevie import __version__, cli_core, config, fota, i18n  # noqa: E402
from philips_stevie.config import ConfigStore  # noqa: E402
try:
    from philips_stevie import ble_client, cli  # noqa: E402
    from philips_stevie.ble_client import DiscoveredDevice  # noqa: E402
except ImportError as exc:
    raise unittest.SkipTest(f"PyGObject absent : {exc}") from exc
from philips_stevie.protocol import REMOTE_KEYS, SOURCE_IDS, build_frame, parse_frame  # noqa: E402

IN_PROGRESS = "g-io-error-quark: GDBus.Error:org.bluez.Error.InProgress: In Progress (36)"
DEVICE = DiscoveredDevice("/dev/stevie", "AA:BB:CC:DD:EE:FF", "The Stevie-LE", "", None, [], False, True)


def setUpModule() -> None:
    """Toute connexion réelle, au réseau ou à BlueZ, est une erreur du test."""
    def refuse(*args, **_kwargs):
        raise AssertionError(f"Connexion réelle tentée pendant un test : {args}")

    for owner, name in ((socket.socket, "connect"), (socket, "getaddrinfo"), (ble_client, "_get_bus")):
        patcher = mock.patch.object(owner, name, refuse)
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


def sys_frame(cmd: int, size: int, fields: dict[int, bytes]) -> bytes:
    raw = bytearray(size)
    for offset, value in fields.items():
        raw[offset : offset + len(value)] = value
    return build_frame(16, 3, cmd, ext=bytes(raw[12:-1]))


def sys2(volume: int = 10, mute: int = 2, source: str | None = "PHONO") -> bytes:
    # source=None : ctrl_32 vaut 0, c'est-à-dire la veille (FUNC_IDLE).
    src = (SOURCE_IDS[source] if source else 0).to_bytes(4, "little")
    return sys_frame(82, 281, {
        18: b"\x9f\x10", 20: b"\x66\x66\x66\x06", 24: b"\x04\x10", 26: b"\x20\x00",
        28: bytes([volume, 0]), 30: bytes([mute, 0]), 40: b"\x06\x00", 42: b"\x06\x00",
        102: src[:2], 114: b"\x05\x00" + src[2:] + b"\x00\x00",
    })


def ack(frame: bytes) -> bytes:
    """ACK réel de la platine : cmd + 80 et mêmes paramètres que la commande."""
    p = parse_frame(frame)
    return build_frame(p.main, p.sub, p.cmd + 80, p.code_l, p.code_h, p.data_l, p.data_h)


class FakeTurntable:
    """Client simulé : `respond` associe une commande à une liste de (délai, trame)."""

    def __init__(self) -> None:
        self.now = 0.0
        self.pending: list[tuple[float, object]] = []
        self.sent: list[bytes] = []
        self.connects = 0
        self.timeouts: list[tuple[float, float | None]] = []
        self.connect_errors: list[Exception] = []
        self.write_errors: list[Exception] = []
        self.disconnects: list[bool] = []
        self.preexisting = False
        self.was_already_connected = False
        self.joined_program = False
        self.respond = self.default_response

    # Horloge
    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.now += seconds
        due = [p for p in self.pending if p[0] <= self.now]
        self.pending = [p for p in self.pending if p[0] > self.now]
        for _when, item in sorted(due, key=lambda p: p[0]):
            if item == "disconnect":
                self.on_disconnect()
            else:
                self.on_packet(parse_frame(item))

    # Interface de StevieBleClient
    def __call__(self, on_packet=None, on_raw=None, on_disconnect=None) -> FakeTurntable:
        self.on_packet, self.on_disconnect = on_packet, on_disconnect
        return self

    def connect(self, _path: str, timeout_s: float = 20.0, link_timeout_s: float | None = None) -> None:
        self.connects += 1
        self.timeouts.append((timeout_s, link_timeout_s))
        self.was_already_connected = self.preexisting
        if self.connect_errors:
            raise self.connect_errors.pop(0)

    def write(self, data: bytes) -> None:
        if self.write_errors:
            raise self.write_errors.pop(0)
        self.sent.append(data)
        for delay, item in self.respond(data):
            self.pending.append((self.now + delay, item))

    def disconnect(self, close_link: bool = True) -> None:
        self.disconnects.append(close_link)

    def disconnect_if_unused(self) -> None:
        self.disconnects.append(True)

    @staticmethod
    def default_response(frame: bytes) -> list[tuple[float, object]]:
        p = parse_frame(frame)
        if (p.main, p.sub) == (3, 3):
            return [(0.05, build_frame(3, 3, 88, 1))]
        if (p.main, p.sub, p.cmd) == (16, 3, 2):
            return [(0.1, sys2())]
        return [(0.1, ack(frame))] if p.cmd >= 17 else []

    def without(self, *keys: tuple[int, int, int], then=()) -> None:
        """Remplace la réponse aux commandes citées par `then`."""
        def respond(frame: bytes):
            p = parse_frame(frame)
            return list(then) if (p.main, p.sub, p.cmd) in keys else self.default_response(frame)

        self.respond = respond

    @property
    def set_frames(self) -> list[tuple[int, ...]]:
        """Commandes SET envoyées, hors accès initial."""
        return [tuple(f[4:11]) for f in self.sent if f[6] >= 17]


class CliTestCase(unittest.TestCase):
    def setUp(self) -> None:
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.config_path = Path(tmp.name) / "config.json"
        self.fake = FakeTurntable()
        self.scan = mock.Mock(return_value=[DEVICE])
        self.cached = mock.Mock(return_value=DEVICE)
        for module, name, value in (
            (cli, "StevieBleClient", self.fake),
            (cli, "time", self.fake),
            (cli_core, "time", self.fake),
            (cli, "scan_devices", self.scan),
            (cli, "find_cached_philips_device", self.cached),
            (cli_core, "ConfigStore", lambda: ConfigStore(self.config_path)),
            (config, "CONFIG_PATH", self.config_path),  # lu par saved_language()
        ):
            patcher = mock.patch.object(module, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)

    def run_cli(self, *argv: str) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = cli.main(list(argv))
        return code, out.getvalue(), err.getvalue()

    def assert_fails(self, *argv: str) -> str:
        code, out, err = self.run_cli(*argv)
        self.assertEqual((code, out), (1, ""), err)
        self.assertTrue(err.startswith("Erreur : "), err)
        return err


class ConfirmationTests(CliTestCase):
    def test_every_command_confirmed(self) -> None:
        for argv, expected in (
            (("vol", "12"), "Volume : 12\n"),
            (("vol", "+2"), "Volume : 12 / 32\n"),
            (("vol", "-3"), "Volume : 7 / 32\n"),
            (("vol", "+32"), "Volume : 32 / 32\n"),
            (("mute", "on"), "Sourdine : activée\n"),
            (("mute", "toggle"), "Sourdine : activée\n"),
            (("mute",), "Sourdine : activée\n"),
            (("eq", "perso"), "Style sonore : Personnalisé\n"),
            (("preset", "apply", "vinyle"), "Profil appliqué : Vinyle\n"),
            (("sonic", "relax", "--timer", "2", "--vol", "40"), "Mode Sonic : relax activé\n"),
            (("sonic", "mask", "--timer", "256"), "Mode Sonic : mask activé\n"),
            (("sonic", "off"), "Mode Sonic : arrêté\n"),
            (("key", "mute"), "Touche envoyée : MUTE\n"),
            (("key", "power"), "Touche envoyée : POWER\n"),
        ):
            with self.subTest(argv=argv):
                self.assertEqual(self.run_cli(*argv), (0, expected, ""))

    def test_missing_confirmation_is_a_bounded_error(self) -> None:
        self.fake.respond = lambda _frame: []
        for argv in (("vol", "12"), ("mute", "on"), ("source", "bt"), ("eq", "clair"), ("preset", "apply", "Rock"),
                     ("sonic", "off"), ("sonic", "focus"), ("key", "next")):
            with self.subTest(argv=argv):
                start = self.fake.now
                self.assertIn("non confirmée", self.assert_fails(*argv))
                self.assertLess(self.fake.now - start, 14)

    def test_wrong_value(self) -> None:
        self.fake.without((1, 2, 18), then=[(0.1, build_frame(1, 2, 98, data_l=5))])
        self.assertIn("demandé : 12, annoncé : 10", self.assert_fails("vol", "12"))
        self.fake.without((1, 2, 20), then=[(0.1, build_frame(1, 2, 100, 2))])
        self.assertIn("annoncé : désactivée", self.assert_fails("mute", "on"))
        self.fake.without((2, 1, 17), then=[(0.1, build_frame(2, 1, 97, data_l=1))])
        err = self.assert_fails("preset", "apply", "Rock")
        self.assertIn("Graves", err)
        self.assertIn("Déjà appliqué : Style sonore", err)

    def test_undocumented_mute_ack_is_not_trusted(self) -> None:
        self.fake.without((1, 2, 20), then=[(0.1, build_frame(1, 2, 100, 0))])
        self.assertIn("non confirmée", self.assert_fails("mute", "on"))

    def test_sonic_ack_of_another_type_is_ignored(self) -> None:
        self.fake.without((7, 4, 21), then=[(0.1, build_frame(7, 4, 101, 2, 0, 1))])
        self.assert_fails("sonic", "focus")

    def test_event_before_command_is_ignored(self) -> None:
        def respond(frame: bytes):
            if frame[4:7] == bytes((3, 3, 8)):
                return [(0.01, build_frame(1, 2, 34, data_l=12)), (0.01, build_frame(9, 2, 97, 1, REMOTE_KEYS["NEXT"], 1))]
            return []

        self.fake.respond = respond
        self.assert_fails("vol", "12")
        self.assert_fails("key", "next")

    def test_readback_confirms_when_ack_is_lost(self) -> None:
        def respond(frame: bytes):
            return [(0.1, sys2(volume=12))] if frame[4:7] == bytes((16, 3, 2)) else []

        self.fake.respond = respond
        self.assertEqual(self.run_cli("vol", "12"), (0, "Volume : 12\n", ""))

    def test_pairing_hint(self) -> None:
        self.fake.respond = lambda f: [(0.05, build_frame(3, 3, 88, 2))] if f[4] == 3 else []
        self.assertIn("Association requise", self.assert_fails("vol", "12"))


class SourceTests(CliTestCase):
    def test_aura_waits_for_the_real_change(self) -> None:
        aura = SOURCE_IDS["AURA"].to_bytes(4, "little")
        self.fake.without((7, 1, 18), then=[(0.1, build_frame(7, 1, 98, *aura)), (3.7, build_frame(7, 1, 34, *aura))])
        self.assertEqual(self.run_cli("source", "aura"), (0, "Source : Auracast™\n", ""))
        self.assertGreater(self.fake.now, 3.7)

    def test_ack_without_change_is_an_error(self) -> None:
        self.assertIn("demandé : AURA, annoncé : PHONO", self.assert_fails("source", "aura"))

    def test_already_selected_source_is_confirmed_by_state(self) -> None:
        self.assertEqual(self.run_cli("source", "phono"), (0, "Source : Phono (Vinyle)\n", ""))

    def test_refusal(self) -> None:
        self.fake.without((7, 1, 18), then=[(0.1, build_frame(7, 1, 66, 3))])
        self.assertIn("refusé", self.assert_fails("source", "bt"))


class UnreadableStateTests(CliTestCase):
    def test_nothing_sent_when_state_is_unreadable(self) -> None:
        for argv in (("vol", "+2"), ("vol", "-1"), ("mute", "toggle"), ("mute",)):
            for answer in ([], [(0.1, sys_frame(82, 24, {}))]):
                with self.subTest(argv=argv, answer=answer):
                    self.fake.without((16, 3, 2), then=answer)
                    self.assertIn("aucune commande", self.assert_fails(*argv))
                    self.assertEqual(self.fake.set_frames, [])

    def test_unknown_mute_byte(self) -> None:
        self.fake.without((16, 3, 2), then=[(0.1, sys2(mute=0))])
        self.assert_fails("mute", "toggle")
        self.assertEqual(self.fake.set_frames, [])

    def test_toggle_unmutes(self) -> None:
        self.fake.without((16, 3, 2), then=[(0.1, sys2(mute=1))])
        self.assertEqual(self.run_cli("mute"), (0, "Sourdine : désactivée\n", ""))

    def test_status(self) -> None:
        code, out, _err = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"Volume\s+: 10 / 32")
        self.assertRegex(out, r"BT Out\s+: inconnu")
        self.assertRegex(out, r"Alimentation\s+: Activé")
        self.assertNotIn("None", out)
        code, out, _err = self.run_cli("status", "--json")
        info = json.loads(out)
        self.assertEqual((code, info["source"], info["standby"]), (0, "PHONO", False))

    def test_status_standby(self) -> None:
        self.fake.without((16, 3, 2), then=[(0.1, sys2(source=None))])
        code, out, _err = self.run_cli("status")
        self.assertEqual(code, 0)
        self.assertRegex(out, r"Alimentation\s+: Veille")
        self.assertRegex(out, r"Source\s+: Veille")
        self.assertNotIn("None", out)
        code, out, _err = self.run_cli("status", "--json")
        info = json.loads(out)
        self.assertEqual((code, info["standby"], info["source"]), (0, True, None))

    def test_status_unreadable(self) -> None:
        self.fake.respond = lambda _frame: []
        self.assert_fails("status")
        self.assert_fails("status", "--json")


class InvalidArgumentTests(CliTestCase):
    def test_no_connection(self) -> None:
        for argv in (
            ("vol", "abc"), ("vol", "+x"), ("vol", "33"), ("vol", "+33"), ("vol", "1.5"), ("vol", "+"), ("vol", ""),
            ("mute", "peut-etre"), ("source", "radio"), ("eq", "inconnu"), ("key", "inconnue"),
            ("sonic", "inconnu"), ("sonic", "relax", "--timer", "16"), ("sonic", "focus", "--timer", "3"),
            ("sonic", "mask", "--timer", "2"), ("sonic", "relax", "--vol", "101"), ("sonic", "relax", "--vol", "-1"),
            ("sonic", "off", "--timer", "1"), ("preset", "apply"), ("preset", "apply", "Absent"),
        ):
            with self.subTest(argv=argv):
                self.assert_fails(*argv)
        self.assertEqual((self.fake.connects, self.fake.disconnects), (0, []))
        self.scan.assert_not_called()
        self.cached.assert_not_called()


class ConnectionTests(CliTestCase):
    def test_link_closed_only_when_opened_by_cli(self) -> None:
        for preexisting in (False, True):
            for argv in (("vol", "12"), ("status",)):
                with self.subTest(preexisting=preexisting, argv=argv):
                    self.fake.preexisting = preexisting
                    self.fake.disconnects.clear()
                    self.assertEqual(self.run_cli(*argv)[0], 0)
                    self.assertEqual(self.fake.disconnects, [not preexisting])

    def test_shared_link_is_closed_by_the_last_program(self) -> None:
        self.fake.preexisting = self.fake.joined_program = True
        self.assertEqual(self.run_cli("vol", "12")[0], 0)
        self.assertEqual(self.fake.disconnects, [True])  # disconnect_if_unused()

    def test_closed_after_exception(self) -> None:
        for preexisting in (False, True):
            with self.subTest(preexisting=preexisting):
                self.fake.preexisting = preexisting
                self.fake.disconnects.clear()
                self.fake.write_errors = [RuntimeError("écriture impossible")]
                self.assertIn("écriture impossible", self.assert_fails("vol", "12"))
                self.assertEqual(self.fake.disconnects, [not preexisting])

    def test_closed_after_interruption(self) -> None:
        self.fake.respond = mock.Mock(side_effect=KeyboardInterrupt)
        self.assertEqual(self.run_cli("vol", "12")[0], 130)
        self.assertEqual(self.fake.disconnects, [True])

    def test_in_progress_then_success(self) -> None:
        self.fake.connect_errors = [RuntimeError(IN_PROGRESS)] * 2
        self.fake.write_errors = [RuntimeError(IN_PROGRESS)]
        self.assertEqual(self.run_cli("vol", "12"), (0, "Volume : 12\n", ""))
        self.assertEqual(self.fake.connects, 3)
        self.scan.assert_not_called()

    def test_in_progress_is_bounded_and_keeps_other_link(self) -> None:
        self.fake.connect_errors = [RuntimeError(IN_PROGRESS)] * 50
        self.assertIn("occupé", self.assert_fails("vol", "12"))
        self.assertEqual(self.fake.connects, cli.IN_PROGRESS_ATTEMPTS)
        self.assertEqual(self.fake.disconnects, [False])

    def test_other_error_is_not_retried_but_falls_back_to_scan(self) -> None:
        self.fake.connect_errors = [RuntimeError("Timeout was reached")]
        self.assertEqual(self.run_cli("vol", "12")[0], 0)
        self.assertEqual(self.fake.timeouts, [(15.0, 8.0), (15.0, None)])
        self.scan.assert_called_once()

    def test_not_found(self) -> None:
        self.cached.return_value = None
        self.scan.return_value = []
        self.assertIn("introuvable", self.assert_fails("vol", "12"))


class LinkLossTests(CliTestCase):
    def test_power_disconnect_before_ack_is_reported_as_unconfirmed(self) -> None:
        self.fake.without((9, 2, 17), then=[(0.2, "disconnect")])
        code, out, err = self.run_cli("key", "power")
        self.assertEqual((code, out), (cli_core.EXIT_POWER_UNCONFIRMED, ""))
        self.assertIn("non confirmée", err)
        self.assertEqual(len(self.fake.set_frames), 1)

    def test_power_without_ack_nor_disconnect_is_an_error(self) -> None:
        self.fake.without((9, 2, 17))
        self.assertIn("non confirmée", self.assert_fails("key", "power"))
        self.assertEqual(len(self.fake.set_frames), 1)

    def test_disconnect_before_power_is_sent(self) -> None:
        self.fake.without((3, 3, 8), then=[(0.01, "disconnect")])
        self.assertIn("Liaison Bluetooth coupée", self.assert_fails("key", "power"))
        self.assertEqual(self.fake.set_frames, [])

    def test_disconnect_during_other_command(self) -> None:
        self.fake.without((1, 2, 18), then=[(0.2, "disconnect")])
        self.assertIn("Liaison Bluetooth coupée", self.assert_fails("vol", "12"))

    def test_partial_status_is_not_shown_after_a_disconnection(self) -> None:
        self.fake.without((16, 3, 2), then=[(0.1, sys2()), (1.0, "disconnect")])
        self.assertIn("Liaison Bluetooth coupée", self.assert_fails("status", "--json"))


class FirmwareCheckTests(CliTestCase):
    def check_with_answer(self, *frames: bytes) -> tuple[int, str, str, mock.Mock]:
        self.fake.without((16, 1, 1), then=[(0.1, frame) for frame in frames])
        res = mock.Mock(update_available=False, message="ok")
        with mock.patch.object(cli_core, "check_latest_firmware", return_value=res) as called:
            return *self.run_cli("fw-check"), called

    def test_version_comes_only_from_the_firmware_field(self) -> None:
        details = build_frame(16, 1, 81, ext=b"\x00\x00MCU V12 DSP 1.2.3\x00")
        short = build_frame(16, 1, 81, 1, ext=b"\x00\x00000055")
        self.assertEqual(self.check_with_answer(short)[3].call_args.kwargs["current_version"], "00.00.55")
        code, _out, err, called = self.check_with_answer(details)
        self.assertEqual(code, 1, err)
        called.assert_not_called()

    def test_invalid_version_is_refused(self) -> None:
        with mock.patch.object(cli_core, "check_latest_firmware") as called:
            code, _out, err = self.run_cli("fw-check", "--mac", DEVICE.address, "--version", "inconnue 7")
        self.assertEqual((code, self.fake.connects), (1, 0))
        self.assertIn("--version", err)
        called.assert_not_called()

    def test_explicit_version_needs_no_connection(self) -> None:
        res = mock.Mock(update_available=False, message="ok")
        with mock.patch.object(cli_core, "check_latest_firmware", return_value=res):
            self.assertEqual(self.run_cli("fw-check", "--mac", DEVICE.address, "--version", "0.0.55")[0], 0)
        self.assertEqual(self.fake.connects, 0)

    def test_notice_comes_first_on_stderr(self) -> None:
        def check(**_kwargs) -> mock.Mock:
            self.assertIn("adresse Bluetooth", sys.stderr.getvalue())
            return mock.Mock(update_available=False, message="ok")

        with mock.patch.object(cli_core, "check_latest_firmware", side_effect=check) as called:
            code, out, err = self.run_cli("fw-check", "--mac", DEVICE.address, "--version", "0.0.55")
        self.assertEqual((code, called.call_count, err.count("\n")), (0, 1, 1))
        self.assertNotIn("adresse Bluetooth", out)

    def test_real_network_is_refused(self) -> None:
        # Sans simulation, la recherche s'arrête sur la garde du module.
        self.assertIn("Connexion réelle", self.run_cli("fw-check", "--mac", DEVICE.address, "--version", "0.0.55")[2])

    def test_absent_when_disabled(self) -> None:
        with mock.patch.object(fota, "FIRMWARE_UPDATE_ENABLED", False):
            with self.assertRaises(SystemExit) as raised:
                self.run_cli("fw-check", "--mac", DEVICE.address, "--version", "0.0.55")
            self.assertNotIn("fw-check", cli_core.build_parser().format_help())
        self.assertEqual((raised.exception.code, self.fake.connects), (2, 0))


class LanguageTests(CliTestCase):
    def in_language(self, code: str, *argv: str) -> tuple[int, str, str]:
        self.addCleanup(i18n.setup)
        with mock.patch.dict(os.environ, {"STEVIE_LANG": code}):
            return self.run_cli(*argv)

    def test_json_never_changes(self) -> None:
        reference = self.in_language("en", "status", "--json")
        self.assertEqual(json.loads(reference[1])["source_label"], "Phono (Vinyl)")
        for code in ("fr", "ja", "ar"):
            self.assertEqual(self.in_language(code, "status", "--json"), reference)

    def test_values_are_accepted_in_french_and_english(self) -> None:
        for lang in ("en", "fr"):
            for value, name in (("equilibre", "balanced"), ("Équilibré", "balanced"), ("chaleureux", "warm"),
                                ("lumineux", "bright"), ("puissant", "powerful"), ("clair", "clear"), ("perso", "custom")):
                with self.subTest(lang=lang, value=value):
                    outputs = [self.in_language(lang, "eq", v) for v in (value, name)]
                    self.assertEqual(outputs[0], outputs[1])
                    self.assertEqual(outputs[0][0], 0)

    def test_preset_by_displayed_or_saved_name(self) -> None:
        for name in ("night listening", "ecoute de nuit"):
            self.assertEqual(self.in_language("en", "preset", "apply", name), (0, "Preset applied: Night listening\n", ""))
        self.assertIn("- Night listening  [Bass -2 dB, treble -1 dB", self.in_language("en", "preset", "list")[1])

    def test_language_saved_in_the_configuration(self) -> None:
        self.config_path.write_text('{"language": "fr"}', encoding="utf-8")
        environ = {k: v for k, v in os.environ.items() if k != "STEVIE_LANG"}
        self.addCleanup(i18n.setup)
        with mock.patch.dict(os.environ, environ, clear=True):
            self.assertEqual(self.run_cli("vol", "12"), (0, "Volume : 12\n", ""))

    def test_version_and_help_exit_without_connecting(self) -> None:
        for argv, expected in ((["--version"], f"stevie-ctl {__version__}\n"), (["--help"], "Contrôle en ligne de commande")):
            out = io.StringIO()
            with contextlib.redirect_stdout(out), self.assertRaises(SystemExit) as raised:
                cli.main(argv)
            self.assertEqual(raised.exception.code, 0)
            self.assertIn(expected, out.getvalue())
        self.assertEqual((self.fake.connects, self.config_path.exists()), (0, False))


class SpeakersCliTests(CliTestCase):
    def _fw_frame(self, ver: str) -> bytes:
        parts = [int(x) for x in ver.split(".")]
        digits = f"{parts[0]:02d}{parts[1]:02d}{parts[2]:02d}".encode("ascii")
        return build_frame(16, 1, 81, 1, 0, 6, 0, b"\x00\x00" + digits)

    def test_speakers_refused_on_old_firmware(self) -> None:
        def respond(frame: bytes):
            p = parse_frame(frame)
            if (p.main, p.sub) == (3, 3):
                return [(0.05, build_frame(3, 3, 88, 1))]
            if (p.main, p.sub, p.cmd) == (16, 1, 1):
                return [(0.05, self._fw_frame("0.0.56"))]
            return []

        self.fake.respond = respond
        code, out, err = self.run_cli("speakers", "off")
        self.assertEqual(code, cli_core.EXIT_SPEAKERS_UNSUPPORTED)
        self.assertEqual(out, "")
        self.assertIn("00.00.57", err)
        self.assertFalse(any(f[4:7] == bytes((5, 1, 2)) for f in self.fake.sent))

    def test_speakers_status_on_off_and_jack(self) -> None:
        jack = {"on": False}

        def respond(frame: bytes):
            p = parse_frame(frame)
            if (p.main, p.sub) == (3, 3):
                return [(0.05, build_frame(3, 3, 88, 1))]
            if (p.main, p.sub, p.cmd) == (16, 1, 1):
                return [(0.05, self._fw_frame("0.0.57"))]
            if (p.main, p.sub, p.cmd) == (5, 1, 2):
                flags = 1 if jack["on"] else ({0: 0, 1: 2, 2: 4}[p.code_l])
                return [(0.05, build_frame(5, 1, 0x52, p.code_l, 0, flags, 0))]
            return []

        self.fake.respond = respond
        self.assertEqual(self.run_cli("speakers", "status")[0], 0)
        self.assertEqual(self.run_cli("speakers", "off"), (0, "Enceintes intégrées : coupées\n", ""))
        self.assertEqual(self.run_cli("speakers", "on"), (0, "Enceintes intégrées : activées\n", ""))
        jack["on"] = True
        self.assertEqual(self.run_cli("speakers", "on"), (0, "Enceintes intégrées : coupées (casque branché)\n", ""))


if __name__ == "__main__":
    unittest.main()
