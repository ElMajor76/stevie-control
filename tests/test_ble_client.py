"""Tests du client BLE sur un bus D-Bus simulé : ni BlueZ ni platine nécessaires."""

from __future__ import annotations

import os
from pathlib import Path
import socket
import sys
import threading
import time
import unittest
from unittest import mock

os.environ["STEVIE_LANG"] = "fr"  # avant tout import de philips_stevie
ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))

try:
    from gi.repository import GLib  # noqa: E402
except ImportError as exc:
    raise unittest.SkipTest(f"PyGObject absent : {exc}") from exc

from philips_stevie import ble_client  # noqa: E402
from philips_stevie.ble_client import (  # noqa: E402
    ADAPTER_IFACE,
    DEVICE_IFACE,
    GATT_CHAR_IFACE,
    GATT_SERVICE_IFACE,
    StevieBleClient,
    scan_async,
    scan_devices,
)
from philips_stevie.protocol import CHAR_UUID, SERVICE_UUID, build_frame  # noqa: E402

ADAPTER = "/org/bluez/hci0"
STEVIE = f"{ADAPTER}/dev_AA_BB_CC_DD_EE_FF"
OTHER = f"{ADAPTER}/dev_11_22_33_44_55_66"
SERVICE = f"{STEVIE}/service0001"
CHAR = f"{SERVICE}/char0002"


def setUpModule() -> None:
    """Toute connexion réelle, au réseau ou à BlueZ, est une erreur du test."""
    def refuse(*args, **_kwargs):
        raise AssertionError(f"Connexion réelle tentée pendant un test : {args}")

    for owner, name in ((socket.socket, "connect"), (socket, "getaddrinfo"), (ble_client, "_get_bus")):
        patcher = mock.patch.object(owner, name, refuse)
        patcher.start()
        unittest.addModuleCleanup(patcher.stop)


def _error(name: str) -> GLib.Error:
    return GLib.Error(f"GDBus.Error:org.bluez.Error.{name}: {name}")


class FakeBus:
    """Bus minimal : journal des appels, signaux livrés sur le contexte de l'abonné."""

    def __init__(self) -> None:
        self.objects: dict = {
            ADAPTER: {ADAPTER_IFACE: {}},
            STEVIE: {DEVICE_IFACE: {
                "Address": "AA:BB:CC:DD:EE:FF", "Name": "Philips TAV3000", "Alias": "Philips TAV3000",
                "UUIDs": [SERVICE_UUID], "Connected": False, "ServicesResolved": True,
            }},
            SERVICE: {GATT_SERVICE_IFACE: {"UUID": SERVICE_UUID}},
            CHAR: {GATT_CHAR_IFACE: {"UUID": CHAR_UUID, "Service": SERVICE, "Flags": ["write", "notify"], "MTU": 517}},
        }
        self.calls: list[str] = []
        self.hooks: dict = {}  # méthode -> fonction(path), peut lever une GLib.Error
        self.pending: list[tuple[str, object, object]] = []  # appels asynchrones sans réponse
        self.hold: set[str] = set()  # méthodes asynchrones à laisser en attente
        self.writes: list[bytes] = []
        self.timeouts: dict[str, list[int]] = {}  # délais demandés (ms) des appels synchrones
        self.on_get = lambda _prop: None  # appelé avant chaque lecture de propriété
        self.subs: dict = {}
        self._next_id = 0

    # -- API Gio utilisée par le client
    def signal_subscribe(self, _sender, iface, member, path, _arg0, _flags, callback) -> int:
        self._next_id += 1
        self.subs[self._next_id] = (iface, member, path, callback, GLib.MainContext.get_thread_default())
        return self._next_id

    def signal_unsubscribe(self, sub_id: int) -> None:
        del self.subs[sub_id]

    def call_sync(self, _dest, path, _iface, method, params, _rtype, _flags, timeout_ms, _cancel):
        if method == "GetManagedObjects":
            return mock.Mock(unpack=lambda: (self.objects,))
        if method == "Get":
            iface, prop = params.unpack()
            self.on_get(prop)
            if prop not in self.objects[path][iface]:
                raise _error("InvalidArguments")
            value = self.objects[path][iface][prop]
            return mock.Mock(unpack=lambda: (value,))
        self.timeouts.setdefault(method, []).append(timeout_ms)
        self._perform(path, method, params)
        return None

    def call(self, _dest, path, _iface, method, params, _rtype, _flags, _timeout, _cancel, callback) -> None:
        error = None
        try:
            self._perform(path, method, params)
        except GLib.Error as exc:
            error = exc
        if method in self.hold:
            self.pending.append((method, callback, error))
        else:
            self._reply(callback, error)

    def call_finish(self, res):
        if res is not None:
            raise res

    # -- pilotage par les tests
    def _perform(self, path, method, params) -> None:
        self.calls.append(method)
        if method == "WriteValue":
            self.writes.append(bytes(params.unpack()[0]))
        if method == "Disconnect":
            self.objects[path][DEVICE_IFACE]["Connected"] = False
        if method in self.hooks:
            self.hooks[method](path)
        if method == "Connect":
            self.objects[path][DEVICE_IFACE]["Connected"] = True

    def _reply(self, callback, error) -> None:
        GLib.idle_add(lambda: (callback(self, error), False)[1])

    def release(self, error: GLib.Error | None = None) -> None:
        """Répond au plus ancien appel asynchrone en attente."""
        _method, callback, own_error = self.pending.pop(0)
        self._reply(callback, error or own_error)

    def emit(self, member: str, path: str, params) -> None:
        for sub_id, (_iface, sub_member, sub_path, callback, ctx) in list(self.subs.items()):
            if sub_member != member or sub_path not in (None, path):
                continue

            def deliver(_data=None, sub_id=sub_id, callback=callback) -> bool:
                if sub_id in self.subs:
                    callback(self, "", path, "", member, mock.Mock(unpack=lambda: params))
                return False

            src = GLib.idle_source_new()
            src.set_callback(deliver)
            src.attach(ctx)

    def device_changed(self, path: str, **props) -> None:
        self.emit("PropertiesChanged", path, (DEVICE_IFACE, props, []))

    def device_added(self, path: str, **props) -> None:
        self.emit("InterfacesAdded", "/", (path, {DEVICE_IFACE: props}))

    def fail(self, method: str, name: str) -> None:
        def raise_error(_path) -> None:
            raise _error(name)
        self.hooks[method] = raise_error


class BleTestCase(unittest.TestCase):
    def setUp(self) -> None:
        self.bus = FakeBus()
        patcher = mock.patch.object(ble_client, "_get_bus", return_value=self.bus)
        patcher.start()
        self.addCleanup(patcher.stop)

    def pump(self, until=lambda: False, timeout: float = 2.0) -> bool:
        """Fait tourner la boucle principale jusqu'à la condition ou au délai."""
        ctx = GLib.MainContext.default()
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            while ctx.pending():
                ctx.iteration(False)
            if until():
                return True
            time.sleep(0.002)
        return until()

    def settle(self) -> None:
        self.pump(timeout=0.2)


class ScanTest(BleTestCase):
    def test_cached_but_absent_device_starts_discovery_and_is_not_returned(self) -> None:
        self.assertEqual(scan_devices(timeout_s=0.05), [])
        self.assertIn("StartDiscovery", self.bus.calls)
        self.assertIn("StopDiscovery", self.bus.calls)
        self.assertEqual(self.bus.subs, {})

    def test_cached_device_advertising_is_returned_with_cached_identity(self) -> None:
        # Le signal est déjà en file avant l'attente : le scan doit s'arrêter aussitôt.
        self.bus.hooks["StartDiscovery"] = lambda _p: self.bus.device_changed(STEVIE, RSSI=-50)
        start = time.monotonic()
        found = scan_devices(timeout_s=5.0)
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertEqual([(d.path, d.name, d.rssi) for d in found], [(STEVIE, "Philips TAV3000", -50)])

    def test_match_during_wait_stops_scan(self) -> None:
        self.bus.hooks["StartDiscovery"] = lambda _p: threading.Timer(
            0.1, self.bus.device_changed, (STEVIE,), {"RSSI": -60}
        ).start()
        start = time.monotonic()
        self.assertEqual(len(scan_devices(timeout_s=5.0)), 1)
        self.assertLess(time.monotonic() - start, 1.0)

    def test_new_device_and_late_name(self) -> None:
        del self.bus.objects[STEVIE]

        def announce(_path) -> None:
            self.bus.device_added(STEVIE, Address="AA:BB:CC:DD:EE:FF")
            self.bus.device_changed(STEVIE, Name="Philips TAV3000")

        self.bus.hooks["StartDiscovery"] = announce
        start = time.monotonic()
        found = scan_devices(timeout_s=5.0)
        self.assertLess(time.monotonic() - start, 1.0)
        self.assertTrue(found[0].is_philips_match)

    def test_unrelated_property_change_is_not_a_sighting(self) -> None:
        self.bus.hooks["StartDiscovery"] = lambda _p: self.bus.device_changed(STEVIE, Paired=True)
        self.assertEqual(scan_devices(timeout_s=0.05), [])

    def test_connected_match_returns_without_discovery(self) -> None:
        self.bus.objects[STEVIE][DEVICE_IFACE]["Connected"] = True
        self.assertEqual([d.path for d in scan_devices(timeout_s=5.0)], [STEVIE])
        self.assertNotIn("StartDiscovery", self.bus.calls)
        self.assertEqual(self.bus.subs, {})

    def test_connected_non_match_does_not_stop_scan(self) -> None:
        self.bus.objects[OTHER] = {DEVICE_IFACE: {"Address": "11:22:33:44:55:66", "Name": "Casque", "Connected": True}}
        self.assertEqual([d.path for d in scan_devices(timeout_s=0.05)], [OTHER])
        self.assertIn("StartDiscovery", self.bus.calls)

    def test_discovery_in_progress_listens_without_stopping_it(self) -> None:
        def busy(_path) -> None:
            self.bus.device_changed(STEVIE, RSSI=-50)
            raise _error("InProgress")

        self.bus.hooks["StartDiscovery"] = busy
        self.assertEqual([d.path for d in scan_devices(timeout_s=5.0)], [STEVIE])
        self.assertNotIn("StopDiscovery", self.bus.calls)

    def test_start_failure_is_reported_and_cleaned(self) -> None:
        self.bus.fail("StartDiscovery", "NotReady")
        with self.assertRaises(GLib.Error):
            scan_devices(timeout_s=1.0)
        self.assertEqual(self.bus.subs, {})

    def test_scan_async_reports_on_main_loop(self) -> None:
        results: list = []
        self.bus.objects[STEVIE][DEVICE_IFACE]["Connected"] = True
        scan_async(1.0, lambda d: results.append((threading.current_thread(), len(d))) or True, self.fail)
        self.assertTrue(self.pump(lambda: bool(results)))
        self.settle()
        self.assertEqual(results, [(threading.main_thread(), 1)])


class ConnectionTest(BleTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.lost: list = []
        self.client = StevieBleClient(on_disconnect=lambda: self.lost.append(1))
        self.connected: list = []
        self.errors: list = []

    def connect_async(self) -> None:
        self.client.connect_async(STEVIE, lambda: self.connected.append(1), self.errors.append, timeout_s=0.2)

    def assert_idle_state(self) -> None:
        self.assertFalse(self.client.is_connected)
        self.assertIsNone(self.client.char_path)
        self.assertIsNone(self.client.device_path)
        self.assertEqual(self.bus.subs, {})

    def test_connect_async_then_link_loss(self) -> None:
        self.connect_async()
        self.assertTrue(self.pump(lambda: bool(self.connected)))
        self.assertTrue(self.client.is_connected)
        self.assertFalse(self.client.was_already_connected)
        self.assertEqual(self.client.char_mtu, 517)
        self.bus.device_changed(STEVIE, Connected=False)
        self.assertTrue(self.pump(lambda: bool(self.lost)))
        self.assert_idle_state()
        self.assertNotIn("Disconnect", self.bus.calls)

    def test_was_already_connected(self) -> None:
        self.bus.objects[STEVIE][DEVICE_IFACE]["Connected"] = True
        self.client.connect(STEVIE)
        self.assertTrue(self.client.was_already_connected)
        self.assertNotIn("Connect", self.bus.calls)
        self.client.disconnect(close_link=not self.client.was_already_connected)
        self.assertEqual(self.bus.calls, ["StartNotify", "StopNotify"])
        self.assert_idle_state()

    def test_disconnect_closes_link_synchronously_by_default(self) -> None:
        self.client.connect(STEVIE)
        self.client.disconnect()
        self.assertEqual(self.bus.calls[-2:], ["StopNotify", "Disconnect"])
        self.assert_idle_state()
        self.client.disconnect()
        self.assertEqual(self.bus.calls.count("Disconnect"), 1)

    def test_disconnect_with_callback_does_not_wait(self) -> None:
        self.client.connect(STEVIE)
        self.bus.hold = {"StopNotify", "Disconnect"}
        done: list = []
        self.client.disconnect(on_done=lambda: done.append(1))
        self.assert_idle_state()
        self.assertEqual(self.bus.calls[-2:], ["StopNotify", "Disconnect"])
        self.bus.release()
        self.settle()
        self.assertEqual(done, [])
        self.bus.release(_error("NotConnected"))
        self.assertTrue(self.pump(lambda: bool(done)))
        self.client.disconnect(on_done=lambda: done.append(2))
        self.assertTrue(self.pump(lambda: done == [1, 2]))

    def test_sync_start_notify_failure_closes_opened_link(self) -> None:
        self.bus.fail("StartNotify", "Failed")
        with self.assertRaises(GLib.Error):
            self.client.connect(STEVIE)
        self.assertEqual(self.bus.calls[-1], "Disconnect")
        self.assert_idle_state()

    def test_async_failure_keeps_preexisting_link(self) -> None:
        self.bus.objects[STEVIE][DEVICE_IFACE]["Connected"] = True
        self.bus.fail("StartNotify", "Failed")
        self.connect_async()
        self.assertTrue(self.pump(lambda: bool(self.errors)))
        self.assertNotIn("Disconnect", self.bus.calls)
        self.assert_idle_state()

    def test_async_connect_failure_reports_after_link_closed(self) -> None:
        self.bus.fail("Connect", "Failed")
        self.bus.hold = {"Disconnect"}
        self.connect_async()
        self.assertTrue(self.pump(lambda: bool(self.bus.pending)))
        self.settle()
        self.assertEqual(self.errors, [])
        self.bus.release()
        self.assertTrue(self.pump(lambda: bool(self.errors)))
        self.assertEqual((len(self.errors), self.connected), (1, []))
        self.assert_idle_state()

    def test_connect_owned_by_another_program_is_not_cancelled(self) -> None:
        for name in ("InProgress", "AlreadyConnected"):
            with self.subTest(name):
                self.bus.calls.clear()
                self.errors.clear()
                self.bus.fail("Connect", name)
                with self.assertRaisesRegex(GLib.Error, name):
                    self.client.connect(STEVIE)
                self.connect_async()
                self.assertTrue(self.pump(lambda: bool(self.errors)))
                self.assertIn(name, str(self.errors[0]))
                self.assertEqual(self.bus.calls, ["Connect", "Connect"])
                self.assert_idle_state()

    def test_local_abort_is_retried(self) -> None:
        failures = [_error("Failed: le-connection-abort-by-local")] * 2

        def abort(_path) -> None:
            if failures:
                raise failures.pop()

        self.bus.hooks["Connect"] = abort
        with mock.patch.object(ble_client, "CONNECT_RETRY_DELAY_S", 0.01):
            self.client.connect(STEVIE)
        self.assertEqual(self.bus.calls, ["Connect"] * 3 + ["StartNotify"])

    def test_local_abort_retries_are_bounded(self) -> None:
        self.bus.fail("Connect", "Failed: le-connection-abort-by-local")
        with mock.patch.object(ble_client, "CONNECT_RETRY_DELAY_S", 0.01):
            with self.assertRaisesRegex(GLib.Error, "abort-by-local"):
                self.client.connect(STEVIE)
        self.assertEqual(self.bus.calls.count("Connect"), ble_client.CONNECT_ATTEMPTS)
        self.assert_idle_state()

    def test_abort_caused_by_our_disconnect_does_not_reconnect(self) -> None:
        self.bus.fail("Connect", "Failed: le-connection-abort-by-local")
        with mock.patch.object(ble_client, "CONNECT_RETRY_DELAY_S", 0.1):
            self.client.connect_async(STEVIE, lambda: None, self.errors.append, timeout_s=2.0)
            self.assertTrue(self.pump(lambda: "Connect" in self.bus.calls))
            self.client.disconnect()
            time.sleep(0.3)
            self.settle()
        self.assertEqual(self.bus.calls.count("Connect"), 1)
        self.assertEqual(self.errors, [])

    def test_disconnect_if_unused(self) -> None:
        for notifying, closes in ((True, False), (False, True)):
            with self.subTest(notifying=notifying):
                self.bus.objects[CHAR][GATT_CHAR_IFACE]["Notifying"] = notifying
                self.client.connect(STEVIE)
                self.bus.calls.clear()
                self.client.disconnect_if_unused()
                self.assertEqual(self.bus.calls, ["StopNotify"] + ["Disconnect"] * closes)
                self.assert_idle_state()

    def test_joined_program_is_detected(self) -> None:
        self.bus.objects[STEVIE][DEVICE_IFACE]["Connected"] = True
        for notifying in (True, False):
            with self.subTest(notifying=notifying):
                self.bus.objects[CHAR][GATT_CHAR_IFACE]["Notifying"] = notifying
                self.client.connect(STEVIE)
                self.assertEqual(self.client.joined_program, notifying)

    def test_disconnect_is_repeated_if_link_stays_open(self) -> None:
        self.client.connect(STEVIE)
        self.bus.hooks["Disconnect"] = lambda _p: self.bus.objects[STEVIE][DEVICE_IFACE].update(Connected=True)
        self.client.disconnect()
        self.assertEqual(self.bus.calls.count("Disconnect"), 2)

    def test_own_connect_timeout_is_cancelled(self) -> None:
        def time_out(_path) -> None:
            raise GLib.Error("Le délai d'attente est dépassé", "g-io-error-quark", 24)

        self.bus.hooks["Connect"] = time_out
        with self.assertRaises(GLib.Error):
            self.client.connect(STEVIE)
        self.assertEqual(self.bus.calls, ["Connect", "Disconnect"])
        self.assert_idle_state()

    def test_unresolved_services_and_missing_characteristic(self) -> None:
        self.bus.objects[STEVIE][DEVICE_IFACE]["ServicesResolved"] = False
        with self.assertRaisesRegex(RuntimeError, "Délai dépassé"):
            self.client.connect(STEVIE, timeout_s=0.05)
        self.assert_idle_state()
        self.bus.objects[STEVIE][DEVICE_IFACE]["ServicesResolved"] = True
        del self.bus.objects[CHAR]
        with self.assertRaisesRegex(RuntimeError, "introuvable"):
            self.client.connect(STEVIE)
        self.assert_idle_state()
        self.assertEqual(self.bus.calls.count("Disconnect"), 2)

    def test_services_resolved_during_wait(self) -> None:
        self.bus.objects[STEVIE][DEVICE_IFACE]["ServicesResolved"] = False
        self.bus.hooks["Connect"] = lambda _p: threading.Timer(
            0.1, self.bus.device_changed, (STEVIE,), {"ServicesResolved": True}
        ).start()
        self.client.connect(STEVIE, timeout_s=3.0)
        self.assertTrue(self.client.is_connected)

    def test_link_lost_while_enabling_notifications(self) -> None:
        self.bus.hold = {"StartNotify"}
        self.connect_async()
        self.assertTrue(self.pump(lambda: bool(self.bus.pending)))
        self.bus.device_changed(STEVIE, Connected=False)
        self.assertTrue(self.pump(lambda: bool(self.errors)))
        self.bus.release()
        self.settle()
        self.assertEqual((len(self.errors), self.connected, self.lost), (1, [], []))
        self.assert_idle_state()

    def test_disconnect_during_connection_silences_callbacks(self) -> None:
        self.bus.hold = {"StartNotify"}
        self.connect_async()
        self.assertTrue(self.pump(lambda: bool(self.bus.pending)))
        self.client.disconnect()
        self.assertIn("Disconnect", self.bus.calls)
        self.bus.release()
        self.settle()
        self.assertEqual((self.errors, self.connected), ([], []))
        self.assert_idle_state()


class ConnectionTimingTest(BleTestCase):
    """Délais d'une connexion à l'appareil en cache, sur une horloge simulée."""

    def setUp(self) -> None:
        super().setUp()
        self.now = 100.0
        self.connect_s = 1.0
        self.services_s: float | None = 1.0  # après la liaison ; None : jamais prêts
        self.during_wait = lambda: None
        self.bus.objects[STEVIE][DEVICE_IFACE]["ServicesResolved"] = False
        self.bus.hooks["Connect"] = self._slow_connect
        for name, value in (
            ("time", mock.Mock(monotonic=lambda: self.now, sleep=self._advance)), ("_run_until", self._run_until),
        ):
            patcher = mock.patch.object(ble_client, name, value)
            patcher.start()
            self.addCleanup(patcher.stop)
        self.client = StevieBleClient()

    def _advance(self, seconds: float) -> None:
        self.now += seconds

    def _slow_connect(self, _path) -> None:
        allowed = self.bus.timeouts["Connect"][-1] / 1000
        self._advance(min(allowed, self.connect_s))
        if self.connect_s > allowed:
            raise GLib.Error("Le délai d'attente est dépassé", "g-io-error-quark", 24)

    def _run_until(self, ctx, timeout_s, is_done) -> None:
        if is_done():
            return
        self.during_wait()
        if self.services_s is None or self.services_s > timeout_s:
            self._advance(max(0.0, timeout_s))
        else:
            self._advance(self.services_s)
            self.bus.device_changed(STEVIE, ServicesResolved=True)
        while not is_done() and ctx.pending():
            ctx.iteration(False)

    def connect_cached(self) -> float:
        """Durée simulée de la connexion, réussie ou non."""
        start = self.now
        try:
            self.client.connect(
                STEVIE, timeout_s=ble_client.CACHED_TIMEOUT_S, link_timeout_s=ble_client.CACHED_LINK_TIMEOUT_S
            )
        except (GLib.Error, RuntimeError):
            pass
        return self.now - start

    def test_turntable_off_gives_up_after_the_link_limit(self) -> None:
        self.connect_s = 60.0
        self.assertAlmostEqual(self.connect_cached(), 8.0, places=2)
        self.assertEqual(self.bus.calls, ["Connect", "Disconnect"])

    def test_slow_link_keeps_time_for_its_services(self) -> None:
        self.connect_s, self.services_s = 7.0, 5.0
        self.assertAlmostEqual(self.connect_cached(), 12.0, places=2)
        self.assertTrue(self.client.is_connected)

    def test_total_timeout_is_shared(self) -> None:
        self.connect_s, self.services_s = 7.0, None
        self.assertAlmostEqual(self.connect_cached(), 15.0, places=2)
        self.assertFalse(self.client.is_connected)
        self.assertEqual(self.bus.calls, ["Connect", "Disconnect"])

    def test_link_limit_is_optional(self) -> None:
        self.connect_s = 12.0
        self.client.connect(STEVIE, timeout_s=15.0)
        self.assertTrue(self.client.is_connected)

    def _cancelled_attempt(self) -> None:
        """Mène à terme une tentative annulée : aucun rappel, aucun lien ni abonnement restant."""
        outcome: list = []
        thread_done = threading.Event()
        finished = ble_client._idle_call

        def idle_call(*args) -> None:
            finished(*args)
            thread_done.set()

        with mock.patch.object(ble_client, "_idle_call", idle_call):
            self.client.connect_async(STEVIE, lambda: outcome.append("connecté"), outcome.append)
            self.assertTrue(thread_done.wait(5))
        ctx = GLib.MainContext.default()
        while ctx.pending():
            ctx.iteration(False)
        self.assertEqual(outcome, [])
        self.assertFalse(self.bus.objects[STEVIE][DEVICE_IFACE]["Connected"])
        self.assertNotIn("StartNotify", self.bus.calls)
        self.assertEqual(self.bus.subs, {})

    def test_disconnect_before_link_request_never_connects(self) -> None:
        def cancel(prop: str) -> None:
            if prop == "Connected" and "Connect" not in self.bus.calls:
                self.bus.on_get = lambda _prop: None
                self.client.disconnect()

        self.bus.on_get = cancel
        self._cancelled_attempt()
        self.assertNotIn("Connect", self.bus.calls)

    def test_disconnect_during_link_request_closes_it(self) -> None:
        waits: list = []
        self.during_wait = lambda: waits.append(1)

        def cancelled_but_succeeds(_path) -> None:
            self.client.disconnect()

        self.bus.hooks["Connect"] = cancelled_but_succeeds
        self._cancelled_attempt()
        self.assertEqual((self.bus.calls[-1], waits), ("Disconnect", []))

    def test_disconnect_while_waiting_for_services(self) -> None:
        self.during_wait = self.client.disconnect
        self._cancelled_attempt()

    def test_link_lost_before_the_subscription(self) -> None:
        self.services_s = None

        def lose_link(prop: str) -> None:
            if prop == "Connected" and "Connect" in self.bus.calls:
                self.bus.objects[STEVIE][DEVICE_IFACE]["Connected"] = False

        self.bus.on_get = lose_link
        start = self.now
        with self.assertRaisesRegex(RuntimeError, "perdue"):
            self.client.connect(STEVIE)
        self.assertLess(self.now - start, 2.0)


class ReceptionTest(BleTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.raw: list = []
        self.packets: list = []
        self.client = StevieBleClient(on_packet=self.packets.append, on_raw=self.raw.append)
        self.assertFalse(self.client.joined_program)
        self.client.connect(STEVIE)

    def notify(self, iface: str = GATT_CHAR_IFACE, **props) -> None:
        self.bus.emit("PropertiesChanged", CHAR, (iface, props, []))
        self.settle()

    def test_frame_split_over_notifications(self) -> None:
        first, second = build_frame(1, 2, 34, data_l=12), build_frame(1, 2, 36, 1)
        self.notify(Value=list(first[:5]))
        self.assertEqual(self.packets, [])
        self.notify(Value=list(first[5:] + second))
        self.assertEqual([p.raw for p in self.packets], [first, second])
        self.assertEqual(b"".join(self.raw), first + second)

    def test_other_changes_are_ignored(self) -> None:
        frame = list(build_frame(1, 2, 34, data_l=12))
        self.notify(Notifying=True)
        self.notify(iface=DEVICE_IFACE, Value=frame)
        self.assertEqual((self.raw, self.packets), ([], []))

    def test_partial_frame_is_forgotten_with_the_connection(self) -> None:
        frame = build_frame(1, 2, 34, data_l=12)
        self.notify(Value=list(frame[:5]))
        self.client.disconnect()
        self.client.connect(STEVIE)
        self.notify(Value=list(frame))
        self.assertEqual([p.raw for p in self.packets], [frame])


class RunUntilTest(unittest.TestCase):
    def test_elapsed_timeout_returns_at_once(self) -> None:
        start = time.monotonic()
        ble_client._run_until(GLib.MainContext.new(), -2.0, lambda: False)
        self.assertLess(time.monotonic() - start, 1.0)


class WriteQueueTest(BleTestCase):
    def setUp(self) -> None:
        super().setUp()
        self.client = StevieBleClient()
        self.errors: list = []
        self.client.set_write_error_handler(self.errors.append)
        self.client.connect(STEVIE)
        self.bus.hold = {"WriteValue"}

    def test_one_write_in_flight_in_order_with_gap_after_reply(self) -> None:
        for frame in (b"a", b"b", b"c"):
            self.client.enqueue_write(frame)
        self.assertEqual(self.bus.writes, [])
        self.assertTrue(self.pump(lambda: self.bus.writes == [b"a"]))
        self.pump(timeout=0.25)
        self.assertEqual(self.bus.writes, [b"a"])  # pas de réponse : la boucle tourne, la file attend
        self.bus.release()
        start = time.monotonic()
        self.assertTrue(self.pump(lambda: len(self.bus.writes) == 2))
        self.assertGreaterEqual(time.monotonic() - start, 0.06)
        self.bus.release()
        self.assertTrue(self.pump(lambda: self.bus.writes == [b"a", b"b", b"c"]))

    def test_error_is_reported_and_queue_continues(self) -> None:
        self.client.enqueue_write(b"a")
        self.client.enqueue_write(b"b")
        self.pump(lambda: bool(self.bus.pending))
        self.bus.release(_error("Failed"))
        self.assertTrue(self.pump(lambda: self.bus.writes == [b"a", b"b"]))
        self.assertEqual(len(self.errors), 1)

    def test_queue_continues_even_if_error_handler_raises(self) -> None:
        self.client.set_write_error_handler(mock.Mock(side_effect=ValueError("test")))
        self.client.enqueue_write(b"a")
        self.client.enqueue_write(b"b")
        self.pump(lambda: bool(self.bus.pending))
        _method, callback, _err = self.bus.pending.pop(0)
        with self.assertRaises(ValueError):
            callback(self.bus, _error("Failed"))
        self.assertTrue(self.pump(lambda: self.bus.writes == [b"a", b"b"]))

    def test_late_reply_after_pause(self) -> None:
        self.client.enqueue_write(b"a")
        self.client.enqueue_write(b"b")
        self.pump(lambda: bool(self.bus.pending))
        self.client.set_queue_paused(True)
        self.client.enqueue_write(b"ignored")
        self.client.set_queue_paused(False)
        self.client.enqueue_write(b"new")
        self.pump(timeout=0.15)
        self.assertEqual(self.bus.writes, [b"a"])  # toujours une seule écriture en vol
        self.bus.release(_error("Failed"))
        self.assertTrue(self.pump(lambda: self.bus.writes == [b"a", b"new"]))
        self.assertEqual(self.errors, [])

    def test_late_reply_after_disconnect(self) -> None:
        self.client.enqueue_write(b"a")
        self.client.enqueue_write(b"b")
        self.pump(lambda: bool(self.bus.pending))
        self.client.disconnect()
        self.bus.release(_error("Failed"))
        self.settle()
        self.assertEqual((self.bus.writes, self.errors), ([b"a"], []))

    def test_late_reply_after_reconnection_does_not_touch_new_queue(self) -> None:
        self.client.enqueue_write(b"a")
        self.pump(lambda: bool(self.bus.pending))
        self.client.disconnect()
        self.client.connect(STEVIE)
        self.client.enqueue_write(b"b")
        self.client.enqueue_write(b"c")
        self.pump(lambda: len(self.bus.pending) == 2)
        self.bus.release(_error("Failed"))  # réponse de l'ancienne connexion
        self.pump(timeout=0.2)
        self.assertEqual((self.bus.writes, self.errors), ([b"a", b"b"], []))
        self.bus.release()
        self.assertTrue(self.pump(lambda: self.bus.writes == [b"a", b"b", b"c"]))

    def test_write_async_callbacks(self) -> None:
        self.bus.hold = set()
        log: list = []
        self.client.write_async(b"x", on_done=lambda: log.append("ok"), on_error=log.append)
        self.assertEqual(log, [])
        self.assertTrue(self.pump(lambda: log == ["ok"]))
        self.client.disconnect()
        self.client.write_async(b"y", on_done=lambda: log.append("ok"), on_error=log.append)
        self.assertTrue(self.pump(lambda: len(log) == 2))
        self.assertIsInstance(log[1], RuntimeError)

    def test_sync_write_waits_for_operation_in_progress(self) -> None:
        attempts: list = []

        def busy_twice(_path) -> None:
            attempts.append(1)
            if len(attempts) < 3:
                raise _error("InProgress")

        self.bus.hooks["WriteValue"] = busy_twice
        self.client.write(b"x")
        self.assertEqual(len(attempts), 3)
        self.bus.fail("WriteValue", "Failed")
        with self.assertRaises(GLib.Error):
            self.client.write(b"x")


class ConnectionFlowTest(BleTestCase):
    """Enchaînement de ui/connection.py, sans fenêtre."""

    def setUp(self) -> None:
        super().setUp()
        try:
            import gi

            gi.require_version("Gtk", "4.0")
            gi.require_version("Adw", "1")
            from philips_stevie.ui import connection
        except (ImportError, ValueError) as exc:  # ValueError : espace de noms GTK absent
            self.skipTest(f"GTK 4 ou Libadwaita absent : {exc}")

        class FakeWindow(connection.ConnectionMixin):
            def __getattr__(self, name: str):
                value = mock.MagicMock()
                setattr(self, name, value)
                return value

        self.win = FakeWindow()
        self.win._busy = False
        self.win.config.last_mac = None
        self.win.config.device_id = "test-device"
        self.win.ota.is_active = False
        self.win.ota.handle_disconnect.return_value = False
        self.win.client = StevieBleClient(on_disconnect=self.win._on_ble_disconnect)
        self.help = self.win._show_pairing_help_dialog = mock.Mock()

    def test_unreachable_cached_device_falls_back_to_scan(self) -> None:
        attempts: list = []

        def fail_first(_path) -> None:
            attempts.append(1)
            if len(attempts) == 1:
                raise _error("Failed")

        self.bus.hooks["Connect"] = fail_first
        self.bus.hooks["StartDiscovery"] = lambda _p: self.bus.device_changed(STEVIE, RSSI=-50)
        self.win._start_connect_flow()
        self.win._start_connect_flow()  # sans effet : un cycle est déjà en cours
        self.assertTrue(self.pump(lambda: self.win.client.is_connected))
        self.assertEqual(len(attempts), 2)
        self.assertEqual(self.bus.calls.count("StartDiscovery"), 1)
        self.assertFalse(self.win._connect_flow_active or self.win._busy)

    def test_connect_error_is_shown_when_scan_finds_nothing(self) -> None:
        # La connexion rapide échoue, puis le scan ne retrouve pas la platine : on affiche
        # la vraie cause (erreur Bluetooth), pas un trompeur « introuvable ».
        self.bus.fail("Connect", "Failed")
        with mock.patch("philips_stevie.ui.connection.scan_async") as scan:
            self.win._start_connect_flow()
            self.assertTrue(self.pump(lambda: scan.called))
            scan.call_args.kwargs["on_done"]([])
        self.help.assert_not_called()
        self.win._toast.assert_called_once()
        self.assertFalse(self.win._connect_flow_active or self.win._busy)

    def test_nothing_found_without_prior_error_shows_help(self) -> None:
        # Sans erreur de connexion préalable (aucun appareil en cache), une platine
        # introuvable reste traitée par l'aide à l'association.
        self.win._last_connect_error = None
        with mock.patch("philips_stevie.ui.connection.scan_async") as scan:
            self.win._start_scan_flow()
            self.assertTrue(self.pump(lambda: scan.called))
            scan.call_args.kwargs["on_done"]([])
        self.help.assert_called_once()
        self.assertFalse(self.win._connect_flow_active or self.win._busy)

    def test_disconnect_button_stays_busy_until_link_closed(self) -> None:
        self.win.client.connect(STEVIE)
        self.bus.hold = {"Disconnect"}
        self.win._on_connect_clicked(None)
        self.settle()
        self.assertTrue(self.win._busy)
        self.bus.release()
        self.assertTrue(self.pump(lambda: not self.win._busy))
        self.win._toast.assert_called_once_with("Déconnecté de la platine.")


if __name__ == "__main__":
    unittest.main()
