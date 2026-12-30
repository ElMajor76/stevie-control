"""Client BLE Windows de la platine, fondé sur bleak (WinRT), sans dépendance à Qt.

bleak tourne dans un thread dédié avec sa propre boucle asyncio. Les méthodes publiques
s'appellent depuis n'importe quel thread ; tous les rappels partent du thread BLE.
"""

from __future__ import annotations

import asyncio
from collections import deque
import concurrent.futures
from dataclasses import dataclass, field
import logging
import threading
import time
from typing import Any, Callable, Coroutine

from ..i18n import N_, _, ngettext
from ..protocol import (
    CHAR_UUID,
    DEVICE_NAME_PATTERNS,
    SERVICE_UUID,
    FrameAccumulator,
    Packet,
    parse_frame,
)

logger = logging.getLogger(__name__)

CONNECT_TIMEOUT_S = 40.0  # durée totale : adresse mémorisée, scan et essais
KNOWN_ADDRESS_TIMEOUT_S = 8.0
ATTEMPT_TIMEOUT_S = 12.0
SCAN_TIMEOUT_S = 10.0
CONNECT_ATTEMPTS = 3
CONNECT_RETRY_DELAY_S = 0.5
WRITE_GAP_S = 0.07  # délai exigé par la platine, compté après la réponse
WRITE_TIMEOUT_S = 5.0
NOTIFY_TIMEOUT_S = 5.0
CLOSE_TIMEOUT_S = 4.0
CANCEL_GRACE_S = 2.0  # délai laissé à une opération WinRT annulée pour se terminer
WRITE_CANCEL_GRACE_S = 0.3
SHUTDOWN_TIMEOUT_S = 1.5
WAIT_STEP_S = 0.1  # sous Windows, Ctrl+C n'interrompt pas une attente longue


class StevieBleError(RuntimeError):
    """Erreur du transport Bluetooth, avec un message affichable."""


class DeviceNotFoundError(StevieBleError):
    """Aucune platine vue pendant la recherche."""


class BluetoothUnavailableError(StevieBleError):
    """Pas d'adaptateur Bluetooth utilisable, ou Bluetooth coupé."""


class ConnectFailedError(StevieBleError):
    """Platine vue, mais connexion impossible."""


class NotConnectedError(StevieBleError):
    """Opération demandée sans liaison, ou liaison coupée pendant l'opération."""


@dataclass
class DiscoveredDevice:
    """Appareil vu pendant un scan, ou déjà connecté à Windows."""

    device: Any
    address: str
    name: str = ""
    rssi: int | None = None
    uuids: list[str] = field(default_factory=list)
    address_type: str | None = None
    connected: bool = False

    @property
    def display_name(self) -> str:
        return self.name or self.address

    @property
    def is_philips_match(self) -> bool:
        if any(pat.lower() in self.name.lower() for pat in DEVICE_NAME_PATTERNS):
            return True
        return any(u.lower() == SERVICE_UUID.lower() for u in self.uuids)


@dataclass
class ConnectAttempt:
    """Trace d'une tentative, utilisée par le diagnostic."""

    phase: str
    duration_s: float
    error: str | None


class BleakBackend:
    """Accès à bleak, importé au premier usage ; remplacé par un faux dans les tests."""

    def scanner(self, on_detected: Callable[[Any, Any], None]) -> Any:
        from bleak import BleakScanner

        return BleakScanner(detection_callback=on_detected)

    def client(
        self, device: Any, on_lost: Callable[[Any], None], timeout: float, address_type: str | None, all_services: bool
    ) -> Any:
        from bleak import BleakClient

        # Sans cache : WinRT garde les services d'un ancien firmware.
        winrt: dict[str, Any] = {"use_cached_services": False}
        if address_type:
            winrt["address_type"] = address_type
        return BleakClient(
            device,
            disconnected_callback=on_lost,
            services=None if all_services else [SERVICE_UUID],
            timeout=timeout,
            winrt=winrt,
        )

    def device(self, address: str) -> Any:
        """Avec une simple adresse, bleak ferait un scan caché : un BLEDevice l'évite."""
        from bleak.backends.device import BLEDevice

        return BLEDevice(address, None, None)

    async def connected_devices(self) -> list[Any]:
        """Appareils BLE déjà connectés à Windows : ils n'émettent plus d'annonces."""
        from bleak import BleakAdapter

        adapter = await BleakAdapter.get()
        return await adapter.get_connected_devices()


def error_text(exc: BaseException) -> str:
    """Type et texte exacts d'une erreur (certaines n'ont pas de texte)."""
    text = str(exc)
    return f"{type(exc).__name__}: {text}" if text else type(exc).__name__


_UNAVAILABLE_TEXTS = {
    "NO_BLUETOOTH": N_("No Bluetooth adapter was detected on this PC."),
    "NO_BLE_CENTRAL_ROLE": N_("The Bluetooth adapter of this PC does not support Bluetooth Low Energy (BLE)."),
    "POWERED_OFF": N_("Bluetooth is turned off. Turn it on in Windows settings, then try again."),
    # TRANSLATORS: “Privacy & security” is a section of the Windows settings; use its name in your language
    "DENIED_BY_USER": N_("Windows denies access to Bluetooth. Allow it in Privacy & security."),
    "DENIED_BY_SYSTEM": N_("Access to Bluetooth is blocked by the administrator of this PC."),
}


def _as_unavailable(exc: BaseException) -> BluetoothUnavailableError | None:
    """Traduit l'indisponibilité du Bluetooth ; None pour toute autre erreur."""
    if isinstance(exc, BluetoothUnavailableError):
        return exc
    if isinstance(exc, ImportError):
        return BluetoothUnavailableError(_("The Bluetooth module “bleak” cannot be used: {error}").format(error=exc))
    if type(exc).__name__ != "BleakBluetoothNotAvailableError":
        return None
    reason = getattr(getattr(exc, "reason", None), "name", "")
    if reason in _UNAVAILABLE_TEXTS:
        return BluetoothUnavailableError(_(_UNAVAILABLE_TEXTS[reason]))
    return BluetoothUnavailableError(_("Bluetooth unavailable: {error}").format(error=exc))


def _advertised_address_type(device: Any) -> str | None:
    """« public » ou « random » d'après l'annonce WinRT, si elle le précise."""
    details = getattr(device, "details", None)
    args = getattr(details, "adv", None) or getattr(details, "scan", None)
    try:
        return {0: "public", 1: "random"}.get(int(args.bluetooth_address_type))
    except (AttributeError, TypeError, ValueError, OSError):
        return None


class _Link:
    """Une liaison et tout ce qui meurt avec elle ; un rappel tardif garde la sienne."""

    def __init__(self) -> None:
        self.client: Any = None
        self.char: Any = None
        self.with_response = True
        self.name = ""
        self.mac = ""
        self.mtu: int | None = None
        self.acc = FrameAccumulator()
        self.closed: asyncio.Future[None] = asyncio.get_running_loop().create_future()
        self.queue: deque[bytes] = deque()
        self.queue_gen = 0
        self.wake = asyncio.Event()
        self.write_lock = asyncio.Lock()
        self.last_write_end = float("-inf")
        self.queue_wrote = False  # la dernière écriture venait de la file
        self.worker: asyncio.Task | None = None

    def mark_closed(self) -> None:
        if not self.closed.done():
            self.closed.set_result(None)

    def refresh_mtu(self) -> None:
        # Windows peut annoncer la valeur définitive un peu après la connexion.
        try:
            self.mtu = int(self.client.mtu_size)
        except Exception:
            pass


class StevieBleakClient:
    """Liaison BLE avec la platine et file d'écriture espacée."""

    def __init__(
        self,
        on_packet: Callable[[Packet], None] | None = None,
        on_disconnect: Callable[[], None] | None = None,
        on_write_error: Callable[[Exception], None] | None = None,
        *,
        backend: Any = None,
    ) -> None:
        self.on_packet = on_packet
        self.on_disconnect = on_disconnect
        self.on_write_error = on_write_error
        self._attempts: list[ConnectAttempt] = []
        self._backend = backend or BleakBackend()
        self._lock = threading.RLock()  # protège les champs lus depuis plusieurs threads
        self._gen = 0  # change à chaque connect() ou disconnect()
        self._link: _Link | None = None  # liaison établie seulement
        self._paused = False
        self._closed = False
        self._loop: asyncio.AbstractEventLoop | None = None
        self._thread: threading.Thread | None = None
        # Réservés au thread BLE
        self._connect_task: asyncio.Task | None = None
        self._busy: set[asyncio.Task] = set()  # fermetures et connexions annulées, pas encore finies
        self._teardowns: set[asyncio.Task] = set()

    # ---------------- État ----------------

    @property
    def is_connected(self) -> bool:
        return self._link is not None

    @property
    def device_name(self) -> str | None:
        link = self._link
        return link.name if link else None

    @property
    def device_mac(self) -> str | None:
        link = self._link
        return link.mac if link else None

    @property
    def mtu(self) -> int | None:
        link = self._link
        return link.mtu if link else None

    @property
    def attempt_log(self) -> list[ConnectAttempt]:
        """Copie des essais de la dernière connexion ; le thread BLE peut encore en ajouter."""
        with self._lock:
            return list(self._attempts)

    # ---------------- Thread BLE ----------------

    def _ensure_loop(self) -> asyncio.AbstractEventLoop:
        with self._lock:
            if self._closed:
                raise StevieBleError(_("The Bluetooth connection has been shut down."))
            if self._loop is None:
                self._loop = asyncio.new_event_loop()
                self._thread = threading.Thread(
                    target=self._run_loop, args=(self._loop,), name="stevie-ble", daemon=True
                )
                self._thread.start()
            return self._loop

    @staticmethod
    def _run_loop(loop: asyncio.AbstractEventLoop) -> None:
        asyncio.set_event_loop(loop)
        try:
            loop.run_forever()
            for task in asyncio.all_tasks(loop):
                task.cancel()
            # Une connexion annulée peut encore lancer la fermeture de sa liaison : la laisser finir.
            deadline = time.monotonic() + SHUTDOWN_TIMEOUT_S
            while (tasks := asyncio.all_tasks(loop)) and (left := deadline - time.monotonic()) > 0:
                loop.run_until_complete(asyncio.wait(tasks, timeout=left))
        finally:
            loop.close()

    @property
    def _on_ble_thread(self) -> bool:
        return threading.current_thread() is self._thread

    def _post(self, func: Callable, *args: Any) -> bool:
        """Exécute `func` sur le thread BLE ; faux si la boucle est absente ou arrêtée.

        Reste possible pendant close(), qui s'en sert pour fermer la liaison.
        """
        loop = self._loop
        if loop is None:
            return False
        try:
            loop.call_soon_threadsafe(func, *args)
        except RuntimeError:
            return False
        return True

    @staticmethod
    def _emit(callback: Callable | None, *args: Any) -> None:
        """Une erreur dans un rappel est notée sans arrêter le thread BLE."""
        if callback is None:
            return
        try:
            callback(*args)
        except Exception:
            logger.exception("Erreur dans un rappel Bluetooth")

    @staticmethod
    def _wait(future: concurrent.futures.Future, timeout_s: float) -> Any:
        """Attend par petites étapes, pour laisser passer Ctrl+C sous Windows."""
        deadline = time.monotonic() + timeout_s
        while True:
            remaining = deadline - time.monotonic()
            done, _pending = concurrent.futures.wait([future], timeout=max(0.0, min(WAIT_STEP_S, remaining)))
            if done:
                return future.result()
            if remaining <= 0:
                raise TimeoutError(_("Timed out."))

    def _forbid_ble_thread(self, name: str) -> None:
        if self._on_ble_thread:
            raise RuntimeError(f"{name}() would block the Bluetooth thread: not allowed from a callback.")

    def _supersede(self) -> tuple[int, _Link | None]:
        """Périme aussitôt la liaison et la tentative en cours, avant même que la boucle ne réagisse."""
        with self._lock:
            self._gen += 1
            link, self._link = self._link, None
            return self._gen, link

    # ---------------- Connexion ----------------

    def connect(
        self,
        last_mac: str | None = None,
        on_connected: Callable[[str, str], None] | None = None,
        on_error: Callable[[Exception], None] | None = None,
        on_status: Callable[[str], None] | None = None,
        timeout_s: float = CONNECT_TIMEOUT_S,
    ) -> None:
        """Se connecte sans bloquer : adresse mémorisée, puis vrai scan.

        Si disconnect() ou un autre connect() remplace la tentative, ni `on_connected` ni
        `on_error` n'est appelé, sauf si le rappel partait au même instant : vérifier
        `is_connected` en le traitant. `on_error` part une fois la liaison refermée.
        """
        self._connect(last_mac, timeout_s, on_connected, on_error, on_status, None)

    def _connect(self, last_mac, timeout_s, on_connected, on_error, on_status, on_cancelled) -> None:
        def start() -> None:
            self._cancel_connect()
            if link is not None:
                self._spawn_dispose(link)
            task = asyncio.get_running_loop().create_task(
                self._run_connect(gen, last_mac, timeout_s, on_connected, on_error, on_status, on_cancelled)
            )
            # Aussi appelé si la tâche est annulée avant d'avoir commencé.
            task.add_done_callback(lambda t: self._emit(on_cancelled) if t.cancelled() else None)
            self._connect_task = task

        try:
            with self._lock:  # d'un bloc : close() passe entièrement avant ou après
                self._ensure_loop()
                gen, link = self._supersede()
                self._post(start)
        except StevieBleError as exc:
            self._emit(on_error, exc)

    def connect_sync(self, last_mac: str | None = None, timeout_s: float = CONNECT_TIMEOUT_S) -> tuple[str, str]:
        """Se connecte en bloquant et renvoie (nom, adresse)."""
        self._forbid_ble_thread("connect_sync")
        outcome: concurrent.futures.Future = concurrent.futures.Future()
        self._connect(
            last_mac,
            timeout_s,
            lambda name, mac: outcome.set_result((name, mac)),
            outcome.set_exception,
            None,
            lambda: outcome.set_exception(ConnectFailedError(_("Connection canceled."))),
        )
        try:
            return self._wait(outcome, timeout_s + CLOSE_TIMEOUT_S + CANCEL_GRACE_S)
        except BaseException as exc:
            if not outcome.done():
                self.disconnect()
                if isinstance(exc, TimeoutError):
                    raise ConnectFailedError(_("Could not connect to the turntable: timed out.")) from exc
            raise

    async def _run_connect(
        self, gen, last_mac, timeout_s, on_connected, on_error, on_status, on_cancelled
    ) -> None:
        def status(text: str) -> None:
            if gen == self._gen:
                self._emit(on_status, text)

        try:
            # Une liaison encore en cours de fermeture ferait échouer la nouvelle.
            await self._settle(CLOSE_TIMEOUT_S + CANCEL_GRACE_S)
            with self._lock:
                self._attempts = []
            link = await self._establish(last_mac, time.monotonic() + timeout_s, status)
        except Exception as exc:
            if gen == self._gen:
                self._emit(on_error, exc)
            else:
                self._emit(on_cancelled)
            return

        with self._lock:
            current = gen == self._gen
            if current:
                self._link = link
        if not current:
            self._spawn_dispose(link)
            self._emit(on_cancelled)
            return
        link.worker = asyncio.get_running_loop().create_task(self._drain_queue(link))
        self._emit(on_connected, link.name, link.mac)

    async def _establish(self, last_mac: str | None, deadline: float, status: Callable[[str], None]) -> _Link:
        def remaining(limit: float) -> float:
            return max(0.1, min(limit, deadline - time.monotonic()))

        mac = (last_mac or "").strip().upper()
        if mac:
            status(_("Connecting to the saved turntable…"))
            try:
                # La platine utilise une adresse « random » : le préciser à Windows, qui ne la connaît pas forcément.
                return await self._attempt(
                    # TRANSLATORS: name of a connection attempt in the diagnostic report
                    _("saved address"), lambda: self._backend.device(mac), mac, "",
                    "random", remaining(KNOWN_ADDRESS_TIMEOUT_S), all_services=False,
                )
            except BluetoothUnavailableError:
                raise
            except Exception as exc:
                logger.info("Adresse mémorisée injoignable : %s", error_text(exc))

        status(_("Searching for the turntable…"))
        found = await self._discover(mac, remaining(SCAN_TIMEOUT_S))
        if found is None:
            raise DeviceNotFoundError(
                _(
                    "The Philips turntable was not found over Bluetooth. Check that it is on and that no other "
                    "device (mobile app, another PC) is connected to it."
                )
            )

        for number in range(1, CONNECT_ATTEMPTS + 1):
            status(
                _("Connecting to {name} (attempt {number}/{total})…").format(
                    name=found.display_name, number=number, total=CONNECT_ATTEMPTS
                )
            )
            # Type inconnu (appareil déjà connecté) : essayer « random », puis laisser Windows choisir.
            address_type = found.address_type or ("random" if number != 2 else None)
            try:
                return await self._attempt(
                    _("attempt {number}").format(number=number), lambda: found.device, found.address, found.name,
                    address_type, remaining(ATTEMPT_TIMEOUT_S), all_services=number > 1,
                )
            except BluetoothUnavailableError:
                raise
            except Exception as exc:
                error = exc
            if number == CONNECT_ATTEMPTS or time.monotonic() + CONNECT_RETRY_DELAY_S >= deadline:
                break
            await asyncio.sleep(CONNECT_RETRY_DELAY_S)
        raise ConnectFailedError(
            ngettext(
                "Could not connect to {name} ({count} attempt): {error}",
                "Could not connect to {name} ({count} attempts): {error}",
                number,
            ).format(name=found.display_name, count=number, error=error_text(error))
        ) from error

    async def _attempt(
        self, phase: str, get_device: Callable[[], Any], mac: str, name: str,
        address_type: str | None, timeout_s: float, all_services: bool,
    ) -> _Link:
        start = time.monotonic()
        error: str | None = None
        try:
            return await self._open(get_device, mac, name, address_type, timeout_s, all_services)
        except asyncio.CancelledError:
            # TRANSLATORS: result of a connection attempt in the diagnostic report
            error = _("canceled")
            raise
        except Exception as exc:
            error = error_text(exc)
            unavailable = _as_unavailable(exc)
            if unavailable is not None and unavailable is not exc:
                raise unavailable from exc
            raise
        finally:
            with self._lock:
                self._attempts.append(ConnectAttempt(phase, round(time.monotonic() - start, 3), error))

    async def _open(self, get_device, mac, name, address_type, timeout_s, all_services) -> _Link:
        link = _Link()
        connecting: asyncio.Task | None = None
        try:
            link.client = client = self._backend.client(
                get_device(), lambda _client: self._on_link_lost(link), timeout_s, address_type, all_services
            )
            connecting = asyncio.get_running_loop().create_task(client.connect())
            await self._bounded(connecting, timeout_s, _("The connection timed out."))
            link.char = self._find_characteristic(client.services)
            props = link.char.properties
            link.with_response = "write" in props or "write-without-response" not in props
            await self._bounded(
                client.start_notify(link.char, lambda _char, data: self._on_notify(link, data)),
                NOTIFY_TIMEOUT_S, _("Timed out while turning on notifications."), link.closed,
            )
            if link.closed.done() or not client.is_connected:
                raise NotConnectedError(_("Bluetooth connection lost during setup."))
            link.mac = mac or str(client.address)
            link.name = name or self._client_name(client)
            link.refresh_mtu()
            return link
        except BaseException:
            if connecting is not None and not connecting.done():
                # WinRT n'a pas rendu la main : refermer aussi ce qu'il ouvrirait plus tard.
                connecting.add_done_callback(lambda _task: self._spawn_dispose(link))
            await asyncio.shield(self._spawn_dispose(link))
            raise

    @staticmethod
    def _client_name(client: Any) -> str:
        try:
            name = str(client.name or "")
        except Exception:
            name = ""
        # Windows nomme « Bluetooth 41:42:… » un appareil dont il ignore le nom.
        return name if name and not name.lower().startswith("bluetooth ") else _("Philips turntable")

    @staticmethod
    def _find_characteristic(services: Any) -> Any:
        service = services.get_service(SERVICE_UUID)
        char = service.get_characteristic(CHAR_UUID) if service else services.get_characteristic(CHAR_UUID)
        if char is None:
            raise ConnectFailedError(
                _("The control service cannot be reached: another program on this PC may already be using the turntable.")
            )
        return char

    # ---------------- Recherche ----------------

    async def _discover(self, mac: str, timeout_s: float) -> DiscoveredDevice | None:
        def matches(dev: DiscoveredDevice) -> bool:
            return dev.is_philips_match or (bool(mac) and dev.address.upper() == mac)

        try:
            known = await self._bounded(self._backend.connected_devices(), 2.0, _("Timed out."))
        except Exception as exc:
            logger.debug("Appareils connectés illisibles : %s", error_text(exc))
            known = []
        for device in known:
            dev = DiscoveredDevice(device, str(device.address), str(device.name or ""), connected=True)
            if matches(dev):
                return dev
        return next((d for d in await self._scan(timeout_s, matches) if matches(d)), None)

    async def _scan(self, timeout_s: float, stop_when: Callable[[DiscoveredDevice], bool]) -> list[DiscoveredDevice]:
        """Vrai scan : ne renvoie que des appareils dont une annonce vient d'être reçue."""
        seen: dict[str, DiscoveredDevice] = {}
        found = asyncio.Event()

        def on_detected(device: Any, adv: Any) -> None:
            address = str(device.address)
            old = seen.get(address)
            dev = DiscoveredDevice(
                device=device,
                address=address,
                name=adv.local_name or device.name or (old.name if old else ""),
                rssi=adv.rssi,
                uuids=list(adv.service_uuids or []) or (old.uuids if old else []),
                address_type=_advertised_address_type(device) or (old.address_type if old else None),
            )
            seen[address] = dev
            if stop_when(dev):
                found.set()

        scanner = None
        try:
            try:
                scanner = self._backend.scanner(on_detected)
                await self._bounded(scanner.start(), 5.0, _("Timed out while starting the search."))
            except Exception as exc:
                raise _as_unavailable(exc) or BluetoothUnavailableError(
                    _("Bluetooth search failed: {error}").format(error=error_text(exc))
                ) from exc
            try:
                await asyncio.wait_for(found.wait(), timeout_s)
            except asyncio.TimeoutError:
                pass
        finally:
            if scanner is not None:
                # Même après un démarrage raté ou annulé : sinon la radio continuerait d'écouter.
                await asyncio.shield(self._spawn(self._stop_scanner(scanner)))
        return list(seen.values())

    async def _stop_scanner(self, scanner: Any) -> None:
        try:
            await self._bounded(scanner.stop(), 3.0, _("Timed out while stopping the search."))
        except Exception as exc:
            logger.debug("Arrêt du scan : %s", error_text(exc))

    def scan_sync(self, timeout_s: float = SCAN_TIMEOUT_S, stop_on_match: bool = False) -> list[DiscoveredDevice]:
        """Scan bloquant, pour le diagnostic."""
        self._forbid_ble_thread("scan_sync")
        coro = self._scan(timeout_s, lambda dev: stop_on_match and dev.is_philips_match)
        return self._run_sync(coro, timeout_s + 12.0)

    def _run_sync(self, coro: Coroutine, timeout_s: float) -> Any:
        try:
            future = asyncio.run_coroutine_threadsafe(coro, self._ensure_loop())
        except BaseException:
            coro.close()
            raise
        try:
            return self._wait(future, timeout_s)
        except BaseException:
            future.cancel()
            raise

    # ---------------- Fermeture ----------------

    def _cancel_connect(self) -> None:
        task, self._connect_task = self._connect_task, None
        if task is not None and not task.done():
            self._track(task)
            task.cancel()

    def _track(self, task: asyncio.Task) -> asyncio.Task:
        self._busy.add(task)

        def finished(done: asyncio.Task) -> None:
            self._busy.discard(done)
            if not done.cancelled() and done.exception() is not None:
                logger.error("Tâche Bluetooth en échec : %s", error_text(done.exception()))

        task.add_done_callback(finished)
        return task

    def _spawn(self, coro: Coroutine) -> asyncio.Task:
        return self._track(asyncio.get_running_loop().create_task(coro))

    def _spawn_dispose(self, link: _Link) -> asyncio.Task:
        return self._spawn(self._dispose(link))

    async def _settle(self, timeout_s: float) -> None:
        """Attend la fin des fermetures et des connexions annulées."""
        deadline = time.monotonic() + timeout_s
        while True:
            pending = {t for t in self._busy if t is not asyncio.current_task()}
            remaining = deadline - time.monotonic()
            if not pending or remaining <= 0:
                return
            await asyncio.wait(pending, timeout=remaining)

    async def _dispose(self, link: _Link) -> None:
        """Libère la liaison, même perdue ou incomplète : un service WinRT oublié la garderait ouverte."""
        link.mark_closed()
        link.queue.clear()
        if link.worker is not None:
            link.worker.cancel()
        client = link.client
        if client is None:
            return
        try:
            services = list(client.services or [])
        except Exception:
            services = []
        for _attempt in range(2):
            try:
                await self._bounded(client.disconnect(), CLOSE_TIMEOUT_S, _("The disconnection timed out."))
                failed = False
            except Exception as exc:
                failed = True
                logger.warning("Déconnexion Bluetooth : %s", error_text(exc))
            if not failed and not client.is_connected:
                return
        for service in services:
            try:
                service.obj.close()
            except Exception as exc:
                logger.debug("Fermeture d'un service : %s", error_text(exc))

    def disconnect(self, on_done: Callable[[], None] | None = None) -> None:
        """Annule la connexion en cours ou ferme la liaison, sans bloquer ni appeler `on_disconnect`.

        `on_done` part du thread BLE, liaison fermée ; il est appelé tout de suite, dans le
        thread appelant, si rien n'a jamais été ouvert ou si le client est fermé.
        """
        _gen, link = self._supersede()

        async def teardown() -> None:
            try:
                await self._settle(CLOSE_TIMEOUT_S * 2 + CANCEL_GRACE_S * 2)
            finally:
                self._emit(on_done)

        def start() -> None:
            self._cancel_connect()
            if link is not None:
                self._spawn_dispose(link)
            # Hors de _busy : deux déconnexions simultanées s'attendraient l'une l'autre.
            self._teardowns.add(task := asyncio.get_running_loop().create_task(teardown()))
            task.add_done_callback(self._teardowns.discard)

        if self._loop is None or not self._post(start):
            self._emit(on_done)

    def disconnect_sync(self, timeout_s: float = 5.0) -> bool:
        """Ferme la liaison en attendant au plus `timeout_s` ; faux si le délai est dépassé."""
        self._forbid_ble_thread("disconnect_sync")
        done = threading.Event()
        self.disconnect(done.set)
        deadline = time.monotonic() + timeout_s
        while not done.wait(WAIT_STEP_S):
            if time.monotonic() >= deadline:
                return False
        return True

    def close(self, timeout_s: float = 5.0) -> None:
        """Déconnecte puis arrête le thread BLE ; dure au plus `timeout_s` + 2 s environ."""
        with self._lock:
            if self._closed:
                return
            self._closed = True  # dès maintenant : aucune connexion ne doit commencer pendant la fermeture
            loop, thread = self._loop, self._thread
        if loop is not None and self._on_ble_thread:
            self.disconnect(loop.stop)
            return
        try:
            if loop is not None:
                self.disconnect_sync(timeout_s)
        finally:
            if loop is not None and thread is not None:
                try:
                    loop.call_soon_threadsafe(loop.stop)
                except RuntimeError:
                    pass
                thread.join(2.0)

    def _on_link_lost(self, link: _Link) -> None:
        """Rappel de bleak ; ignoré si nous fermons nous-mêmes cette liaison ou si elle est ancienne."""
        link.mark_closed()
        with self._lock:
            if self._link is not link:
                return
            self._link = None
        self._spawn_dispose(link)
        self._emit(self.on_disconnect)

    # ---------------- Réception ----------------

    def _on_notify(self, link: _Link, data: Any) -> None:
        if link.closed.done():
            return
        link.refresh_mtu()
        for frame in link.acc.feed(bytes(data)):
            if link is not self._link:
                return
            try:
                packet = parse_frame(frame)
            except Exception:
                logger.exception("Trame illisible")
                continue
            self._emit(self.on_packet, packet)

    # ---------------- Écriture ----------------

    def set_queue_paused(self, paused: bool) -> None:
        """Suspend la file pour laisser l'accès exclusif à l'OTA ; la file est alors vidée."""
        with self._lock:
            self._paused = paused
            link = self._link
            if link is not None and paused:
                link.queue_gen += 1
                link.queue.clear()

    def enqueue_write(self, frame: bytes) -> None:
        """Ajoute une trame à la file ; ignorée sans liaison ou pendant une pause."""
        with self._lock:
            link = self._link
            if link is None or self._paused:
                return
            link.queue.append(bytes(frame))
            self._post(link.wake.set)

    async def _drain_queue(self, link: _Link) -> None:
        while True:
            await link.wake.wait()
            link.wake.clear()
            while link.queue:
                async with link.write_lock:
                    await self._keep_gap(link)
                    with self._lock:
                        if self._paused or not link.queue:
                            break
                        frame = link.queue.popleft()
                        gen = link.queue_gen
                        link.queue_wrote = True
                    error: Exception | None = None
                    try:
                        await self._write_now(link, frame, WRITE_TIMEOUT_S)
                    except Exception as exc:
                        error = exc
                # Après une pause ou une coupure, l'échec d'une ancienne trame n'intéresse plus personne.
                if error is not None and gen == link.queue_gen and link is self._link:
                    self._emit(self.on_write_error, error)

    @staticmethod
    async def _keep_gap(link: _Link) -> None:
        # Un minuteur Windows peut finir trop tôt (pas de 15 ms environ) : vérifier l'écart réel.
        while (gap := link.last_write_end + WRITE_GAP_S - time.perf_counter()) > 0:
            await asyncio.sleep(gap)

    async def _write_now(self, link: _Link, frame: bytes, timeout_s: float) -> None:
        try:
            await self._bounded(
                link.client.write_gatt_char(link.char, frame, response=link.with_response),
                timeout_s, _("The turntable did not answer in time."), link.closed, WRITE_CANCEL_GRACE_S,
            )
        finally:
            link.last_write_end = time.perf_counter()

    def write(self, frame: bytes) -> None:
        """Écriture synchrone (5 s au plus), par exemple pour l'OTA ; interdite depuis un rappel."""
        self._forbid_ble_thread("write")
        link = self._link
        if link is None:
            raise NotConnectedError(_("Not connected to the turntable."))
        deadline = time.monotonic() + WRITE_TIMEOUT_S

        async def run() -> None:
            # Une écriture de la file peut encore être en vol au début d'une OTA.
            try:
                await asyncio.wait_for(link.write_lock.acquire(), max(0.01, deadline - time.monotonic()))
            except asyncio.TimeoutError:
                raise TimeoutError(_("Another Bluetooth operation is still blocking the connection.")) from None
            try:
                # Écart dû à une trame de la file ; entre deux trames de l'OTA, c'est elle qui règle le débit.
                if link.queue_wrote:
                    await self._keep_gap(link)
                    link.queue_wrote = False
                if link is not self._link:
                    raise NotConnectedError(_("Bluetooth link lost."))
                await self._write_now(link, bytes(frame), max(0.01, deadline - time.monotonic()))
            finally:
                link.write_lock.release()

        # Marge : une écriture WinRT annulée met un instant à rendre la main.
        self._run_sync(run(), WRITE_TIMEOUT_S + WRITE_CANCEL_GRACE_S + 0.5)

    # ---------------- Attente bornée ----------------

    @staticmethod
    async def _bounded(
        operation: Any, timeout_s: float, timeout_text: str, abort: asyncio.Future | None = None,
        grace_s: float | None = None,
    ) -> Any:
        """Attend une opération bleak au plus `timeout_s`, ou jusqu'à la perte de la liaison.

        Une opération WinRT peut ignorer son annulation : elle est alors abandonnée.
        """
        task = asyncio.ensure_future(operation)
        # Lit le résultat d'une tâche abandonnée, pour éviter un avertissement asyncio.
        task.add_done_callback(lambda t: t.cancelled() or t.exception())
        try:
            await asyncio.wait(
                {task} if abort is None else {task, abort},
                timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED,
            )
            if task.done():
                return task.result()
        finally:
            if not task.done():
                task.cancel()
                await asyncio.wait({task}, timeout=CANCEL_GRACE_S if grace_s is None else grace_s)
        if abort is not None and abort.done():
            raise NotConnectedError(_("Bluetooth link lost."))
        raise TimeoutError(timeout_text)
