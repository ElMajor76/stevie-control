"""Tests du client bleak avec un faux Bluetooth : ni radio, ni bleak installé."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import io
import json
import logging
import os
from pathlib import Path
import sys
import tempfile
import threading
import time
from types import SimpleNamespace
import unittest
from unittest import mock

os.environ["STEVIE_LANG"] = "fr"  # avant tout import de philips_stevie
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
sys.path.insert(0, str(ROOT / "tests"))

from test_win_reseau import setUpModule, tearDownModule  # noqa: E402, F401

from philips_stevie import i18n  # noqa: E402
from philips_stevie.protocol import CHAR_UUID, SERVICE_UUID, build_frame, parse_frame  # noqa: E402
from philips_stevie.win import ble, diag  # noqa: E402

MAC = "02:00:00:00:00:01"
FRAME = build_frame(1, 2, 34, data_l=12)
FAST = {
    "CONNECT_RETRY_DELAY_S": 0.01, "KNOWN_ADDRESS_TIMEOUT_S": 0.3, "ATTEMPT_TIMEOUT_S": 0.3, "SCAN_TIMEOUT_S": 0.2,
    "CLOSE_TIMEOUT_S": 0.3, "CANCEL_GRACE_S": 0.1, "WRITE_CANCEL_GRACE_S": 0.05, "WRITE_TIMEOUT_S": 0.4,
    "NOTIFY_TIMEOUT_S": 0.3, "WAIT_STEP_S": 0.01, "WRITE_GAP_S": 0.07,
}


class BleakError(Exception):
    pass


class BleakBluetoothNotAvailableError(BleakError):
    reason = SimpleNamespace(name="POWERED_OFF")


def device(address: str = MAC, name: str | None = "The Stevie-LE", kind: int = 1) -> SimpleNamespace:
    details = SimpleNamespace(adv=SimpleNamespace(bluetooth_address_type=kind), scan=None)
    return SimpleNamespace(address=address, name=name, details=details)


class FakeServices(list):
    """Imite BleakGATTServiceCollection."""

    def __init__(self, char) -> None:
        self.obj = mock.Mock()
        self.char = char
        super().__init__([SimpleNamespace(uuid=SERVICE_UUID, obj=self.obj, get_characteristic=lambda _u: char)])

    def get_service(self, _uuid):
        return self[0]

    def get_characteristic(self, _uuid):
        return self.char


class FakeClient:
    def __init__(self, radio: FakeRadio, dev, on_lost, timeout, address_type, all_services) -> None:
        self.radio, self.dev, self.on_lost = radio, dev, on_lost
        self.address, self.address_type, self.all_services = dev.address, address_type, all_services
        self.name = "The Stevie-LE"
        self.mtu_size = 517
        self.is_connected = False
        self.services = None
        self.disconnects = 0
        self.notify = None

    async def _step(self, name: str) -> None:
        action = self.radio.next(name)
        if action == "hang":
            self.radio.hanging.set()
            await asyncio.sleep(60)
        elif action == "stubborn":  # opération WinRT qui ignore son annulation
            self.radio.hanging.set()
            end = time.monotonic() + 0.4
            while time.monotonic() < end:
                try:
                    await asyncio.sleep(0.02)
                except asyncio.CancelledError:
                    pass
        elif action == "lose":
            self.lose()
            await asyncio.sleep(60)
        elif isinstance(action, float):
            await asyncio.sleep(action)
        elif isinstance(action, Exception):
            raise action

    def lose(self) -> None:
        self.is_connected = False
        self.on_lost(self)

    async def connect(self) -> None:
        await self._step("connect")
        self.is_connected = True
        self.radio.open.add(self)
        self.services = FakeServices(self.radio.char)

    async def start_notify(self, _char, callback) -> None:
        self.notify = lambda data: callback(_char, bytearray(data))
        await self._step("notify")

    async def write_gatt_char(self, _char, data, response) -> None:
        self.radio.write_starts.append(time.perf_counter())
        self.radio.in_flight += 1
        self.radio.max_in_flight = max(self.radio.max_in_flight, self.radio.in_flight)
        try:
            await self._step("write")
            await asyncio.sleep(self.radio.write_delay)
        finally:
            self.radio.in_flight -= 1
        self.radio.written.append((bytes(data), response))
        self.radio.write_ends.append(time.perf_counter())
        if self.radio.reply:
            for answer in self.radio.reply(bytes(data)):
                self.notify(answer)

    async def disconnect(self) -> None:
        self.disconnects += 1
        await self._step("disconnect")
        was, self.is_connected = self.is_connected, False
        self.radio.open.discard(self)
        if was:
            self.on_lost(self)  # comme bleak : le rappel part aussi sur une fermeture voulue


class FakeRadio:
    """Faux backend ; `script[étape]` liste les comportements successifs."""

    def __init__(self) -> None:
        self.script: dict[str, list] = {}
        self.seen = [device()]
        self.connected: list = []
        self.clients: list[FakeClient] = []
        self.open: set[FakeClient] = set()
        self.scans = self.scan_stops = 0
        self.char = SimpleNamespace(uuid=CHAR_UUID, properties=["write", "write-without-response", "notify"])
        self.hanging = threading.Event()
        self.written: list[tuple[bytes, bool]] = []
        self.write_starts: list[float] = []
        self.write_ends: list[float] = []
        self.write_delay = 0.0
        self.in_flight = self.max_in_flight = 0
        self.reply = None

    def next(self, name: str):
        steps = self.script.get(name)
        return steps.pop(0) if steps else None

    def client(self, dev, on_lost, timeout, address_type, all_services):
        self.clients.append(FakeClient(self, dev, on_lost, timeout, address_type, all_services))
        return self.clients[-1]

    def device(self, address: str):
        return device(address, None)

    async def connected_devices(self) -> list:
        return self.connected

    def scanner(self, on_detected):
        radio = self

        class Scanner:
            async def start(self) -> None:
                radio.scans += 1
                action = radio.next("scan")
                if action == "hang":
                    radio.hanging.set()
                    await asyncio.sleep(60)
                if isinstance(action, Exception):
                    raise action
                for dev in radio.seen:
                    adv = SimpleNamespace(local_name=dev.name, rssi=-50, service_uuids=[])
                    asyncio.get_running_loop().call_later(0.01, on_detected, dev, adv)

            async def stop(self) -> None:
                radio.scan_stops += 1

        return Scanner()


class BleTestCase(unittest.TestCase):
    def setUp(self) -> None:
        for name, value in FAST.items():
            patcher = mock.patch.object(ble, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        logging.disable(logging.CRITICAL)
        self.addCleanup(logging.disable, logging.NOTSET)
        self.radio = FakeRadio()
        self.packets: list = []
        self.lost = threading.Semaphore(0)
        self.errors: list[Exception] = []
        self.client = ble.StevieBleakClient(
            self.packets.append, lambda: self.lost.release(), self.errors.append, backend=self.radio
        )
        self.addCleanup(self.client.close)

    def wait_for(self, condition, timeout: float = 2.0) -> None:
        end = time.monotonic() + timeout
        while not condition():
            self.assertLess(time.monotonic(), end, "délai dépassé")
            time.sleep(0.005)

    def assert_no_link(self) -> None:
        self.wait_for(lambda: not self.radio.open)
        self.assertFalse(self.client.is_connected)

    def run_on_loop(self, func, *args) -> None:
        self.client._loop.call_soon_threadsafe(func, *args)

    @property
    def phases(self) -> list[str]:
        return [a.phase for a in self.client.attempt_log]


class ConnectTests(BleTestCase):
    def test_remembered_address(self) -> None:
        self.assertEqual(self.client.connect_sync(MAC.lower()), ("The Stevie-LE", MAC))
        self.assertEqual((self.radio.scans, self.phases), (0, ["adresse mémorisée"]))
        self.assertEqual(self.radio.clients[0].address_type, "random")
        self.assertTrue(self.client.is_connected)
        self.assertEqual((self.client.device_name, self.client.device_mac, self.client.mtu), ("The Stevie-LE", MAC, 517))

    def test_unreachable_address_falls_back_to_scan(self) -> None:
        self.radio.script["connect"] = [BleakError("Unreachable")]
        self.radio.seen = [device("11:22:33:44:55:66", "Télé"), device("AA:BB:CC:DD:EE:FF")]
        self.assertEqual(self.client.connect_sync(MAC), ("The Stevie-LE", "AA:BB:CC:DD:EE:FF"))
        self.assertEqual((self.radio.scans, self.radio.scan_stops), (1, 1))
        self.assertEqual(self.radio.clients[0].disconnects, 1)

    def test_only_devices_seen_during_scan(self) -> None:
        self.radio.script["connect"] = [BleakError("Unreachable")]
        self.radio.seen = [device("11:22:33:44:55:66", "Télé")]
        with self.assertRaises(ble.DeviceNotFoundError):
            self.client.connect_sync(MAC)
        self.assertEqual(len(self.radio.clients), 1)

    def test_device_already_connected_to_windows(self) -> None:
        self.radio.seen = []
        self.radio.connected = [SimpleNamespace(address=MAC, name="The Stevie-LE", details=None)]
        self.assertEqual(self.client.connect_sync()[1], MAC)
        self.assertEqual(self.radio.scans, 0)

    def test_transient_failure_then_success(self) -> None:
        self.radio.script["connect"] = [BleakError("aborted"), None]
        self.client.connect_sync()
        self.assertEqual(self.phases, ["essai 1", "essai 2"])
        self.assertEqual(self.client.attempt_log[0].error, "BleakError: aborted")
        self.assertEqual([c.all_services for c in self.radio.clients], [False, True])

    def test_attempts_are_bounded(self) -> None:
        self.radio.script["connect"] = [BleakError("aborted")] * 20
        with self.assertRaisesRegex(ble.ConnectFailedError, "3 essais.*aborted"):
            self.client.connect_sync()
        self.assertEqual(len(self.radio.clients), ble.CONNECT_ATTEMPTS)
        self.assert_no_link()

    def test_connect_timeout_is_retried(self) -> None:
        self.radio.script["connect"] = ["hang", None]
        self.client.connect_sync()
        self.assertIn("Délai de connexion", self.client.attempt_log[0].error)

    def test_total_timeout(self) -> None:
        self.radio.script["connect"] = ["hang"] * 10
        start = time.monotonic()
        with self.assertRaises(ble.ConnectFailedError):
            self.client.connect_sync(timeout_s=0.4)
        self.assertLess(time.monotonic() - start, 1.5)

    def test_partial_failure_closes_the_link(self) -> None:
        for step in (BleakError("CCCD"), "hang", "lose"):
            with self.subTest(step=step):
                self.radio.clients.clear()
                self.radio.script["notify"] = [step] * 3
                with self.assertRaises(ble.ConnectFailedError):
                    self.client.connect_sync()
                self.assertTrue(all(c.disconnects for c in self.radio.clients))
                self.assert_no_link()
        self.assertFalse(self.lost.acquire(blocking=False))

    def test_missing_characteristic(self) -> None:
        self.radio.char = None
        with self.assertRaisesRegex(ble.ConnectFailedError, "autre programme"):
            self.client.connect_sync()
        self.assert_no_link()

    def test_bluetooth_off(self) -> None:
        for argv in ((), (MAC,)):
            self.radio.script = {
                "connect": [OSError("The device is not ready")], "scan": [BleakBluetoothNotAvailableError("off")],
            }
            with self.assertRaisesRegex(ble.BluetoothUnavailableError, "désactivé"):
                self.client.connect_sync(*argv)

    def test_late_connection_after_ignored_cancel_is_closed(self) -> None:
        self.radio.script["connect"] = ["stubborn"]
        self.client.connect(MAC, on_connected=lambda *_: self.fail("annulée"))
        self.assertTrue(self.radio.hanging.wait(1))
        self.client.disconnect()
        self.wait_for(lambda: self.radio.clients[0].disconnects >= 2)
        self.assert_no_link()


class CancelTests(BleTestCase):
    def test_disconnect_at_every_step(self) -> None:
        for step, mac in (("connect", MAC), ("scan", None), ("connect", None), ("notify", None)):
            with self.subTest(step=step, mac=mac):
                self.radio.clients.clear()
                self.radio.hanging.clear()
                scans, stops = self.radio.scans, self.radio.scan_stops
                self.radio.script = {step: ["hang"]}
                calls: list = []
                self.client.connect(mac, lambda *a: calls.append(a), calls.append)
                self.assertTrue(self.radio.hanging.wait(1))
                self.assertTrue(self.client.disconnect_sync(2))
                self.assertEqual(self.radio.scans - scans, self.radio.scan_stops - stops)
                clients = len(self.radio.clients)
                time.sleep(0.05)
                self.assertEqual((calls, len(self.radio.clients)), ([], clients))
                self.assert_no_link()

    def test_disconnect_right_after_connect(self) -> None:
        self.radio.script["connect"] = [0.1]
        calls: list = []
        self.client.connect(MAC, lambda *a: calls.append(a), calls.append)
        self.assertTrue(self.client.disconnect_sync(1))
        time.sleep(0.15)
        self.assertEqual(calls, [])
        self.assert_no_link()

    def test_no_retry_after_disconnect(self) -> None:
        self.radio.script["connect"] = [BleakError("aborted")] * 10
        with mock.patch.object(ble, "CONNECT_RETRY_DELAY_S", 0.2):
            self.client.connect(on_error=lambda exc: self.fail(exc))
            self.wait_for(lambda: self.client.attempt_log)
            self.client.disconnect_sync()
            time.sleep(0.3)
        self.assertEqual(len(self.radio.clients), 1)

    def test_connect_sync_cancelled_from_another_thread(self) -> None:
        self.radio.script["connect"] = ["hang"]
        threading.Timer(0.05, self.client.disconnect).start()
        with self.assertRaisesRegex(ble.ConnectFailedError, "annulée"):
            self.client.connect_sync(MAC)

    def test_second_connect_replaces_the_first(self) -> None:
        self.radio.script["connect"] = ["hang"]
        self.client.connect(MAC, on_connected=lambda *_: self.fail("remplacée"), on_error=lambda *_: self.fail("remplacée"))
        self.assertTrue(self.radio.hanging.wait(1))
        self.client.connect_sync(MAC)
        self.assertTrue(self.client.is_connected)
        self.assertEqual(len(self.radio.open), 1)

    def test_close_during_connect_is_bounded(self) -> None:
        self.radio.script["connect"] = ["stubborn"]
        self.client.connect(MAC)
        self.assertTrue(self.radio.hanging.wait(1))
        start = time.monotonic()
        self.client.close(1.0)
        self.assertLess(time.monotonic() - start, 3)
        self.assertFalse(self.client._thread.is_alive())
        self.assertFalse(self.radio.open)
        errors: list = []
        self.client.connect(MAC, on_error=errors.append)
        self.assertEqual(len(errors), 1)

    def test_no_connection_starts_while_closing(self) -> None:
        self.client.connect_sync(MAC)
        self.radio.script["disconnect"] = [0.2]
        closing = threading.Thread(target=self.client.close)
        closing.start()
        self.wait_for(lambda: self.radio.clients[0].disconnects)
        errors: list = []
        self.client.connect(MAC, on_connected=lambda *_a: errors.append("connecté"), on_error=errors.append)
        self.assertEqual([type(e) for e in errors], [ble.StevieBleError])
        closing.join(3)
        self.assertEqual((len(self.radio.clients), self.radio.open), (1, set()))
        self.assertFalse(self.client._thread.is_alive())

    def test_close_really_closes_the_link(self) -> None:
        self.client.connect_sync(MAC)
        self.client.close()
        self.assertEqual((self.radio.clients[0].disconnects, self.radio.open), (1, set()))

    def test_close_without_connection(self) -> None:
        done: list = []
        self.client.disconnect(lambda: done.append(1))
        self.client.close()
        self.client.close()
        self.assertEqual((done, self.client._thread), ([1], None))


class LinkedTestCase(BleTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.client.connect_sync(MAC)
        self.fake = self.radio.clients[-1]


class LinkTests(LinkedTestCase):
    def test_loss_is_reported_once_and_released(self) -> None:
        self.run_on_loop(self.fake.lose)
        self.run_on_loop(self.fake.lose)
        self.assertTrue(self.lost.acquire(timeout=1))
        self.wait_for(lambda: self.fake.disconnects)
        self.assertFalse(self.lost.acquire(timeout=0.05))
        self.assertFalse(self.client.is_connected)
        with self.assertRaises(ble.NotConnectedError):
            self.client.write(FRAME)

    def test_requested_disconnect_is_not_a_loss(self) -> None:
        done = threading.Event()
        self.client.disconnect(done.set)
        self.assertFalse(self.client.is_connected)
        self.assertTrue(done.wait(1))
        self.assert_no_link()
        self.assertFalse(self.lost.acquire(blocking=False))

    def test_failed_disconnect_is_retried_then_services_closed(self) -> None:
        service = self.fake.services.obj
        self.radio.script["disconnect"] = [OSError("closed")]
        self.client.disconnect_sync()
        self.assertEqual((self.fake.disconnects, service.close.called), (2, False))
        self.client.connect_sync(MAC)
        fake = self.radio.clients[-1]
        service = fake.services.obj
        self.radio.script["disconnect"] = [OSError("closed"), "hang"]
        self.assertTrue(self.client.disconnect_sync(2))
        service.close.assert_called_once()

    def test_late_callbacks_of_an_old_link(self) -> None:
        self.client.disconnect_sync()
        self.client.connect_sync(MAC)
        self.run_on_loop(self.fake.notify, FRAME)
        self.run_on_loop(self.fake.lose)
        self.run_on_loop(self.radio.clients[-1].notify, FRAME)
        self.wait_for(lambda: self.packets)
        self.assertEqual(len(self.packets), 1)
        self.assertTrue(self.client.is_connected)

    def test_reassembly(self) -> None:
        for chunk in (FRAME[:5], FRAME[5:] + FRAME[:3], FRAME[3:]):
            self.run_on_loop(self.fake.notify, chunk)
        self.wait_for(lambda: len(self.packets) == 2)
        self.assertEqual((self.packets[0].raw, self.packets[0].checksum_ok), (FRAME, True))

    def test_exception_in_callback(self) -> None:
        self.client.on_packet = mock.Mock(side_effect=ValueError)
        self.run_on_loop(self.fake.notify, FRAME)
        self.wait_for(lambda: self.client.on_packet.called)
        self.client.write(FRAME)

    def test_blocking_calls_forbidden_on_ble_thread(self) -> None:
        caught: list = []

        def on_packet(_pkt) -> None:
            for call in (lambda: self.client.write(FRAME), self.client.connect_sync, self.client.disconnect_sync):
                try:
                    call()
                except RuntimeError as exc:
                    caught.append(exc)

        self.client.on_packet = on_packet
        self.run_on_loop(self.fake.notify, FRAME)
        self.wait_for(lambda: len(caught) == 3)

    def test_close_from_callback(self) -> None:
        self.client.on_packet = lambda _pkt: self.client.close()
        self.run_on_loop(self.fake.notify, FRAME)
        self.client._thread.join(2)
        self.assertFalse(self.client._thread.is_alive())
        self.assertFalse(self.radio.open)


class WriteTests(LinkedTestCase):
    def frames(self, count: int) -> list[bytes]:
        return [build_frame(1, 2, 18, data_l=i) for i in range(count)]

    def test_one_at_a_time_with_gap_after_reply(self) -> None:
        self.radio.write_delay = 0.03
        frames = self.frames(3)
        for frame in frames:
            self.client.enqueue_write(frame)
        self.wait_for(lambda: len(self.radio.written) == 3)
        self.assertEqual([w[0] for w in self.radio.written], frames)
        self.assertEqual(self.radio.max_in_flight, 1)
        for end, start in zip(self.radio.write_ends, self.radio.write_starts[1:]):
            self.assertGreaterEqual(start - end, 0.069)

    def test_error_does_not_block_the_queue(self) -> None:
        self.radio.script["write"] = [BleakError("refusée"), "hang"]
        for frame in self.frames(3):
            self.client.enqueue_write(frame)
        self.wait_for(lambda: self.radio.written)
        self.assertEqual(len(self.errors), 2)
        self.assertEqual(self.radio.written[0][0], self.frames(3)[2])

    def test_pause_clears_the_queue(self) -> None:
        self.radio.script["write"] = ["hang"]
        for frame in self.frames(3):
            self.client.enqueue_write(frame)
        self.assertTrue(self.radio.hanging.wait(1))
        self.client.set_queue_paused(True)
        self.client.enqueue_write(FRAME)
        time.sleep(0.6)
        self.assertEqual((self.radio.written, self.errors), ([], []))
        self.client.write(FRAME)
        self.client.set_queue_paused(False)
        self.client.enqueue_write(FRAME)
        self.wait_for(lambda: len(self.radio.written) == 2)

    def test_sync_write_waits_for_the_one_in_flight(self) -> None:
        self.radio.write_delay = 0.05
        self.client.enqueue_write(self.frames(1)[0])
        self.wait_for(lambda: self.radio.in_flight)
        self.client.write(FRAME)
        self.assertEqual((len(self.radio.written), self.radio.max_in_flight), (2, 1))

    def test_first_sync_write_keeps_the_gap_after_the_queue(self) -> None:
        self.client.enqueue_write(self.frames(1)[0])
        self.wait_for(lambda: self.radio.written)
        self.client.set_queue_paused(True)
        for frame in self.frames(4):
            self.client.write(frame)
        gaps = [b - a for a, b in zip(self.radio.write_ends, self.radio.write_starts[1:])]
        self.assertGreaterEqual(gaps[0], 0.069)
        self.assertLess(sum(gaps[1:]), 0.069 * 2)  # débit de l'OTA inchangé ensuite

    def test_sync_write_errors(self) -> None:
        self.radio.script["write"] = [BleakError("refusée"), "hang", "lose"]
        with self.assertRaisesRegex(BleakError, "refusée"):
            self.client.write(FRAME)
        start = time.monotonic()
        with self.assertRaises(TimeoutError):
            self.client.write(FRAME)
        self.assertLess(time.monotonic() - start, 1)
        with self.assertRaisesRegex(ble.NotConnectedError, "coupée"):
            self.client.write(FRAME)

    def test_write_type_follows_properties(self) -> None:
        for props, expected in ((["write"], True), (["write-without-response"], False), ([], True)):
            self.radio.char = SimpleNamespace(uuid=CHAR_UUID, properties=props)
            self.client.connect_sync(MAC)
            self.client.write(FRAME)
            self.assertEqual(self.radio.written[-1][1], expected)


def diag_reply(frame: bytes, content: bytes = bytes(300)) -> list[bytes]:
    p = parse_frame(frame)
    if p.main == 3:
        return [build_frame(3, 3, 88, 1)]
    return [build_frame(p.main, p.sub, p.cmd + 80, p.code_l, 0, 6, 0, content)]


class DiagTests(BleTestCase):
    def diagnose(self, **options) -> tuple[dict, list[str]]:
        args = argparse.Namespace(
            **{"cycles": 0, "scan": 0.05, "pause": 0.0, "mac": None, "scan_each": False, "redact": False, **options}
        )
        lines: list[str] = []
        report = diag.diagnose(
            args, lines.append, lambda **kw: ble.StevieBleakClient(backend=self.radio, **kw), Path("absent.json")
        )
        return report, lines

    def test_failed_disconnect_is_not_ok(self) -> None:
        self.radio.reply = diag_reply
        self.assertTrue(self.diagnose()[0]["ok"])
        with mock.patch.object(ble.StevieBleakClient, "disconnect_sync", return_value=False):
            report, _lines = self.diagnose()
        self.assertEqual((report["disconnect"]["ok"], report["ok"]), (False, False))

    def test_redact_hides_every_form_of_the_address(self) -> None:
        mac, adapter = "AA:BB:CC:DD:EE:FF", "02:00:00:00:00:99"
        content = bytes(100) + bytes.fromhex("aabbccddeeff") + bytes.fromhex("ffeeddccbbaa") + bytes(100)
        self.radio.seen = [device(mac)]
        self.radio.reply = lambda frame: diag_reply(frame, content)
        text = (
            f"BluetoothLE#BluetoothLE{adapter.lower()}-{mac.lower()} {mac.replace(':', '-')} "
            f"dev_{mac.replace(':', '_')} BluetoothLEaabbccddeeff 0xAABBCCDDEEFF {int(mac.replace(':', ''), 16)}"
        )
        forms = ("cc:dd:ee", "cc-dd-ee", "cc_dd_ee", "ccddee", "eeddcc", str(0xAABBCCDDEEFF), "00:99")
        for redact in (False, True):
            with self.subTest(redact=redact):
                self.radio.script["connect"] = [None, BleakError(text), None]
                report, lines = self.diagnose(cycles=1, redact=redact)
                shown = (json.dumps(report) + "\n".join(lines)).lower()
                self.assertEqual([f for f in forms if f in shown], [] if redact else list(forms))
                self.assertEqual(report["summary"]["attempts_failed"], 1)
        self.assertEqual(report["connect"]["mac"], diag.Redactor.MASK)
        self.assertEqual(report["connect"]["mtu"], 517)
        self.assertRegex(report["date"], r"^\d{4}-\d\d-\d\dT")

    def test_redact_when_nothing_connects(self) -> None:
        self.radio.script["connect"] = [BleakError(f"Device with address {MAC} was not found")] * 5
        report, lines = self.diagnose(mac=MAC, redact=True)
        self.assertFalse(report["ok"])
        self.assertNotIn(MAC, json.dumps(report) + "\n".join(lines))
        self.assertIn(diag.Redactor.MASK, report["connect"]["error"])

    def test_impossible_options_are_refused(self) -> None:
        for argv in (
            ["--cycles", "-1"], ["--scan", "0"], ["--scan", "nan"], ["--scan", "inf"], ["--pause", "-0.5"],
            ["--pause", "nan"],
        ):
            err = io.StringIO()
            with (
                self.subTest(argv), mock.patch.object(diag, "diagnose") as run,
                contextlib.redirect_stderr(err), self.assertRaises(SystemExit) as stop,
            ):
                diag.main(argv)
            self.assertEqual(stop.exception.code, 2)
            self.assertIn(argv[0], err.getvalue())
            run.assert_not_called()

    def test_attempt_log_is_a_copy(self) -> None:
        self.client.connect_sync(MAC)
        self.client.attempt_log.clear()
        self.assertEqual(len(self.client.attempt_log), 1)

    def test_report_is_read_only(self) -> None:
        self.radio.reply = diag_reply
        self.radio.script["connect"] = [None, BleakError("aborted")]
        args = argparse.Namespace(cycles=3, scan=0.05, pause=0.0, mac=None, scan_each=False, redact=False)
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "config.json"
            path.write_text(json.dumps({"device_id": "pc-test", "last_mac": MAC}), encoding="utf-8")
            before = path.read_bytes()
            lines: list[str] = []
            report = diag.diagnose(
                args, lines.append, lambda **kw: ble.StevieBleakClient(backend=self.radio, **kw), path
            )
            self.assertEqual(path.read_bytes(), before)
        json.dumps(report)
        self.assertTrue(report["ok"], lines)
        self.assertEqual((report["summary"]["cycles_failed"], report["summary"]["attempts_failed"]), (0, 1))
        self.assertEqual(report["summary"]["errors"], {"BleakError: aborted": 1})
        for frame, _response in self.radio.written:
            p = parse_frame(frame)
            self.assertTrue((p.main, p.sub, p.cmd) == (3, 3, 8) or (p.main == 16 and p.cmd < 5), p)
        self.assertFalse(self.radio.open)

    def test_bluetooth_off(self) -> None:
        self.radio.script["scan"] = [BleakBluetoothNotAvailableError("off")]
        args = argparse.Namespace(cycles=3, scan=0.05, pause=0.0, mac=None, scan_each=False, redact=False)
        report = diag.diagnose(
            args, lambda _t: None, lambda **kw: ble.StevieBleakClient(backend=self.radio, **kw), Path("absent.json")
        )
        self.assertFalse(report["ok"])
        self.assertIn("désactivé", report["scan"]["error"])


@unittest.skipUnless(sys.platform == "win32", "bleak WinRT n'existe que sous Windows")
class BleakApiTests(unittest.TestCase):
    """Vérifie nos appels contre le bleak installé, sans toucher au Bluetooth."""

    def test_objects_can_be_created(self) -> None:
        backend = ble.BleakBackend()
        dev = backend.device(MAC)
        client = backend.client(dev, lambda _c: None, 5.0, "random", False)
        self.assertEqual((client.address, client.is_connected), (MAC, False))
        winrt_client = client._backend
        self.assertEqual(winrt_client._device_info, 0x020000000001)
        self.assertEqual((winrt_client._address_type, winrt_client._use_cached_services), ("random", False))
        backend.client(dev, lambda _c: None, 5.0, None, True)
        self.assertTrue(callable(backend.scanner(lambda _d, _a: None).start))

    def test_disconnect_without_connection(self) -> None:
        client = ble.BleakBackend().client(ble.BleakBackend().device(MAC), lambda _c: None, 5.0, None, False)
        asyncio.run(client.disconnect())

    def test_address_type_and_exception(self) -> None:
        from bleak.exc import BleakBluetoothNotAvailableError as Real
        from bleak.exc import BleakBluetoothNotAvailableReason as Reason
        from winrt.windows.devices.bluetooth import BluetoothAddressType

        self.assertEqual(ble._advertised_address_type(device(kind=BluetoothAddressType.RANDOM)), "random")
        for reason in ("NO_BLUETOOTH", "POWERED_OFF"):
            self.assertEqual(str(ble._as_unavailable(Real("x", Reason[reason]))), i18n._(ble._UNAVAILABLE_TEXTS[reason]))


if __name__ == "__main__":
    unittest.main()
