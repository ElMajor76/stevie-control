"""Contrôleur de l'interface Windows : état de la platine, commandes, événements et OTA.

Le transport BLE appelle ses rappels depuis son propre thread. Ils sont tous convertis en
signaux Qt en file d'attente : le reste de cette classe ne s'exécute que dans le thread Qt.
"""

from __future__ import annotations

import ctypes
import logging
import sys
import time
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path

from PySide6.QtCore import QObject, Qt, QTimer, Signal

from ..ble_errors import format_ble_error
from ..fota import BleOtaManager
from ..i18n import _
from ..protocol import (
    PLAYBACK_PLAY_PAUSE,
    REMOTE_KEYS,
    SOURCE_IDS,
    AuracastBroadcastEntry,
    BtOutDeviceEntry,
    Packet,
    cmd_auracast_rx_cur_name,
    cmd_auracast_rx_list,
    cmd_connect_access,
    cmd_connect_cancel,
    cmd_connect_permit,
    cmd_get_all_fw_version,
    cmd_get_auracast_tx_mode,
    cmd_get_auracast_tx_passwd,
    cmd_get_bt_out_ctrl,
    cmd_get_bt_out_paired,
    cmd_get_eq_7band_high,
    cmd_get_eq_7band_low,
    cmd_get_fw_version,
    cmd_get_grey_eq_bass,
    cmd_get_grey_eq_treble,
    cmd_get_le_audio,
    cmd_get_playback_ctrl,
    cmd_get_sonic_play,
    cmd_get_sonic_timer,
    cmd_get_sonic_volume,
    cmd_get_system_value2,
    cmd_get_system_value3,
    cmd_get_system_value4,
    cmd_playback_ctrl,
    cmd_remote_key,
    cmd_reset_bass_treble,
    cmd_reset_eq,
    cmd_get_speakers_status,
    cmd_set_bass,
    cmd_set_eq_7band,
    cmd_set_eq_simple,
    cmd_set_le_audio,
    cmd_set_mute,
    cmd_set_source,
    cmd_set_speakers,
    cmd_set_treble,
    cmd_set_volume,
    db_to_wire,
    decode_system_state,
    fw_supports_speakers,
    parse_event,
)
from ..source_switch import (
    LE_AUDIO_FINAL_CHECK_MS,
    LE_AUDIO_REREAD_MS,
    REMOTE_SOURCE_MAP,
    SOURCE_SWITCH_POLL_MS,
    LeAudioSwitch,
    SourceSwitch,
)
from .language import isolate

log = logging.getLogger("philips_stevie")

DEFAULT_SOURCES = ["PHONO", "BLUETOOTH", "AUDIO_IN", "AURA"]
EQ_CUSTOM_BIT = 0x80

# Vérification après redémarrage : un contrôle toutes les 5 s, au plus 6 reconnexions.
OTA_VERIFY_TICK_MS = 5000
OTA_VERIFY_MAX_ATTEMPTS = 6
# Contrôles sans perte de liaison avant de lire quand même la version (environ 1 min).
OTA_VERIFY_STILL_LINKED_TICKS = 12

DISCONNECT_GUARD_MS = 15000  # au-delà du délai propre au transport (12 s)

_ES_CONTINUOUS = 0x80000000
_ES_SYSTEM_REQUIRED = 0x00000001


def set_keep_awake(active: bool) -> None:
    """Empêche la veille de Windows. L'état est propre au thread : toujours appeler du thread Qt."""
    if sys.platform == "win32":
        flags = _ES_CONTINUOUS | (_ES_SYSTEM_REQUIRED if active else 0)
        ctypes.windll.kernel32.SetThreadExecutionState(ctypes.c_uint(flags))


@dataclass
class DeviceState:
    """Dernier état connu de la platine (mis à jour avant l'émission des signaux)."""

    volume: int = 0
    volume_max: int = 32
    muted: bool = False
    source: str = "PHONO"
    standby: bool = False
    sources: list[str] = field(default_factory=lambda: list(DEFAULT_SOURCES))
    eq_type: int = 1
    eq_target: int = EQ_CUSTOM_BIT
    bands: list[int] = field(default_factory=lambda: [6] * 7)  # valeurs brutes 1..11
    bass_db: int = 0
    treble_db: int = 0
    grey_bass_mask: int = 0
    grey_treble_mask: int = 0
    bt_out_enabled: bool = False
    le_audio_enabled: bool = False
    auracast_tx_active: bool = False
    auracast_tx_private: bool = False
    auracast_password: str = ""
    playing: bool = False
    sonic_playing: int | None = None
    sonic_timers: dict[int, int] = field(default_factory=lambda: {1: 4, 2: 4, 4: 16})
    sonic_volumes: dict[int, int] = field(default_factory=lambda: {1: 50, 2: 50, 4: 50})
    bt_paired: list[BtOutDeviceEntry] = field(default_factory=list)
    bt_discovered: list[BtOutDeviceEntry] = field(default_factory=list)
    aura_broadcasts: list[AuracastBroadcastEntry] = field(default_factory=list)
    aura_rx_status: int = 0  # code de auracast_rx_current (4 : flux actif, 1 : recherche)
    aura_rx_name: str = ""
    fw_short: str = ""
    fw_all: str = ""
    name: str = ""
    mac: str = ""
    speakers_jack: bool = False
    speakers_on: bool = True
    speakers_keep_muted: bool = False


class _Debounce(QTimer):
    """Regroupe des modifications rapprochées en un seul envoi."""

    def __init__(self, parent: QObject, delay_ms: int, commit: Callable[[], None]) -> None:
        super().__init__(parent)
        self.setSingleShot(True)
        self.setInterval(delay_ms)
        self._commit = commit
        self.timeout.connect(commit)

    def flush(self) -> None:
        if self.isActive():
            self.stop()
            self._commit()


class Controller(QObject):
    """État partagé et actions communes de toutes les pages.

    Les suites propres à la section Diffusion (relecture des appareils appairés, messages et
    dialogues Auracast RX, relecture après l'arrêt d'Auracast TX) sont faites par BroadcastPage.
    """

    event = Signal(dict)
    state_changed = Signal()
    connection_changed = Signal(str)  # disconnected | connecting | connected | disconnecting
    status_text = Signal(str)
    toast = Signal(str, str)  # message, info | success | warning | error
    pairing_required = Signal(bool)
    device_not_found = Signal(str)
    presets_changed = Signal()
    preset_selected = Signal(str)  # clé du profil EQ choisi, pour aligner toutes les listes
    controls_enabled = Signal(bool)
    ota_progress = Signal(int, str)
    ota_finished = Signal(str, str)  # success | failure | unverified, message

    # Passage du thread BLE (ou OTA) au thread Qt.
    _packet_in = Signal(object)
    _link_lost_in = Signal()
    _write_error_in = Signal(object)
    _connected_in = Signal(int, str, str)
    _connect_error_in = Signal(int, object)
    _status_in = Signal(int, str)
    _disconnected_in = Signal(int)
    _ota_progress_in = Signal(int, str)
    _ota_complete_in = Signal(str, str)
    _ota_verify_in = Signal(bool)

    def __init__(self, config, client=None, parent: QObject | None = None) -> None:
        super().__init__(parent)
        queued = Qt.ConnectionType.QueuedConnection
        self._packet_in.connect(self._on_packet, queued)
        self._link_lost_in.connect(self._on_link_lost, queued)
        self._write_error_in.connect(self._on_write_error, queued)
        self._connected_in.connect(self._on_connected, queued)
        self._connect_error_in.connect(self._on_connect_error, queued)
        self._status_in.connect(self._on_connect_status, queued)
        self._disconnected_in.connect(self._on_disconnect_done, queued)
        self._ota_progress_in.connect(self.ota_progress, queued)  # garde l'ordre d'émission
        self._ota_complete_in.connect(self._on_ota_complete, queued)
        self._ota_verify_in.connect(self._on_ota_verify_needed, queued)

        self.config = config
        self.state = DeviceState()
        self.connection = "disconnected"
        self.pairing = False
        self._controls_on = False
        self._closed = False
        self._attempt = 0  # identifie la connexion ou la déconnexion en cours
        self._sys_raw: dict[str, bytes] = {}
        self._reread_after_permit = False
        self._last_write_error = float("-inf")
        self._force_custom_eq = False
        self._speakers_queried = False  # interroger l'état des enceintes une fois par connexion
        self._source_switch = SourceSwitch(initial=self.state.source)
        self._le_audio_switch = LeAudioSwitch(initial=self.state.le_audio_enabled)

        if client is None:
            from .ble import StevieBleakClient

            client = StevieBleakClient()
        self.client = client
        client.on_packet = lambda pkt: self._packet_in.emit(pkt)
        client.on_disconnect = lambda *_a: self._link_lost_in.emit()
        client.on_write_error = lambda exc: self._write_error_in.emit(exc)

        self.ota = BleOtaManager(
            write_fn=lambda frame: self.client.write(frame),
            get_mtu_fn=lambda: self.client.mtu,
            on_progress=lambda _done, _total, pct, text: self._ota_progress_in.emit(pct, text),
            on_complete=lambda _ok, message: self._ota_complete_in.emit(self.ota.last_outcome or "failure", message),
        )
        self.ota.set_verify_handler(lambda lost: self._ota_verify_in.emit(lost), lambda: self.state.mac or None)

        self._volume_timer = _Debounce(self, 80, self._commit_volume)
        self._volume_settle_until = 0.0  # fenêtre anti-écho après envoi du volume
        self._bass_timer = _Debounce(self, 80, self._commit_bass)
        self._treble_timer = _Debounce(self, 80, self._commit_treble)
        self._bands_timer = _Debounce(self, 100, self._commit_bands)
        self._source_poll_timer = QTimer(self)
        self._source_poll_timer.setInterval(SOURCE_SWITCH_POLL_MS)
        self._source_poll_timer.timeout.connect(self._on_source_poll)
        self._le_audio_poll_timers = [
            _Debounce(self, delay, self._reread_le_audio) for delay in LE_AUDIO_REREAD_MS
        ]
        self._le_audio_final_timer = _Debounce(self, LE_AUDIO_FINAL_CHECK_MS, self._on_le_audio_final)
        self._disconnect_guard = _Debounce(self, DISCONNECT_GUARD_MS, self._on_disconnect_timeout)
        self._timers = [
            self._volume_timer, self._bass_timer, self._treble_timer, self._bands_timer,
            self._source_poll_timer, *self._le_audio_poll_timers, self._le_audio_final_timer,
        ]

        self._verify_timer = QTimer(self)
        self._verify_timer.setInterval(OTA_VERIFY_TICK_MS)
        self._verify_timer.timeout.connect(self._on_ota_verify_tick)
        self._verify_attempts = 0
        self._verify_linked_ticks = 0
        self._verify_link_lost = False

    # ---------------- Connexion ----------------

    @property
    def connected(self) -> bool:
        return self.connection == "connected" and bool(self.client.is_connected)

    @property
    def busy(self) -> bool:
        return self.connection in ("connecting", "disconnecting")

    @property
    def controls_allowed(self) -> bool:
        """Vrai si la platine accepte des réglages : connectée et sans transfert de firmware."""
        return self.connected and not self.ota.is_active

    @property
    def source_switching(self) -> bool:
        return self._source_switch.pending

    def start_connection(self) -> None:
        if self._closed or self.connection != "disconnected" or self.ota.is_active:
            return
        self._attempt += 1
        n = self._attempt
        self._set_connection("connecting", _("Connecting…"))
        self.client.connect(
            last_mac=self.config.last_mac,
            on_connected=lambda name, mac: self._connected_in.emit(n, name or "", mac or ""),
            on_error=lambda exc: self._connect_error_in.emit(n, exc),
            on_status=lambda text: self._status_in.emit(n, text),
        )

    def disconnect_device(self) -> None:
        """Déconnecte la platine, ou annule la connexion en cours."""
        if self.connection not in ("connecting", "connected") or self.ota.is_active:
            return
        self._attempt += 1
        n = self._attempt
        self._set_connection("disconnecting", _("Disconnecting…"))
        self._disconnect_guard.start()
        self.client.disconnect(on_done=lambda *_a: self._disconnected_in.emit(n))

    def _set_connection(self, value: str, text: str) -> None:
        self.connection = value
        if value != "connected":
            for timer in self._timers:
                timer.stop()
            self._source_switch.cancel()
            self._le_audio_switch.cancel()
            self._set_pairing(False)
            self.state.speakers_on = True
            self.state.speakers_jack = False
            self._speakers_queried = False  # ré-interroger au rebranchement
        self.connection_changed.emit(value)
        self.status_text.emit(text)
        self._sync_controls()

    def _sync_controls(self) -> None:
        # Pendant l'association, tout est verrouillé : le modal doit être confirmé sur la platine.
        allowed = self.controls_allowed and not self.pairing
        if allowed != self._controls_on:
            self._controls_on = allowed
            self.controls_enabled.emit(allowed)

    def _set_pairing(self, needed: bool) -> None:
        if needed != self.pairing:
            self.pairing = needed
            self.pairing_required.emit(needed)
            self._sync_controls()

    def _on_connect_status(self, attempt: int, text: str) -> None:
        if attempt == self._attempt and self.connection == "connecting":
            self.status_text.emit(text)

    def _on_connected(self, attempt: int, name: str, mac: str) -> None:
        if self._closed or attempt != self._attempt or self.connection != "connecting":
            return
        if not self.client.is_connected:
            # Liaison déjà retombée. Un simple retour laisserait l'état sur « connecting ».
            self._handle_disconnected(_("Bluetooth connection lost."), "warning")
            return
        if mac.lower() != self.state.mac.lower():
            self.state.fw_short = self.state.fw_all = ""  # version d'une autre platine
        self.state.name = name or "The Stevie"
        self.state.mac = mac
        if mac:
            try:
                self.config.last_mac = mac
                self.config.last_name = self.state.name
            except OSError as exc:
                log.warning("Configuration non enregistrée : %s", exc)
        self._reread_after_permit = True
        self._set_connection("connected", self.state.name)
        self.state_changed.emit()
        self.toast.emit(_("Connected to {name}").format(name=isolate(self.state.name)), "success")
        self.refresh()

    def _on_connect_error(self, attempt: int, exc: Exception) -> None:
        if self._closed or attempt != self._attempt or self.connection != "connecting":
            return
        log.warning("Connexion impossible : %r", exc)
        self._set_connection("disconnected", _("Not connected"))
        # Pendant le redémarrage, une platine introuvable est normale : pas de message à chaque essai.
        if self.ota.is_verifying:
            return
        from .ble import DeviceNotFoundError

        if isinstance(exc, DeviceNotFoundError):
            self.device_not_found.emit(str(exc) or _("Turntable not found"))
        else:
            self.toast.emit(format_ble_error(exc), "error")

    def _on_disconnect_timeout(self) -> None:
        log.warning("Le transport n'a pas confirmé la déconnexion")
        self._on_disconnect_done(self._attempt)

    def _on_disconnect_done(self, attempt: int) -> None:
        if self._closed or attempt != self._attempt or self.connection != "disconnecting":
            return
        self._disconnect_guard.stop()
        self._handle_disconnected(_("Disconnected from the turntable."), "info")

    def _on_link_lost(self) -> None:
        # Pendant une déconnexion demandée, on attend la confirmation du transport ; pendant une
        # connexion, c'est lui qui réessaie puis signale l'échec.
        if not self._closed and self.connection == "connected":
            self._handle_disconnected(_("Bluetooth connection lost."), "warning")

    def _handle_disconnected(self, message: str, level: str) -> None:
        handled = self.ota.handle_disconnect()
        self._set_connection("disconnected", _("Not connected"))
        if not handled:
            self.toast.emit(message, level)

    def _on_write_error(self, exc: Exception) -> None:
        log.warning("Erreur d'envoi BLE : %r", exc)
        now = time.monotonic()
        if not self._closed and now - self._last_write_error > 3.0:  # une rafale = un message
            self._last_write_error = now
            self.toast.emit(format_ble_error(exc), "error")

    def confirm_pairing(self) -> None:
        """Bouton « J'ai appuyé » du bandeau d'association."""
        self.send(cmd_connect_permit())
        self._set_pairing(False)

    def resend_pairing(self) -> None:
        """« Renvoyer la demande » : relance sans fermer le modal ni déverrouiller."""
        self.send(cmd_connect_permit())

    def cancel_pairing(self) -> None:
        """« Déconnecter » : annule l'association et coupe la liaison."""
        self.send(cmd_connect_cancel())
        self.disconnect_device()

    def shutdown(self) -> None:
        """Coupe la liaison (ou la connexion en cours) et arrête le transport ; durée bornée."""
        if self._closed:
            return
        self._closed = True
        self._attempt += 1
        for timer in (*self._timers, self._verify_timer, self._disconnect_guard):
            timer.stop()
        self._source_switch.cancel()
        self._le_audio_switch.cancel()
        set_keep_awake(False)
        self.connection = "disconnected"
        self.client.close()

    # ---------------- Envoi ----------------

    def send(self, frame: bytes) -> None:
        """Met une trame en file ; ignorée si la platine n'est pas connectée ou pendant l'OTA."""
        if self._closed or not self.controls_allowed:
            return
        try:
            self.client.enqueue_write(frame)
        except Exception as exc:  # liaison tombée entre-temps
            self._on_write_error(exc)

    def send_later(self, ms: int, frame: bytes) -> None:
        """Envoi différé, abandonné si la connexion a changé entre-temps."""
        n = self._attempt

        def fire() -> None:
            if n == self._attempt:
                self.send(frame)

        QTimer.singleShot(ms, self, fire)

    def refresh(self) -> None:
        """Relit tout l'état de la platine."""
        if not self.controls_allowed:
            return
        self._sys_raw.clear()
        self._speakers_queried = False
        for frame in (
            cmd_connect_access(self.config.device_id),
            cmd_get_system_value4(),
            cmd_get_system_value2(),
            cmd_get_system_value3(),
            cmd_get_all_fw_version(),
            cmd_get_fw_version(),
            cmd_get_grey_eq_bass(),
            cmd_get_grey_eq_treble(),
            cmd_get_eq_7band_low(),
            cmd_get_eq_7band_high(),
            cmd_get_playback_ctrl(),
            *(cmd_get_sonic_play(t) for t in (1, 2, 4)),
            *(cmd_get_sonic_timer(t) for t in (1, 2, 4)),
            *(cmd_get_sonic_volume(t) for t in (1, 2, 4)),
            cmd_get_bt_out_ctrl(),
            cmd_get_bt_out_paired(),
            cmd_get_auracast_tx_mode(),
            cmd_get_auracast_tx_passwd(),
            cmd_auracast_rx_cur_name(),
            cmd_auracast_rx_list(),
        ):
            self.send(frame)

    def _reread_sys2(self) -> None:
        self._sys_raw.clear()  # sinon d'anciennes valeurs de sys3 seraient réappliquées
        self.send(cmd_get_system_value2())

    # ---------------- Actions communes ----------------

    def set_volume(self, value: int) -> None:
        value = max(0, min(self.state.volume_max, int(value)))
        if not self.controls_allowed or value == self.state.volume:
            return
        self.state.volume = value
        self._volume_timer.start()
        self.state_changed.emit()

    def _commit_volume(self) -> None:
        # Fenêtre de stabilisation : la platine peut renvoyer l'ancien volume
        # juste après l'écriture ; on ignore cet écho en retard.
        self._volume_settle_until = time.monotonic() + 0.5
        self.send(cmd_set_volume(self.state.volume))

    def _volume_echo_stale(self, vol: int) -> bool:
        """Vrai si `vol` est un écho en retard pendant qu'on règle le volume."""
        if self._volume_timer.isActive():
            return True
        if vol == self.state.volume:
            return False
        return time.monotonic() < self._volume_settle_until

    def nudge_volume(self, delta: int) -> None:
        self.set_volume(self.state.volume + delta)

    def set_muted(self, muted: bool) -> None:
        if not self.controls_allowed or bool(muted) == self.state.muted:
            return
        self.state.muted = bool(muted)
        self.send(cmd_set_mute(self.state.muted))
        self.state_changed.emit()

    def toggle_mute(self) -> None:
        self.set_muted(not self.state.muted)

    def set_speakers(self, on: bool) -> None:
        if not self.controls_allowed:
            return
        self.state.speakers_on = bool(on)
        self.send(cmd_set_speakers(bool(on)))
        self.state_changed.emit()

    def set_speakers_keep_muted(self, keep: bool) -> None:
        self.state.speakers_keep_muted = bool(keep)
        self.state_changed.emit()

    def _maybe_remute_speakers(self) -> None:
        """Après un réveil ou un changement de source, recoupe les enceintes si demandé."""
        if not fw_supports_speakers(self.state.fw_short):
            return
        if not self.state.speakers_keep_muted or self.state.speakers_jack:
            return
        if not self.controls_allowed:
            return
        self.state.speakers_on = False
        self.send_later(400, cmd_set_speakers(False))
        self.toast.emit(_("Built-in speakers kept muted."), "info")

    def _begin_source_switch(self, name: str, frame: bytes) -> bool:
        if not self.controls_allowed or not self._source_switch.request(name, time.monotonic()):
            return False
        self.state.source = name
        self.send(frame)
        self._source_poll_timer.start()
        self.state_changed.emit()
        return True

    def _on_source_poll(self) -> None:
        if not self._source_switch.pending or not self.controls_allowed:
            self._source_poll_timer.stop()
            return
        if self._source_switch.finish_timeout(time.monotonic()):
            self._source_poll_timer.stop()
            self.state.source = self._source_switch.confirmed
            self.toast.emit(_("The source change was not confirmed by the turntable."), "warning")
            self.state_changed.emit()
            return
        self._reread_sys2()

    def _stop_le_audio_timers(self) -> None:
        for timer in (*self._le_audio_poll_timers, self._le_audio_final_timer):
            timer.stop()

    def _reread_le_audio(self) -> None:
        if self._le_audio_switch.pending and self.controls_allowed:
            self.send(cmd_get_le_audio())

    def _on_le_audio_final(self) -> None:
        self._stop_le_audio_timers()
        if not self._le_audio_switch.finish_timeout():
            return
        self.state.le_audio_enabled = self._le_audio_switch.confirmed
        self.toast.emit(_("The LE Audio change was not confirmed by the turntable."), "warning")
        self.state_changed.emit()

    def set_le_audio(self, enabled: bool) -> None:
        if not self.controls_allowed or self._source_switch.pending:
            self.state_changed.emit()
            return
        enabled = bool(enabled)
        self._le_audio_switch.request(enabled)
        self.state.le_audio_enabled = enabled
        self.send(cmd_set_le_audio(enabled))
        self._stop_le_audio_timers()
        for timer in self._le_audio_poll_timers:
            timer.start()
        self._le_audio_final_timer.start()
        self.state_changed.emit()

    def set_source(self, name: str) -> None:
        source_id = SOURCE_IDS.get(name)
        if source_id is None or not self.controls_allowed:
            return
        self._begin_source_switch(name, cmd_set_source(source_id))

    def playback(self, code: int) -> None:
        self.send(cmd_playback_ctrl(code))
        if code == PLAYBACK_PLAY_PAUSE:
            self.send_later(250, cmd_get_playback_ctrl())

    def remote_key(self, name: str, long_press: bool = False) -> None:
        code = REMOTE_KEYS.get(name)
        if code is None:
            return
        if not long_press and name in REMOTE_SOURCE_MAP:
            self._begin_source_switch(REMOTE_SOURCE_MAP[name], cmd_remote_key(code))
            return
        self.send(cmd_remote_key(code, long_press=long_press))
        if name == "POWER" and not long_press:
            # POWER réveille (ou endort) la platine : on relit l'état en deux temps, le réveil
            # pouvant être un peu lent. Les relectures sont abandonnées si la connexion change.
            n = self._attempt
            for delay in (800, 2000):
                QTimer.singleShot(delay, self, lambda n=n: self.refresh() if n == self._attempt else None)

    def apply_preset(self, name: str) -> None:
        preset = self.config.get_eq_presets().get(name)
        if not preset or not self.controls_allowed:
            return
        self._bass_timer.stop()
        self._treble_timer.stop()
        st = self.state
        st.bands = [db_to_wire(b) for b in (preset["bands"] + [0] * 7)[:7]]
        st.bass_db = max(-5, min(5, preset["bass"]))
        st.treble_db = max(-5, min(5, preset["treble"]))
        self._force_custom_eq = True
        self._commit_bands()
        self._commit_bass()
        self._commit_treble()
        self.state_changed.emit()
        self.toast.emit(_("Preset applied: {name}").format(name=isolate(self.config.preset_label(name))), "success")

    def set_eq_style(self, bit: int) -> None:
        if not self.controls_allowed:
            return
        # Un réglage de bande en attente repasserait ensuite en « Personnalisé » : l'envoyer avant.
        self._bands_timer.flush()
        self.state.eq_target = bit
        self.send(cmd_set_eq_simple(bit, eq_type=self.state.eq_type))
        self.state_changed.emit()

    def set_tone(self, bass: int | None = None, treble: int | None = None) -> None:
        if not self.controls_allowed:
            return
        if bass is not None:
            self.state.bass_db = max(-5, min(5, int(bass)))
            self._bass_timer.start()
        if treble is not None:
            self.state.treble_db = max(-5, min(5, int(treble)))
            self._treble_timer.start()
        self.state_changed.emit()

    def _commit_bass(self) -> None:
        self.send(cmd_set_bass(db_to_wire(self.state.bass_db)))

    def _commit_treble(self) -> None:
        self.send(cmd_set_treble(db_to_wire(self.state.treble_db)))

    def set_band(self, index: int, db: int) -> None:
        """Règle une bande (en dB) et passe en « Personnalisé » si besoin."""
        if not self.controls_allowed or not 0 <= index < 7:
            return
        self.state.bands[index] = db_to_wire(db)
        self._select_custom_eq()
        self._bands_timer.start()
        self.state_changed.emit()

    def set_bands(self, wire7: list[int]) -> None:
        """Règle tout de suite les 7 bandes (valeurs brutes 1..11), pour le bouton A/B."""
        if not self.controls_allowed or len(wire7) != 7:
            return
        self.state.bands = [max(1, min(11, int(v))) for v in wire7]
        self._select_custom_eq()
        self._commit_bands()
        self.state_changed.emit()

    def _select_custom_eq(self) -> None:
        if self.state.eq_target != EQ_CUSTOM_BIT:
            self.state.eq_target = EQ_CUSTOM_BIT
            self._force_custom_eq = True  # à envoyer avant les bandes

    def _commit_bands(self) -> None:
        self._bands_timer.stop()
        self._select_custom_eq()
        if self._force_custom_eq:
            self._force_custom_eq = False
            self.send(cmd_set_eq_simple(EQ_CUSTOM_BIT, eq_type=self.state.eq_type))
        for frame in cmd_set_eq_7band(self.state.bands):
            self.send(frame)

    def reset_tone(self) -> None:
        if not self.controls_allowed:
            return
        self._bass_timer.stop()
        self._treble_timer.stop()
        self.state.bass_db = self.state.treble_db = 0
        for frame in cmd_reset_bass_treble():
            self.send(frame)
        self.state_changed.emit()
        self.toast.emit(_("Bass and treble reset."), "success")

    def reset_eq(self) -> None:
        if not self.controls_allowed:
            return
        self._bands_timer.flush()  # garde le passage en « Personnalisé » éventuellement en attente
        self.state.bands = [6] * 7
        self.send(cmd_reset_eq())
        self.state_changed.emit()
        self.toast.emit(_("7-band equalizer reset."), "success")

    # ---------------- Événements de la platine ----------------

    def _on_packet(self, pkt: Packet) -> None:
        if self._closed or self.connection != "connected" or not pkt.checksum_ok:
            return
        ev = parse_event(pkt)
        if ev:
            self.handle_event(ev)

    def handle_event(self, ev: dict) -> None:
        """Met `state` à jour, puis émet `event` et `state_changed`."""
        if self.ota.handle_event(ev):
            return
        handler = getattr(self, f"_ev_{ev['type']}", None)
        if handler is not None:
            handler(ev)
        self.event.emit(ev)
        self.state_changed.emit()

    def _ev_connect_access(self, ev: dict) -> None:
        needed = ev["code"] == 2
        self._set_pairing(needed)
        if needed:
            self.send(cmd_connect_permit())

    def _ev_connect_permit(self, ev: dict) -> None:
        if ev["code"] != 1:
            return
        self._set_pairing(False)
        self.toast.emit(_("The turntable now accepts this computer."), "success")
        # Les lectures faites avant l'autorisation ont pu rester sans réponse (une seule relance).
        if self._reread_after_permit and "sys2" not in self._sys_raw:
            self._reread_after_permit = False
            self.refresh()

    def _ev_sys2(self, ev: dict) -> None:
        self._sys_raw[ev["type"]] = ev["raw"]
        if "sys2" not in self._sys_raw:
            return
        decoded = decode_system_state(*(self._sys_raw.get(k) for k in ("sys2", "sys3", "sys4")))
        if ev["type"] != "sys2":  # ne pas réappliquer le contenu, plus ancien, de sys2
            decoded = {k: decoded[k] for k in ("bt_out_enabled", "le_audio_enabled") if k in decoded}
        self._apply_system_state(decoded)

    _ev_sys3 = _ev_sys4 = _ev_sys2

    def _apply_system_state(self, new: dict) -> None:
        st = self.state
        prev_standby = st.standby
        prev_source = st.source
        if new.get("volume_max", 0) > 0:
            st.volume_max = new["volume_max"]
        if "volume" in new and not self._volume_echo_stale(new["volume"]):
            st.volume = max(0, min(st.volume_max, new["volume"]))
        if new.get("mute") is not None:
            st.muted = bool(new["mute"])
        names = new.get("src_list_names")
        if names:
            st.sources = [s for s in DEFAULT_SOURCES if s in names]
            st.sources += [s for s in names if s not in st.sources]
        if "standby" in new:
            st.standby = bool(new["standby"])
        if not st.standby and "src_current" in new:
            if self._source_switch.on_reported_source(new["src_current"], time.monotonic()) == "confirmed":
                self._source_poll_timer.stop()
            st.source = self._source_switch.displayed
        # Réveil (veille -> actif) ou changement de source : la platine rallume ses
        # enceintes ; on les recoupe si l'utilisateur a choisi « les garder coupées ».
        if not st.standby and ((prev_standby and not st.standby) or prev_source != st.source):
            self._maybe_remute_speakers()
        if "eq_type" in new:
            st.eq_type = new["eq_type"]
        if not self._bands_timer.isActive():
            if "eq_target_bit" in new:
                st.eq_target = new["eq_target_bit"]
            if "eq_7band_nibbles" in new:
                st.bands = list(new["eq_7band_nibbles"])
        if "bass_db" in new and not self._bass_timer.isActive():
            st.bass_db = new["bass_db"]
        if "treble_db" in new and not self._treble_timer.isActive():
            st.treble_db = new["treble_db"]
        if "le_audio_enabled" in new:
            if self._le_audio_switch.on_state(bool(new["le_audio_enabled"])) == "confirmed":
                self._stop_le_audio_timers()
            st.le_audio_enabled = self._le_audio_switch.displayed
        for key in ("bt_out_enabled", "auracast_tx_active", "auracast_tx_private"):
            if key in new:
                setattr(st, key, bool(new[key]))

    def _ev_fw_version(self, ev: dict) -> None:
        self.state.fw_all = ev["version"]

    def _ev_fw_short_version(self, ev: dict) -> None:
        self.state.fw_short = ev["version"]
        if fw_supports_speakers(self.state.fw_short) and not self._speakers_queried and self.controls_allowed:
            self._speakers_queried = True
            self.send(cmd_get_speakers_status())

    def _ev_speakers_status(self, ev: dict) -> None:
        self.state.speakers_jack = bool(ev.get("jack_inserted"))
        if ev.get("on_applied"):
            self.state.speakers_on = True
        elif ev.get("off_applied"):
            self.state.speakers_on = False

    # Tant qu'un réglage local attend d'être envoyé, l'écho du précédent ne doit pas l'écraser.

    def _ev_volume(self, ev: dict) -> None:
        if not self._volume_echo_stale(ev["volume"]):
            self.state.volume = max(0, min(self.state.volume_max, ev["volume"]))

    def _ev_mute(self, ev: dict) -> None:
        self.state.muted = bool(ev["muted"])

    def _ev_source(self, ev: dict) -> None:
        if self._source_switch.on_event(ev, time.monotonic()) == "confirmed":
            self._source_poll_timer.stop()
        self.state.source = self._source_switch.displayed

    def _ev_source_ack(self, ev: dict) -> None:
        self._source_switch.on_event(ev, time.monotonic())

    def _ev_source_error(self, ev: dict) -> None:
        # state.source est encore la source demandée ; la platine refuse AURA pendant sa diffusion.
        blocked = (self._source_switch.target or self.state.source) == "AURA" and self.state.auracast_tx_active
        self._source_poll_timer.stop()
        self._source_switch.on_event(ev, time.monotonic())
        self.state.source = self._source_switch.confirmed
        self.toast.emit(
            _("Stop the Auracast™ broadcast first (Broadcast section).")
            if blocked
            else _("The source cannot be changed right now."),
            "warning",
        )
        self._reread_sys2()

    def _ev_le_audio(self, ev: dict) -> None:
        if self._le_audio_switch.on_state(bool(ev["enabled"])) == "confirmed":
            self._stop_le_audio_timers()
        self.state.le_audio_enabled = self._le_audio_switch.displayed

    def _ev_le_audio_ack(self, _ev: dict) -> None:
        pass

    def _ev_playback_state(self, ev: dict) -> None:
        self.state.playing = bool(ev["playing"])

    def _ev_sonic_play(self, ev: dict) -> None:
        stype = int(ev["sonic_type"])
        if ev["playing"]:
            self.state.sonic_playing = stype
        elif self.state.sonic_playing == stype:
            self.state.sonic_playing = None

    def _ev_sonic_timer(self, ev: dict) -> None:
        if ev["sonic_type"] in (1, 2, 4) and ev["timer_val"] > 0:
            self.state.sonic_timers[ev["sonic_type"]] = int(ev["timer_val"])

    def _ev_sonic_volume(self, ev: dict) -> None:
        if ev["sonic_type"] in (1, 2, 4):
            self.state.sonic_volumes[ev["sonic_type"]] = max(0, min(100, int(ev["volume"])))

    def _ev_eq_target(self, ev: dict) -> None:
        self.state.eq_type = ev["eq_type"] or self.state.eq_type
        if not self._bands_timer.isActive():
            self.state.eq_target = ev["eq_bit"]

    def _ev_eq_7band_low(self, ev: dict) -> None:
        if not self._bands_timer.isActive():
            self.state.bands[0:4] = ev["values"]

    def _ev_eq_7band_high(self, ev: dict) -> None:
        if not self._bands_timer.isActive():
            self.state.bands[4:7] = ev["values"]

    def _ev_bass(self, ev: dict) -> None:
        if not self._bass_timer.isActive():
            self.state.bass_db = ev["db"]

    def _ev_treble(self, ev: dict) -> None:
        if not self._treble_timer.isActive():
            self.state.treble_db = ev["db"]

    def _ev_grey_bass(self, ev: dict) -> None:
        self.state.grey_bass_mask = ev["mask"]

    def _ev_grey_treble(self, ev: dict) -> None:
        self.state.grey_treble_mask = ev["mask"]

    def _ev_bt_out_ctrl(self, ev: dict) -> None:
        self.state.bt_out_enabled = bool(ev["enabled"])

    def _ev_bt_out_paired(self, ev: dict) -> None:
        self.state.bt_paired = list(ev["devices"])

    def _ev_bt_out_discovered(self, ev: dict) -> None:
        self.state.bt_discovered = list(ev["devices"])

    def _ev_auracast_rx_current(self, ev: dict) -> None:
        self.state.aura_rx_status = ev["status"]
        self.state.aura_rx_name = ev["name"]

    def _ev_auracast_rx_list(self, ev: dict) -> None:
        self.state.aura_broadcasts = list(ev["broadcasts"])

    def _ev_auracast_tx_mode(self, ev: dict) -> None:
        self.state.auracast_tx_active = bool(ev["active"])
        self.state.auracast_tx_private = bool(ev["private"])

    def _ev_auracast_tx_passwd(self, ev: dict) -> None:
        self.state.auracast_password = ev["password"]

    # ---------------- Mise à jour du firmware ----------------

    def start_ota(
        self,
        path: Path,
        target_version: str | None,
        official_md5: str | None = None,
        expected_md5: str | None = None,
    ) -> bool:
        """Lance le transfert ; False (avec un message) si c'est impossible.

        Un refus ne change rien au transfert ou à la vérification déjà en cours.
        """
        if self.ota.is_active or self.ota.is_verifying:
            self.toast.emit(_("A firmware update is already in progress."), "warning")
            return False
        if self._closed or not self.connected:
            self.toast.emit(_("Turntable disconnected."), "warning")
            return False
        for timer in self._timers:
            timer.stop()
        self._source_switch.cancel()
        self._le_audio_switch.cancel()
        self.client.set_queue_paused(True)
        set_keep_awake(True)
        try:
            self.ota.start(
                path,
                target_version=target_version,
                current_version=self.state.fw_short,
                official_md5=official_md5,
                expected_md5=expected_md5,
                device_id=self.state.mac,
            )
        except Exception as exc:
            set_keep_awake(False)
            self.client.set_queue_paused(False)
            self.state.source = self._source_switch.confirmed
            self.state.le_audio_enabled = self._le_audio_switch.confirmed
            self._reread_sys2()
            self.state_changed.emit()
            self.toast.emit(_("The update could not be started: {error}").format(error=exc), "error")
            return False
        self.state_changed.emit()
        self._sync_controls()
        return True

    def cancel_ota(self) -> bool:
        return self.ota.cancel()

    def _on_ota_complete(self, outcome: str, message: str) -> None:
        self._verify_timer.stop()
        set_keep_awake(False)
        if self._closed:
            return
        self.client.set_queue_paused(False)
        log.info("Mise à jour du firmware : %s — %s", outcome, message)
        self._sync_controls()
        self.ota_finished.emit(outcome, message)

    def _on_ota_verify_needed(self, link_lost: bool) -> None:
        if self._closed or not self.ota.is_verifying:
            return
        self.client.set_queue_paused(False)
        self._verify_link_lost = link_lost
        self._sync_controls()
        if not self._verify_timer.isActive():
            self._verify_attempts = 0
            self._verify_linked_ticks = 0
            self._verify_timer.start()

    def _on_ota_verify_tick(self) -> None:
        if not self.ota.is_verifying:
            self._verify_timer.stop()
            return
        if self.busy:
            return
        if self.connected:
            if not self._verify_link_lost:
                self._verify_linked_ticks += 1
                if self._verify_linked_ticks < OTA_VERIFY_STILL_LINKED_TICKS:
                    return
                self.ota.allow_version_check()
            # Normalement déjà demandée à la connexion ; répétée si la réponse s'est perdue.
            self.send(cmd_get_fw_version())
            return
        if self._verify_attempts >= OTA_VERIFY_MAX_ATTEMPTS:
            self._verify_timer.stop()
            self.ota.verification_unavailable(_("Could not reconnect to the turntable."))
            return
        self._verify_attempts += 1
        self.ota_progress.emit(
            100,
            _("Checking the result: reconnecting to the turntable (attempt {attempt} of {total})…").format(
                attempt=self._verify_attempts, total=OTA_VERIFY_MAX_ATTEMPTS
            ),
        )
        self.start_connection()
