"""Zero-dependency BlueZ D-Bus BLE GATT client using PyGObject (Gio + GLib)."""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
import threading
import time
from typing import Callable

from gi.repository import Gio, GLib

from .config import CONFIG_PATH, DEFAULT_EQ_PRESETS, ConfigStore  # noqa: F401  (compatibilité)
from .i18n import _
from .protocol import (
    CHAR_UUID,
    DEVICE_NAME_PATTERNS,
    SERVICE_UUID,
    FrameAccumulator,
    Packet,
    parse_frame,
)

BLUEZ_BUS = "org.bluez"
OBJ_MGR_IFACE = "org.freedesktop.DBus.ObjectManager"
PROPS_IFACE = "org.freedesktop.DBus.Properties"
ADAPTER_IFACE = "org.bluez.Adapter1"
DEVICE_IFACE = "org.bluez.Device1"
GATT_SERVICE_IFACE = "org.bluez.GattService1"
GATT_CHAR_IFACE = "org.bluez.GattCharacteristic1"

# Échec passager fréquent avec la vraie platine (environ une ouverture sur quatre).
CONNECT_ATTEMPTS = 3
CONNECT_RETRY_DELAY_S = 0.5
# Appareil en cache : délai total (liaison et services), et plafond de la liaison seule. Platine
# éteinte, la recherche commence donc vite ; platine lente, il reste du temps pour ses services.
CACHED_TIMEOUT_S = 15.0
CACHED_LINK_TIMEOUT_S = 8.0


@dataclass
class DiscoveredDevice:
    path: str
    address: str
    name: str
    alias: str
    rssi: int | None
    uuids: list[str]
    connected: bool
    paired: bool

    @property
    def display_name(self) -> str:
        return self.name or self.alias or self.address

    @property
    def is_philips_match(self) -> bool:
        haystack = f"{self.name} {self.alias}"
        if any(pat.lower() in haystack.lower() for pat in DEVICE_NAME_PATTERNS):
            return True
        return any(u.lower() == SERVICE_UUID.lower() for u in self.uuids)


def _get_bus() -> Gio.DBusConnection:
    return Gio.bus_get_sync(Gio.BusType.SYSTEM, None)


def _get_managed_objects(bus: Gio.DBusConnection) -> dict:
    res = bus.call_sync(
        BLUEZ_BUS,
        "/",
        OBJ_MGR_IFACE,
        "GetManagedObjects",
        None,
        GLib.VariantType("(a{oa{sa{sv}}})"),
        Gio.DBusCallFlags.NONE,
        5000,
        None,
    )
    return res.unpack()[0]


def find_adapter(bus: Gio.DBusConnection | None = None) -> str:
    bus = bus or _get_bus()
    objects = _get_managed_objects(bus)
    for path, ifaces in objects.items():
        if ADAPTER_IFACE in ifaces:
            return path
    raise RuntimeError(_("No Bluetooth adapter (org.bluez.Adapter1) found."))


def _extract_device(path: str, props: dict) -> DiscoveredDevice:
    return DiscoveredDevice(
        path=path,
        address=str(props.get("Address", "")),
        name=str(props.get("Name", "")),
        alias=str(props.get("Alias", "")),
        rssi=props.get("RSSI"),
        uuids=[str(u) for u in props.get("UUIDs", [])],
        connected=bool(props.get("Connected", False)),
        paired=bool(props.get("Paired", False)),
    )


def list_known_devices(bus: Gio.DBusConnection | None = None) -> list[DiscoveredDevice]:
    bus = bus or _get_bus()
    objects = _get_managed_objects(bus)
    return [
        _extract_device(path, ifaces[DEVICE_IFACE])
        for path, ifaces in objects.items()
        if DEVICE_IFACE in ifaces
    ]


def find_cached_philips_device(
    preferred_mac: str | None = None,
    bus: Gio.DBusConnection | None = None,
) -> DiscoveredDevice | None:
    """Return a cached BlueZ device matching preferred_mac or Philips patterns."""
    known = list_known_devices(bus)
    if preferred_mac:
        target = preferred_mac.strip().lower()
        for dev in known:
            if dev.address.lower() == target:
                return dev
    for dev in known:
        if dev.is_philips_match:
            return dev
    return None


def _is_in_progress(err: GLib.Error) -> bool:
    return "InProgress" in str(err)


def _run_until(ctx: GLib.MainContext, timeout_s: float, is_done: Callable[[], bool]) -> None:
    """Fait tourner `ctx` jusqu'à ce que `is_done()` soit vrai ou que le délai expire.

    L'état est relu avant chaque attente : un signal reçu avant l'appel n'est jamais perdu.
    """
    expired = False

    def on_timeout(_data=None) -> bool:
        nonlocal expired
        expired = True
        return False

    timer_src = GLib.timeout_source_new(max(0, int(timeout_s * 1000)))
    timer_src.set_callback(on_timeout)
    timer_src.attach(ctx)
    try:
        while not expired and not is_done():
            ctx.iteration(True)
    finally:
        timer_src.destroy()


def _idle_call(func: Callable, *args) -> None:
    """Appelle `func` une seule fois sur la boucle GLib principale."""
    def run() -> bool:
        func(*args)
        return False

    GLib.idle_add(run)


# Propriétés de Device1 que BlueZ ne met à jour qu'à la réception d'une annonce radio.
ADVERT_PROPS = frozenset({"RSSI", "TxPower", "ManufacturerData", "ServiceData", "AdvertisingFlags", "AdvertisingData"})


def scan_devices(timeout_s: float = 10.0, stop_on_match: bool = True) -> list[DiscoveredDevice]:
    """Lance une vraie découverte BLE (bloquante, avec son propre MainContext).

    Ne renvoie que les appareils vus pendant ce scan ou actuellement connectés : le cache
    BlueZ contient aussi des appareils éteints ou hors de portée. Un appareil connecté
    n'émet plus d'annonces ; s'il correspond, il arrête donc le scan immédiatement.
    """
    bus = _get_bus()
    adapter_path = find_adapter(bus)
    devices: dict[str, DiscoveredDevice] = {}
    seen: set[str] = set()
    found_match = False

    def is_present(dev: DiscoveredDevice) -> bool:
        return dev.connected or dev.path in seen

    def check_match(dev: DiscoveredDevice) -> None:
        nonlocal found_match
        if stop_on_match and dev.is_philips_match and is_present(dev):
            found_match = True

    def record_device(path: str, props: dict) -> None:
        existing = devices.get(path)
        if existing is None:
            dev = _extract_device(path, props)
        else:
            dev = DiscoveredDevice(
                path=path,
                address=str(props.get("Address", existing.address)),
                name=str(props.get("Name", existing.name)),
                alias=str(props.get("Alias", existing.alias)),
                rssi=props.get("RSSI", existing.rssi),
                uuids=[str(u) for u in props.get("UUIDs", existing.uuids)],
                connected=bool(props.get("Connected", existing.connected)),
                paired=bool(props.get("Paired", existing.paired)),
            )
        devices[path] = dev
        check_match(dev)

    def on_interfaces_added(_conn, _sender, _obj_path, _iface, _signal, params) -> None:
        path, ifaces = params.unpack()
        if DEVICE_IFACE in ifaces:
            seen.add(path)
            record_device(path, ifaces[DEVICE_IFACE])

    def on_props_changed(_conn, _sender, obj_path, _iface, _signal, params) -> None:
        iface_name, changed, _invalidated = params.unpack()
        if iface_name == DEVICE_IFACE:
            if ADVERT_PROPS & changed.keys():
                seen.add(obj_path)
            record_device(obj_path, changed)

    ctx = GLib.MainContext.new()
    ctx.push_thread_default()
    subs: list[int] = []
    try:
        subs.append(bus.signal_subscribe(
            BLUEZ_BUS, OBJ_MGR_IFACE, "InterfacesAdded", "/",
            None, Gio.DBusSignalFlags.NONE, on_interfaces_added,
        ))
        subs.append(bus.signal_subscribe(
            BLUEZ_BUS, PROPS_IFACE, "PropertiesChanged", None,
            DEVICE_IFACE, Gio.DBusSignalFlags.NONE, on_props_changed,
        ))

        # Le cache fournit noms et UUID : une annonce ne signale que les propriétés modifiées.
        for dev in list_known_devices(bus):
            devices[dev.path] = dev
            check_match(dev)

        if not found_match:
            _discover(bus, adapter_path, ctx, timeout_s, lambda: found_match)
    finally:
        for sub in subs:
            bus.signal_unsubscribe(sub)
        ctx.pop_thread_default()

    return [dev for dev in devices.values() if is_present(dev)]


def _discover(
    bus: Gio.DBusConnection,
    adapter_path: str,
    ctx: GLib.MainContext,
    timeout_s: float,
    is_done: Callable[[], bool],
) -> None:
    """Active la découverte BlueZ, traite les signaux de `ctx`, puis l'arrête."""
    try:
        flt = GLib.Variant("(a{sv})", ({"Transport": GLib.Variant("s", "le")},))
        bus.call_sync(
            BLUEZ_BUS, adapter_path, ADAPTER_IFACE, "SetDiscoveryFilter",
            flt, None, Gio.DBusCallFlags.NONE, 3000, None,
        )
    except GLib.Error:
        pass

    started = False
    try:
        bus.call_sync(
            BLUEZ_BUS, adapter_path, ADAPTER_IFACE, "StartDiscovery",
            None, None, Gio.DBusCallFlags.NONE, 5000, None,
        )
        started = True
    except GLib.Error as err:
        # Découverte déjà en cours : on écoute ses résultats, sans l'arrêter à la fin.
        if not _is_in_progress(err):
            raise

    try:
        _run_until(ctx, timeout_s, is_done)
    finally:
        if started:
            try:
                bus.call_sync(
                    BLUEZ_BUS, adapter_path, ADAPTER_IFACE, "StopDiscovery",
                    None, None, Gio.DBusCallFlags.NONE, 3000, None,
                )
            except GLib.Error:
                pass


def scan_async(
    timeout_s: float,
    on_done: Callable[[list[DiscoveredDevice]], None],
    on_error: Callable[[Exception], None],
    stop_on_match: bool = True,
) -> None:
    """Run BLE scan in a daemon thread and invoke callbacks on the GLib main loop."""
    def worker() -> None:
        try:
            devices = scan_devices(timeout_s=timeout_s, stop_on_match=stop_on_match)
        except Exception as exc:
            _idle_call(on_error, exc)
            return
        _idle_call(on_done, devices)

    threading.Thread(target=worker, daemon=True).start()


RawCallback = Callable[[bytes], None]
PacketCallback = Callable[[Packet], None]

WRITE_GAP_MS = 70
WRITE_TIMEOUT_MS = 5000


@dataclass
class _LinkAttempt:
    """Ce qu'une tentative de connexion a fait du lien Device1."""

    already: bool = False  # lien établi avant la tentative
    opened: bool = False  # Connect demandé par la tentative : à refermer en cas d'échec


class StevieBleClient:
    """BlueZ D-Bus GATT client for Philips The Stevie (TAV3000) with paced write queue."""

    def __init__(
        self,
        on_packet: PacketCallback | None = None,
        on_raw: RawCallback | None = None,
        on_disconnect: Callable[[], None] | None = None,
    ) -> None:
        self.bus = _get_bus()
        self.device_path: str | None = None
        self.char_path: str | None = None
        self.char_flags: list[str] = []
        self.char_mtu: int | None = None
        self.on_packet = on_packet
        self.on_raw = on_raw
        self.on_disconnect = on_disconnect
        self._acc = FrameAccumulator()
        self._subs: list[int] = []
        self._notifying = False
        self._connected = False
        self._write_queue: deque[bytes] = deque()
        self._write_timer_id: int | None = None
        self._write_in_flight: object | None = None
        self._queue_gen = 0  # change quand la file est vidée
        self._conn_gen = 0  # change à chaque connexion, déconnexion ou perte du lien
        self._abort_pending: Callable[[Exception], None] | None = None
        self.was_already_connected = False
        self.joined_program = False  # lien partagé avec un autre programme (connect() seulement)
        self._queue_paused = False
        self._on_write_error: Callable[[Exception], None] | None = None

    @property
    def is_connected(self) -> bool:
        return self._connected and self.char_path is not None

    def set_queue_paused(self, paused: bool) -> None:
        """Pause/resume normal paced writes (used to give OTA exclusive GATT access)."""
        self._queue_paused = paused
        if paused:
            self._clear_write_queue()
        else:
            self._schedule_drain()

    def set_write_error_handler(self, handler: Callable[[Exception], None] | None) -> None:
        self._on_write_error = handler

    def _get_prop(self, path: str, iface: str, prop: str):
        res = self.bus.call_sync(
            BLUEZ_BUS,
            path,
            PROPS_IFACE,
            "Get",
            GLib.Variant("(ss)", (iface, prop)),
            GLib.VariantType("(v)"),
            Gio.DBusCallFlags.NONE,
            5000,
            None,
        )
        return res.unpack()[0]

    def _find_characteristic(self, device_path: str) -> tuple[str, dict] | None:
        objects = _get_managed_objects(self.bus)
        target_char = CHAR_UUID.lower()
        target_svc = SERVICE_UUID.lower()
        svc_paths = {
            path
            for path, ifaces in objects.items()
            if path.startswith(device_path + "/")
            and GATT_SERVICE_IFACE in ifaces
            and str(ifaces[GATT_SERVICE_IFACE].get("UUID", "")).lower() == target_svc
        }
        for path, ifaces in objects.items():
            if not path.startswith(device_path + "/"):
                continue
            props = ifaces.get(GATT_CHAR_IFACE)
            if props is None:
                continue
            if str(props.get("UUID", "")).lower() == target_char:
                svc = str(props.get("Service", ""))
                if not svc_paths or svc in svc_paths:
                    return path, props
        return None

    def _connect_device_blocking(
        self, device_path: str, timeout_s: float, link: _LinkAttempt, gen: int, link_timeout_s: float | None
    ) -> tuple[str, dict, int | None]:
        """Connect & wait for ServicesResolved using a thread-local MainContext.

        `timeout_s` vaut pour l'ensemble, `link_timeout_s` plafonne Connect seul. `gen` est la
        génération de la tentative : dès que disconnect() ou une autre connexion la remplace,
        plus rien n'est demandé à BlueZ.
        """
        deadline = time.monotonic() + timeout_s
        link.already = bool(self._get_prop(device_path, DEVICE_IFACE, "Connected"))
        self._check_attempt(gen)
        if not link.already:
            link.opened = True
            try:
                link_deadline = deadline
                if link_timeout_s is not None:
                    link_deadline = min(deadline, time.monotonic() + link_timeout_s)
                self._call_connect(device_path, link_deadline, gen)
            except GLib.Error as err:
                # Un autre programme se connecte ou vient de le faire : ce lien est le sien.
                # Tout autre échec, délai dépassé compris, laisse notre Connect à annuler.
                if _is_in_progress(err) or "AlreadyConnected" in str(err):
                    link.opened = False
                raise
            self._check_attempt(gen)
        self._wait_services_resolved(device_path, deadline)
        self._check_attempt(gen)

        found = self._find_characteristic(device_path)
        if found is None:
            raise RuntimeError(
                _("Characteristic {characteristic} (service {service}) not found on {device}.").format(
                    characteristic=CHAR_UUID, service=SERVICE_UUID, device=device_path
                )
            )
        char_path, props = found
        try:
            mtu = int(self._get_prop(char_path, GATT_CHAR_IFACE, "MTU"))
        except GLib.Error:
            mtu = None
        return char_path, props, mtu

    def _check_attempt(self, gen: int) -> None:
        """Arrête une tentative de connexion remplacée ou annulée."""
        if gen != self._conn_gen:
            raise RuntimeError(_("Could not connect."))

    def _call_connect(self, device_path: str, deadline: float, gen: int) -> None:
        """Device1.Connect, réessayé si la pile Bluetooth locale abandonne la tentative."""
        for attempt in range(1, CONNECT_ATTEMPTS + 1):
            remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
            try:
                self.bus.call_sync(
                    BLUEZ_BUS, device_path, DEVICE_IFACE, "Connect",
                    None, None, Gio.DBusCallFlags.NONE, remaining_ms, None,
                )
                return
            except GLib.Error as err:
                if (
                    "le-connection-abort-by-local" not in str(err)
                    or attempt == CONNECT_ATTEMPTS
                    or time.monotonic() + CONNECT_RETRY_DELAY_S >= deadline
                ):
                    raise
                time.sleep(CONNECT_RETRY_DELAY_S)
                # Notre propre disconnect() provoque la même erreur : ne pas se reconnecter ensuite.
                if gen != self._conn_gen:
                    raise

    def _wait_services_resolved(self, device_path: str, deadline: float) -> None:
        resolved = False
        lost = False

        def on_dev_props(_conn, _sender, _path, _iface, _signal, params) -> None:
            nonlocal resolved, lost
            iface_name, changed, _inv = params.unpack()
            if iface_name != DEVICE_IFACE:
                return
            if changed.get("ServicesResolved") is True:
                resolved = True
            if changed.get("Connected") is False:
                lost = True

        ctx = GLib.MainContext.new()
        ctx.push_thread_default()
        sub = None
        try:
            # Abonnement avant lecture : aucun changement ne peut passer entre les deux.
            sub = self.bus.signal_subscribe(
                BLUEZ_BUS, PROPS_IFACE, "PropertiesChanged", device_path,
                DEVICE_IFACE, Gio.DBusSignalFlags.NONE, on_dev_props,
            )
            if not self._get_prop(device_path, DEVICE_IFACE, "Connected"):
                lost = True  # lien coupé avant l'abonnement : aucun signal ne viendra
            elif self._get_prop(device_path, DEVICE_IFACE, "ServicesResolved"):
                return
            _run_until(ctx, deadline - time.monotonic(), lambda: resolved or lost)
        finally:
            if sub is not None:
                self.bus.signal_unsubscribe(sub)
            ctx.pop_thread_default()

        if lost:
            raise RuntimeError(_("Bluetooth connection lost while reading the Bluetooth LE services."))
        if not resolved:
            raise RuntimeError(_("Timed out while reading the Bluetooth LE services."))

    def _used_by_others(self, char_path: str) -> bool:
        """Vrai si un autre programme reçoit encore les notifications (à lire hors de nos propres notifications)."""
        try:
            return bool(self._get_prop(char_path, GATT_CHAR_IFACE, "Notifying"))
        except GLib.Error:
            return False

    def disconnect_if_unused(self) -> None:
        """Déconnexion synchrone qui garde le lien si un autre programme s'y est raccroché."""
        device_path, char_path = self.device_path, self.char_path
        self.disconnect(close_link=False)
        if device_path and not (char_path and self._used_by_others(char_path)):
            self._close_link_sync(device_path)

    def _close_link_sync(self, device_path: str) -> None:
        """Coupe le lien ; une seconde demande est faite s'il est encore ouvert après la première."""
        for _attempt in range(2):
            try:
                self.bus.call_sync(
                    BLUEZ_BUS, device_path, DEVICE_IFACE, "Disconnect",
                    None, None, Gio.DBusCallFlags.NONE, 3000, None,
                )
            except GLib.Error:
                pass
            try:
                if not self._get_prop(device_path, DEVICE_IFACE, "Connected"):
                    return
            except GLib.Error:
                return

    def _reset_state(self) -> None:
        """Oublie la connexion courante (état local seulement) et périme ses rappels."""
        self._conn_gen += 1
        self._connected = False
        self._notifying = False
        self._abort_pending = None
        self._clear_write_queue()
        self._write_in_flight = None
        self._cleanup_subs()
        self._acc.clear()
        self.device_path = None
        self.char_path = None
        self.char_flags = []
        self.char_mtu = None

    def _begin_connect(self, device_path: str) -> int:
        self._release_notify()
        self._reset_state()
        self.was_already_connected = False
        self.joined_program = False
        self.device_path = device_path
        return self._conn_gen

    def _attach_characteristic(self, device_path: str, char_path: str, props: dict, mtu: int | None) -> None:
        self.char_path = char_path
        self.char_flags = [str(f) for f in props.get("Flags", [])]
        self.char_mtu = mtu
        self._subs.append(self.bus.signal_subscribe(
            BLUEZ_BUS, PROPS_IFACE, "PropertiesChanged", char_path,
            GATT_CHAR_IFACE, Gio.DBusSignalFlags.NONE, self._on_char_props_changed,
        ))
        self._subs.append(self.bus.signal_subscribe(
            BLUEZ_BUS, PROPS_IFACE, "PropertiesChanged", device_path,
            DEVICE_IFACE, Gio.DBusSignalFlags.NONE, self._on_device_props_changed,
        ))

    def connect(self, device_path: str, timeout_s: float = 20.0, link_timeout_s: float | None = None) -> None:
        """Synchronous connect (for CLI probes)."""
        gen = self._begin_connect(device_path)
        link = _LinkAttempt()
        try:
            char_path, props, mtu = self._connect_device_blocking(device_path, timeout_s, link, gen, link_timeout_s)
            self.was_already_connected = link.already
            self.joined_program = link.already and self._used_by_others(char_path)
            self._attach_characteristic(device_path, char_path, props, mtu)
            self._notifying = True
            self.bus.call_sync(
                BLUEZ_BUS, char_path, GATT_CHAR_IFACE, "StartNotify",
                None, None, Gio.DBusCallFlags.NONE, 5000, None,
            )
        except BaseException:
            self.disconnect(close_link=link.opened)
            raise
        self._connected = True

    def connect_async(
        self,
        device_path: str,
        on_connected: Callable[[], None],
        on_error: Callable[[Exception], None],
        timeout_s: float = 20.0,
        link_timeout_s: float | None = None,
    ) -> None:
        """Non-blocking connect for GTK apps; callbacks run on GLib main loop.

        Si disconnect() ou une autre connexion remplace la tentative, aucun rappel n'est émis.
        """
        gen = self._begin_connect(device_path)
        link = _LinkAttempt()

        def fail(exc: Exception) -> None:
            # on_error attend la fermeture du lien : une nouvelle tentative trouverait
            # sinon un appareil encore « connecté » mais sur le point d'être coupé.
            def report() -> None:
                if self._conn_gen == failed_gen:
                    on_error(exc)

            failed_gen = self._conn_gen + 1  # disconnect() change de génération une fois
            self.disconnect(close_link=link.opened, on_done=report)

        def on_notify_reply(_bus, res) -> None:
            error: Exception | None = None
            try:
                self.bus.call_finish(res)
            except GLib.Error as exc:
                error = exc
            if gen != self._conn_gen:
                return
            if error is not None:
                fail(error)
                return
            self._abort_pending = None
            self._connected = True
            on_connected()

        def finish(result: tuple[str, dict, int | None] | None, error: Exception | None) -> None:
            if gen != self._conn_gen:
                # Tentative remplacée : refermer le lien ouvert, sauf si une autre s'en sert.
                if link.opened and self.device_path != device_path:
                    self._call_nowait(device_path, DEVICE_IFACE, "Disconnect")
                return
            self.was_already_connected = link.already
            if result is None:
                fail(error or RuntimeError(_("Could not connect.")))
                return
            char_path, props, mtu = result
            self._abort_pending = fail
            try:
                self._attach_characteristic(device_path, char_path, props, mtu)
                self._notifying = True
                self.bus.call(
                    BLUEZ_BUS, char_path, GATT_CHAR_IFACE, "StartNotify",
                    None, None, Gio.DBusCallFlags.NONE, 5000, None, on_notify_reply,
                )
            except Exception as exc:
                fail(exc)

        def worker() -> None:
            try:
                result = self._connect_device_blocking(device_path, timeout_s, link, gen, link_timeout_s)
            except Exception as exc:
                _idle_call(finish, None, exc)
                return
            _idle_call(finish, result, None)

        threading.Thread(target=worker, daemon=True).start()

    def _on_device_props_changed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        iface_name, changed, _inv = params.unpack()
        if iface_name != DEVICE_IFACE or changed.get("Connected") is not False:
            return
        if self._abort_pending is not None:
            self._abort_pending(RuntimeError(_("Bluetooth connection lost during setup.")))
            return
        self._reset_state()
        if self.on_disconnect:
            self.on_disconnect()

    def _on_char_props_changed(self, _conn, _sender, _path, _iface, _signal, params) -> None:
        iface_name, changed, _inv = params.unpack()
        if iface_name != GATT_CHAR_IFACE or "Value" not in changed:
            return
        chunk = bytes(changed["Value"])
        if self.on_raw:
            self.on_raw(chunk)
        for frame in self._acc.feed(chunk):
            if self.on_packet:
                self.on_packet(parse_frame(frame))

    def _write_request(self, data: bytes) -> tuple[str, GLib.Variant]:
        char_path = self.char_path
        if not char_path:
            raise RuntimeError(_("Not connected to the turntable."))
        write_type = "request"
        if "write" not in self.char_flags and "write-without-response" in self.char_flags:
            write_type = "command"
        return char_path, GLib.Variant("(aya{sv})", (list(data), {"type": GLib.Variant("s", write_type)}))

    def write(self, data: bytes) -> None:
        """Écriture synchrone (5 s max), utilisable depuis un thread de travail."""
        deadline = time.monotonic() + WRITE_TIMEOUT_MS / 1000
        while True:
            char_path, params = self._write_request(data)
            remaining_ms = max(1, int((deadline - time.monotonic()) * 1000))
            try:
                self.bus.call_sync(
                    BLUEZ_BUS, char_path, GATT_CHAR_IFACE, "WriteValue",
                    params, None, Gio.DBusCallFlags.NONE, remaining_ms, None,
                )
                return
            except GLib.Error as err:
                # Une écriture asynchrone de la file peut encore être en vol (début d'OTA).
                if not _is_in_progress(err) or time.monotonic() + 0.03 >= deadline:
                    raise
            time.sleep(0.03)

    def write_async(
        self,
        data: bytes,
        on_done: Callable[[], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
    ) -> None:
        """Écriture non bloquante ; un seul des deux rappels est émis, sur la boucle principale."""
        def on_reply(_bus, res) -> None:
            try:
                self.bus.call_finish(res)
            except GLib.Error as exc:
                if on_error:
                    on_error(exc)
                return
            if on_done:
                on_done()

        try:
            char_path, params = self._write_request(data)
            self.bus.call(
                BLUEZ_BUS, char_path, GATT_CHAR_IFACE, "WriteValue",
                params, None, Gio.DBusCallFlags.NONE, WRITE_TIMEOUT_MS, None, on_reply,
            )
        except Exception as exc:
            if on_error:
                _idle_call(on_error, exc)

    def enqueue_write(self, data: bytes) -> None:
        """Queue a BLE write to be sent cleanly paced (70 ms gap) on the main loop."""
        if not self.is_connected or self._queue_paused:
            return
        self._write_queue.append(data)
        self._schedule_drain()

    def _schedule_drain(self) -> None:
        if (
            self._write_queue
            and self._write_timer_id is None
            and self._write_in_flight is None
            and self.is_connected
            and not self._queue_paused
        ):
            self._write_timer_id = GLib.timeout_add(WRITE_GAP_MS, self._drain_write_queue)

    def _drain_write_queue(self) -> bool:
        self._write_timer_id = None
        if (
            not self._write_queue
            or self._write_in_flight is not None
            or not self.is_connected
            or self._queue_paused
        ):
            return False
        token = self._write_in_flight = object()
        gen = self._queue_gen

        def finished(exc: Exception | None = None) -> None:
            if self._write_in_flight is not token:
                return  # connexion terminée ou remplacée depuis
            self._write_in_flight = None
            try:
                # Après une pause, l'échec d'une ancienne trame n'intéresse plus personne.
                if exc is not None and gen == self._queue_gen and self._on_write_error:
                    self._on_write_error(exc)
            finally:
                self._schedule_drain()

        self.write_async(self._write_queue.popleft(), on_done=finished, on_error=finished)
        return False

    def _clear_write_queue(self) -> None:
        self._queue_gen += 1
        self._write_queue.clear()
        if self._write_timer_id is not None:
            GLib.source_remove(self._write_timer_id)
            self._write_timer_id = None

    def _cleanup_subs(self) -> None:
        for sub in self._subs:
            self.bus.signal_unsubscribe(sub)
        self._subs.clear()

    def _call_nowait(self, path: str, iface: str, method: str, on_reply: Callable[[], None] | None = None) -> None:
        """Appel sans argument ni attente ; une erreur est ignorée (lien déjà coupé, etc.)."""
        def on_result(_bus, res) -> None:
            try:
                self.bus.call_finish(res)
            except GLib.Error:
                pass
            if on_reply:
                on_reply()

        self.bus.call(
            BLUEZ_BUS, path, iface, method,
            None, None, Gio.DBusCallFlags.NONE, 5000, None, on_result,
        )

    def _release_notify(self) -> None:
        if self._notifying and self.char_path:
            self._call_nowait(self.char_path, GATT_CHAR_IFACE, "StopNotify")

    def disconnect(self, close_link: bool = True, on_done: Callable[[], None] | None = None) -> None:
        """Arrête les notifications puis, si `close_link`, coupe le lien Bluetooth.

        Sans `on_done`, attend les réponses de BlueZ : les demandes sont parties au retour,
        même si le programme se termine juste après. Avec `on_done`, ne bloque pas et
        appelle `on_done` sur la boucle principale une fois les réponses reçues.
        """
        calls: list[tuple[str, str, str]] = []
        if self._notifying and self.char_path:
            calls.append((self.char_path, GATT_CHAR_IFACE, "StopNotify"))
        if close_link and self.device_path:
            calls.append((self.device_path, DEVICE_IFACE, "Disconnect"))
        self._reset_state()

        if on_done is None:
            for path, iface, method in calls:
                if method == "Disconnect":
                    self._close_link_sync(path)
                    continue
                try:
                    self.bus.call_sync(
                        BLUEZ_BUS, path, iface, method,
                        None, None, Gio.DBusCallFlags.NONE, 3000, None,
                    )
                except GLib.Error:
                    pass
            return

        if not calls:
            _idle_call(on_done)
            return
        remaining = len(calls)

        def one_reply() -> None:
            nonlocal remaining
            remaining -= 1
            if remaining == 0:
                on_done()

        for path, iface, method in calls:
            self._call_nowait(path, iface, method, one_reply)
