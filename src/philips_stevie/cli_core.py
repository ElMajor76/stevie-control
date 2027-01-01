"""Cœur de la ligne de commande, commun à Linux et Windows (sans GLib ni bleak)."""

from __future__ import annotations

from abc import ABC, abstractmethod
import argparse
from dataclasses import dataclass
import json
import re
import sys
import time
import unicodedata
from typing import Any, Callable, Iterable, Protocol

from . import __version__, fota
from .config import ConfigStore, saved_language
from .fota import check_latest_firmware, parse_strict_version
from .i18n import _, pgettext, setup
from .protocol import (
    EQ_7BAND_LABELS,
    EQ_SIMPLE_PRESETS,
    REMOTE_KEYS,
    SONIC_TIMERS_ALPHA_BETA,
    SONIC_TIMERS_PINK,
    SONIC_TYPES,
    SOURCE_IDS,
    SOURCE_LABELS,
    Packet,
    cmd_connect_access,
    cmd_get_all_fw_version,
    cmd_get_eq_7band_high,
    cmd_get_eq_7band_low,
    cmd_get_fw_version,
    cmd_get_playback_ctrl,
    cmd_get_speakers_status,
    cmd_get_sonic_play,
    cmd_get_sonic_timer,
    cmd_get_sonic_volume,
    cmd_get_system_value2,
    cmd_get_system_value3,
    cmd_get_system_value4,
    cmd_remote_key,
    cmd_set_bass,
    cmd_set_eq_7band,
    cmd_set_eq_simple,
    cmd_set_mute,
    cmd_set_sonic_play,
    cmd_set_sonic_timer,
    cmd_set_sonic_volume,
    cmd_set_source,
    cmd_set_speakers,
    cmd_set_treble,
    cmd_set_volume,
    db_to_wire,
    decode_system_state,
    fw_supports_speakers,
    parse_event,
)

# Valeurs acceptées dans toutes les langues : l'analyse ne dépend jamais de la langue affichée.
SOURCE_ALIASES: dict[str, str] = {
    "phono": "PHONO",
    "vinyle": "PHONO",
    "vinyl": "PHONO",
    "bt": "BLUETOOTH",
    "bluetooth": "BLUETOOTH",
    "audio_in": "AUDIO_IN",
    "audio-in": "AUDIO_IN",
    "aux": "AUDIO_IN",
    "line": "AUDIO_IN",
    "aura": "AURA",
    "auracast": "AURA",
}

EQ_ALIASES: dict[str, int] = {
    **{key: bit for bit, key, _label in EQ_SIMPLE_PRESETS},
    "equilibre": 0x04,
    "chaleureux": 0x02,
    "lumineux": 0x01,
    "puissant": 0x08,
    "clair": 0x10,
    "perso": 0x80,
    "personnalise": 0x80,
}

KEY_ALIASES: dict[str, str] = {
    "power": "POWER",
    "mute": "MUTE",
    "play": "PLAY_PAUSE",
    "play_pause": "PLAY_PAUSE",
    "pause": "PLAY_PAUSE",
    "next": "NEXT",
    "prev": "PREV",
    "vol_up": "VOL_UP",
    "vol_down": "VOL_DOWN",
    "eq": "EQ",
    "phono": "PHONO",
    "bt": "BT",
    "audio_in": "AUDIO_IN",
    "aura": "AURACAST",
    "auracast": "AURACAST",
    "bt_out": "BT_OUT",
}

SONIC_ALIASES: dict[str, int] = {
    "relax": 1,
    "relaxation": 1,
    "alpha": 1,
    "focus": 2,
    "concentration": 2,
    "beta": 2,
    "mask": 4,
    "masquage": 4,
    "masking": 4,
    "pink": 4,
}


def _strip_accents_lower(s: str) -> str:
    decomposed = unicodedata.normalize("NFKD", s.strip().casefold())
    return "".join(ch for ch in decomposed if not unicodedata.combining(ch))


from .source_switch import SOURCE_SWITCH_TIMEOUT_S

# Codes retour (2 est réservé aux erreurs de syntaxe d'argparse)
EXIT_ERROR = 1
EXIT_POWER_UNCONFIRMED = 3
EXIT_SPEAKERS_UNSUPPORTED = 4

VOLUME_MAX = 32
WRITE_GAP_S = 0.08  # la platine exige au moins 70 ms entre deux commandes
CONFIRM_TIMEOUT_S = 3.0
SOURCE_CONFIRM_TIMEOUT_S = SOURCE_SWITCH_TIMEOUT_S  # AURA : environ 3,7 s après l'ACK, plus de 8 s déjà observées
READBACK_INTERVAL_S = 1.0


class LinkLostError(RuntimeError):
    """La liaison BLE a été coupée avant la réponse attendue."""


@dataclass(frozen=True)
class Message:
    """Trame valide reçue de la platine et son événement décodé éventuel."""

    pkt: Packet
    event: dict


@dataclass(frozen=True)
class Command:
    """Commande SET et façon de vérifier sa prise en compte.

    ``read`` extrait d'un message la valeur annoncée par la platine, ou None s'il ne la porte pas.
    ``readback`` est la requête de relecture envoyée si la confirmation tarde.
    ``show`` donne le texte affiché d'une valeur ; les comparaisons portent toujours sur la valeur.
    """

    label: str
    frame: bytes
    expected: Any
    read: Callable[[Message], Any]
    readback: bytes | None = None
    timeout_s: float = CONFIRM_TIMEOUT_S
    show: Callable[[Any], str] = str


class DeviceInfo(Protocol):
    """Ce que la CLI affiche et mémorise de la platine, quel que soit le transport."""

    address: str

    @property
    def display_name(self) -> str: ...


class BaseSession(ABC):
    """Connexion à la platine, toujours refermée en sortie du bloc ``with``.

    Le transport (BlueZ ou bleak) est fourni par les sous-classes, qui appellent
    ``_on_packet`` et ``_on_disconnect``.
    """

    def __init__(self, config: ConfigStore) -> None:
        self.config = config
        self.messages: list[Message] = []
        self.link_lost = False
        self.dev: DeviceInfo | None = None

    @abstractmethod
    def _connect(self) -> None:
        """Ouvre la liaison et renseigne ``dev``."""

    @abstractmethod
    def _close(self) -> None:
        """Referme la liaison, même après une connexion incomplète."""

    @abstractmethod
    def _send(self, frame: bytes) -> None:
        """Écrit une trame en attendant la fin de l'écriture."""

    @abstractmethod
    def pump(self, duration_s: float) -> None:
        """Laisse arriver les événements de la platine pendant ``duration_s``."""

    def __enter__(self) -> BaseSession:
        try:
            self._connect()
            assert self.dev is not None
            self.config.last_mac = self.dev.address
            self.config.last_name = self.dev.display_name
            self.write(cmd_connect_access(self.config.device_id))
        except BaseException:
            self._close()
            raise
        return self

    def __exit__(self, *_exc: object) -> None:
        self._close()

    def _on_packet(self, pkt: Packet) -> None:
        if pkt.checksum_ok:
            self.messages.append(Message(pkt, parse_event(pkt) or {"type": None}))

    def _on_disconnect(self) -> None:
        self.link_lost = True

    def write(self, frame: bytes) -> None:
        self._send(frame)
        self.pump(WRITE_GAP_S)

    def _check_link(self) -> None:
        if self.link_lost:
            raise LinkLostError(_("Bluetooth link lost before the turntable answered."))

    def read_volume_state(self) -> dict:
        """Relit volume et sourdine ; erreur si la platine ne répond pas."""
        mark = len(self.messages)
        for _attempt in range(2):
            self.write(cmd_get_system_value2())
            deadline = time.monotonic() + READBACK_INTERVAL_S
            while True:
                for msg in self.messages[mark:]:
                    if msg.event["type"] == "sys2":
                        state = decode_system_state(msg.event["raw"])
                        # Octet de sourdine : 1 = activée, 2 = désactivée, sinon état inconnu.
                        if state.get("mute_raw", "")[:2] not in ("01", "02"):
                            state["mute"] = None
                        return state
                self._check_link()
                if time.monotonic() >= deadline:
                    break
                self.pump(0.04)
        raise RuntimeError(_("The state of the turntable could not be read: no command was sent."))

    def execute(self, cmd: Command) -> None:
        """Envoie une commande et attend que la platine annonce la valeur demandée."""
        self.pump(0.02)  # vide les événements déjà arrivés : ils ne confirment pas cette commande
        self._check_link()
        mark = len(self.messages)
        start = time.monotonic()
        self.write(cmd.frame)
        next_readback = start + READBACK_INTERVAL_S
        seen: Any = None
        while True:
            while mark < len(self.messages):
                value = cmd.read(self.messages[mark])
                mark += 1
                if value == cmd.expected:
                    return
                if value is not None:
                    seen = value
            self._check_link()
            now = time.monotonic()
            if now >= start + cmd.timeout_s:
                break
            if cmd.readback is not None and now >= next_readback:
                self.write(cmd.readback)
                next_readback = time.monotonic() + READBACK_INTERVAL_S
            else:
                self.pump(0.04)
        raise RuntimeError(self._unconfirmed_text(cmd, seen))

    def _unconfirmed_text(self, cmd: Command, seen: Any) -> str:
        # TRANSLATORS: {label} is the setting that was changed, for example “Volume”
        text = _("{label}: command sent but not confirmed by the turntable.")
        if seen is not None:
            # TRANSLATORS: {label} is the setting that was changed, for example “Volume”
            text = _(
                "{label}: command sent but not confirmed by the turntable "
                "(requested: {expected}, reported: {seen})."
            )
        text = text.format(label=cmd.label, expected=cmd.show(cmd.expected), seen=cmd.show(seen))
        access = [m.event["code"] for m in self.messages if m.event["type"] == "connect_access"]
        if access and access[-1] == 2:
            pairing = _("Pairing required: press the Play/Pause button (▶⏸) on the turntable, then try again.")
            text = f"{text} {pairing}"
        return text


@dataclass(frozen=True)
class Context:
    """Configuration et ouverture d'une session, transmises à chaque commande."""

    config: ConfigStore
    open_session: Callable[[ConfigStore], BaseSession]

    def session(self) -> BaseSession:
        return self.open_session(self.config)


# --- Commandes vérifiables ---
# Les ACK de la platine reprennent les paramètres de la commande.
# Ceux que parse_event ne restitue pas sont lus dans le paquet.

def _from_sys2(msg: Message, field: str) -> Any:
    return decode_system_state(msg.event["raw"]).get(field) if msg.event["type"] == "sys2" else None


def _volume_command(level: int) -> Command:
    def read(msg: Message) -> int | None:
        return msg.event["volume"] if msg.event["type"] == "volume" else _from_sys2(msg, "volume")

    return Command(_("Volume"), cmd_set_volume(level), level, read, cmd_get_system_value2())


def _mute_text(muted: bool) -> str:
    # TRANSLATORS: state of the mute setting
    return pgettext("mute", "on") if muted else pgettext("mute", "off")


def _mute_command(muted: bool) -> Command:
    def read(msg: Message) -> bool | None:
        ev = msg.event
        if ev["type"] == "mute":
            return bool(ev["muted"])
        if ev["type"] == "mute_ack":
            return {1: True, 2: False}.get(ev["code"])
        if ev["type"] == "sys2":
            return {"01": True, "02": False}.get(decode_system_state(ev["raw"]).get("mute_raw", "")[:2])
        return None

    return Command(
        _("Mute"), cmd_set_mute(muted), muted, read, cmd_get_system_value2(), show=_mute_text
    )


def _source_command(src: str) -> Command:
    def read(msg: Message) -> str | None:
        ev = msg.event
        if ev["type"] == "source_error":
            raise RuntimeError(
                _("Source: the turntable refused the change (code {code}).").format(code=ev["code"])
            )
        if ev["type"] == "source":
            return ev["name"]
        # L'ACK (7, 1, 98) signifie « commande reçue », pas « source changée ».
        return _from_sys2(msg, "src_current")

    return Command(
        _("Source"), cmd_set_source(SOURCE_IDS[src]), src, read, cmd_get_system_value2(), SOURCE_CONFIRM_TIMEOUT_S
    )


def _eq_command(bit: int) -> Command:
    def read(msg: Message) -> int | None:
        ev = msg.event
        if ev["type"] == "eq_target":
            return ev["eq_bit"]
        if ev["type"] == "eq_target_ack":
            return msg.pkt.code_l | ((msg.pkt.code_h & 0x0F) << 8)
        return _from_sys2(msg, "eq_target_bit")

    return Command(_("Sound style"), cmd_set_eq_simple(bit, eq_type=1), bit, read, cmd_get_system_value2())


def _tone_command(kind: str, label: str, db: int) -> Command:
    def read(msg: Message) -> int | None:
        return msg.event["wire"] if msg.event["type"] == kind else _from_sys2(msg, f"{kind}_wire")

    wire = db_to_wire(db)
    frame = cmd_set_bass(wire) if kind == "bass" else cmd_set_treble(wire)
    return Command(label, frame, wire, read, cmd_get_system_value2())


def _eq_band_commands(bands: list[int]) -> list[Command]:
    wires = [db_to_wire(b) for b in bands]
    low, high = cmd_set_eq_7band(wires)

    def reader(part: int, kind: str) -> Callable[[Message], list[int] | None]:
        def read(msg: Message) -> list[int] | None:
            ev = msg.event
            if ev["type"] == kind or (ev["type"] == "eq_7band_ack" and ev["part"] == part):
                return ev["values"]
            return None

        return read

    return [
        Command(
            _("Equalizer (bands 1 to 4)"), low, wires[:4], reader(1, "eq_7band_low"), cmd_get_eq_7band_low()
        ),
        Command(
            _("Equalizer (bands 5 to 7)"), high, wires[4:], reader(2, "eq_7band_high"), cmd_get_eq_7band_high()
        ),
    ]


def _sonic_text(playing: bool) -> str:
    # TRANSLATORS: state of the Sonic mode (soundscapes)
    return pgettext("Sonic mode", "on") if playing else pgettext("Sonic mode", "off")


def _sonic_play_command(stype: int, play: bool) -> Command:
    def read(msg: Message) -> bool | None:
        if msg.event["type"] in ("sonic_play", "sonic_play_ack") and msg.pkt.data_l == stype:
            return {1: False, 2: True}.get(msg.pkt.code_l)
        return None

    return Command(
        _("Sonic mode"), cmd_set_sonic_play(stype, play), play, read, cmd_get_sonic_play(stype), show=_sonic_text
    )


def _sonic_timer_command(stype: int, timer: int) -> Command:
    def read(msg: Message) -> int | None:
        if msg.event["type"] in ("sonic_timer", "sonic_timer_ack") and msg.pkt.data_l == stype:
            return msg.pkt.code_l | (msg.pkt.code_h << 8)
        return None

    return Command(_("Sonic timer"), cmd_set_sonic_timer(stype, timer), timer, read, cmd_get_sonic_timer(stype))


def _sonic_volume_command(stype: int, vol: int) -> Command:
    def read(msg: Message) -> int | None:
        if msg.event["type"] in ("sonic_volume", "sonic_volume_ack") and msg.pkt.code_l == stype:
            return msg.pkt.data_l | (msg.pkt.data_h << 8)
        return None

    return Command(_("Sonic volume"), cmd_set_sonic_volume(stype, vol), vol, read, cmd_get_sonic_volume(stype))


def _key_command(key: str) -> Command:
    def read(msg: Message) -> int | None:
        return msg.pkt.code_h if msg.event["type"] == "remote_key_ack" else None

    # Pas de relecture : une touche n'a pas d'état, et la renvoyer l'actionnerait deux fois.
    return Command(_("Button {key}").format(key=key), cmd_remote_key(REMOTE_KEYS[key]), REMOTE_KEYS[key], read)


def _execute_all(ctx: Context, commands: Iterable[Command]) -> None:
    """Exécute les commandes dans l'ordre et s'arrête à la première non confirmée."""
    done: list[str] = []
    with ctx.session() as session:
        for cmd in commands:
            try:
                session.execute(cmd)
            except Exception as exc:
                if done:
                    raise RuntimeError(
                        _("{error} Already applied: {settings}.").format(error=exc, settings=", ".join(done))
                    ) from exc
                raise
            done.append(cmd.label)


def _fetch_state_dict(ctx: Context, require_state: bool = True) -> dict:
    """Lit l'état complet ; None signale une valeur que la platine n'a pas communiquée."""
    queries = [
        cmd_get_system_value4(),
        cmd_get_system_value2(),
        cmd_get_system_value3(),
        cmd_get_all_fw_version(),
        cmd_get_fw_version(),
        cmd_get_playback_ctrl(),
        cmd_get_sonic_play(1),
        cmd_get_sonic_play(2),
        cmd_get_sonic_play(4),
    ]
    raw: dict[str, bytes] = {}
    fw_all = ""
    fw_short = ""
    playback_playing: bool | None = None
    sonic: dict[int, bool] = {}
    with ctx.session() as session:
        for frame in queries:
            session.write(frame)
        deadline = time.monotonic() + 1.8
        mark = 0
        while True:
            for msg in session.messages[mark:]:
                mark += 1
                ev = msg.event
                t = ev["type"]
                if t in ("sys2", "sys3", "sys4"):
                    raw[t] = ev["raw"]
                elif t == "fw_version":
                    fw_all = ev["version"]
                elif t == "fw_short_version":
                    fw_short = ev["version"]
                elif t == "playback_state":
                    playback_playing = bool(ev["playing"])
                elif t == "sonic_play":
                    sonic[int(ev["sonic_type"])] = bool(ev["playing"])
            complete = len(raw) == 3 and fw_all and fw_short and playback_playing is not None and len(sonic) == 3
            if complete:
                break
            session._check_link()  # un état partiel ne doit pas passer pour l'état réel
            if time.monotonic() >= deadline:
                break
            session.pump(0.04)
        dev = session.dev
    assert dev is not None
    st = decode_system_state(raw.get("sys2"), raw.get("sys3"), raw.get("sys4"))
    if require_state and st.get("volume") is None:
        raise RuntimeError(_("The state of the turntable could not be read: it did not answer in time."))
    src = st.get("src_current")
    return {
        "name": dev.display_name,
        "mac": dev.address,
        "source": src,
        "standby": st.get("standby"),
        # Destiné aux programmes : jamais traduit.
        "source_label": SOURCE_LABELS.get(src, src) if src else None,
        "volume": st.get("volume"),
        "volume_max": st.get("volume_max", VOLUME_MAX),
        "mute": st.get("mute"),
        "eq_target_bit": st.get("eq_target_bit"),
        "eq_type": st.get("eq_type", 1),
        "bass_db": st.get("bass_db"),
        "treble_db": st.get("treble_db"),
        "eq_7band_wire": st.get("eq_7band_nibbles"),
        "bt_out_enabled": st.get("bt_out_enabled"),
        "auracast_tx_active": st.get("auracast_tx_active"),
        "playback_playing": playback_playing,
        "sonic_playing": next((t for t, playing in sonic.items() if playing), None),
        "fw_all": fw_all,
        "fw_short": fw_short,
    }


def _unknown() -> str:
    # TRANSLATORS: value that the turntable did not report
    return _("unknown")


def _on_off(value: bool | None, on: str, off: str) -> str:
    return _unknown() if value is None else (on if value else off)


def _db_text(value: int | None) -> str:
    return _unknown() if value is None else _("{value} dB").format(value=value)


def _print_table(rows: list[tuple[str, str]]) -> None:
    """Aligne les valeurs selon la largeur affichée des libellés (idéogrammes doubles, accents nuls)."""

    def width(text: str) -> int:
        return sum(
            0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in "WF" else 1 for ch in text
        )

    column = max(width(label) for label, _value in rows)
    for label, value in rows:
        print(f"{label}{' ' * (column - width(label))} : {value}")


def _cmd_status(args: argparse.Namespace, ctx: Context) -> int:
    info = _fetch_state_dict(ctx)
    if args.json:
        print(json.dumps(info, indent=2, ensure_ascii=False))
        return 0
    volume = _("{volume} / {maximum} [MUTED]") if info["mute"] else _("{volume} / {maximum}")
    if info["source"]:
        source_value = f"{_(info['source_label'])} ({info['source']})"
    elif info["standby"]:
        source_value = _("Standby")
    else:
        source_value = _unknown()
    rows = [
        (_("Turntable"), f"{info['name']} ({info['mac']})"),
        # TRANSLATORS: power state of the turntable, as opposed to standby
        (_("Power"), _("Standby") if info["standby"] else _("On")),
        (_("Source"), source_value),
        (_("Volume"), volume.format(volume=info["volume"], maximum=info["volume_max"])),
        (_("Bass"), _db_text(info["bass_db"])),
        (_("Treble"), _db_text(info["treble_db"])),
    ]
    if info["eq_7band_wire"]:
        bands_str = "  ".join(
            f"{_(lbl)}:{w - 6:+d}" for lbl, w in zip(EQ_7BAND_LABELS, info["eq_7band_wire"])
        )
        rows.append((_("Equalizer"), bands_str))
    # TRANSLATORS: state of the Bluetooth output (BT Out)
    rows.append(("BT Out", _on_off(info["bt_out_enabled"], pgettext("BT Out", "On"), pgettext("BT Out", "Off"))))
    rows.append((
        "Auracast",
        # TRANSLATORS: state of the Auracast broadcast sent by the turntable
        _on_off(info["auracast_tx_active"], pgettext("Auracast", "Broadcasting"), pgettext("Auracast", "Stopped")),
    ))
    if info["sonic_playing"]:
        name = next(label for stype, label, _sub in SONIC_TYPES if stype == info["sonic_playing"])
        rows.append(("Sonic", _(name)))
    if info["fw_short"]:
        rows.append(("FW (FOTA)", info["fw_short"]))
    if info["fw_all"]:
        rows.append(("Firmware", info["fw_all"].replace("\n", " • ")))
    _print_table(rows)
    return 0


def _cmd_vol(args: argparse.Namespace, ctx: Context) -> int:
    raw = args.value.strip()
    if not re.fullmatch(r"[+-]?[0-9]+", raw) or abs(int(raw)) > VOLUME_MAX:
        raise ValueError(
            _("Invalid volume: {value} (expected: 0..{maximum}, +N or -N).").format(value=args.value, maximum=VOLUME_MAX)
        )
    if raw[0] not in "+-":
        _execute_all(ctx, [_volume_command(int(raw))])
        print(_("Volume: {level}").format(level=int(raw)))
        return 0

    with ctx.session() as session:
        st = session.read_volume_state()
        cur, vmax = st.get("volume"), st.get("volume_max")
        if cur is None or not vmax:
            raise RuntimeError(_("The current volume could not be read: no command was sent."))
        target = max(0, min(vmax, cur + int(raw)))
        session.execute(_volume_command(target))
    print(_("Volume: {level} / {maximum}").format(level=target, maximum=vmax))
    return 0


def _cmd_mute(args: argparse.Namespace, ctx: Context) -> int:
    mode = (args.state or "toggle").lower()
    if mode not in ("on", "off", "toggle"):
        raise ValueError(_("Invalid value for {command} (choices: {choices}).").format(command="mute", choices="on, off, toggle"))
    with ctx.session() as session:
        if mode == "toggle":
            muted_now = session.read_volume_state().get("mute")
            if muted_now is None:
                raise RuntimeError(_("The mute state could not be read: no command was sent."))
            new_state = not muted_now
        else:
            new_state = mode == "on"
        session.execute(_mute_command(new_state))
    print(_("Mute: on") if new_state else _("Mute: off"))
    return 0


def _cmd_source(args: argparse.Namespace, ctx: Context) -> int:
    key = _strip_accents_lower(args.name)
    src = SOURCE_ALIASES.get(key)
    if not src:
        raise ValueError(
            _("Unknown source: {name} (choices: {choices}).").format(
                name=args.name, choices=", ".join(sorted(SOURCE_ALIASES))
            )
        )
    _execute_all(ctx, [_source_command(src)])
    print(_("Source: {name}").format(name=_(SOURCE_LABELS.get(src, src))))
    return 0


def _cmd_eq(args: argparse.Namespace, ctx: Context) -> int:
    key = _strip_accents_lower(args.style)
    if key not in EQ_ALIASES:
        raise ValueError(
            _("Unknown sound style: {name} (choices: {choices}).").format(
                name=args.style, choices=", ".join(key for _bit, key, _label in EQ_SIMPLE_PRESETS)
            )
        )
    bit = EQ_ALIASES[key]
    label = next(name for value, _key, name in EQ_SIMPLE_PRESETS if value == bit)
    _execute_all(ctx, [_eq_command(bit)])
    print(_("Sound style: {name}").format(name=_(label)))
    return 0


def _cmd_preset(args: argparse.Namespace, ctx: Context) -> int:
    presets = ctx.config.get_eq_presets()
    if args.action == "list":
        for name, val in presets.items():
            bands = " ".join(f"{b:+d}" for b in val["bands"])
            settings = _("Bass {bass} dB, treble {treble} dB").format(
                bass=f"{val['bass']:+d}", treble=f"{val['treble']:+d}"
            )
            print(f"- {ctx.config.preset_label(name)}  [{settings} | {bands}]")
        return 0
    if args.action == "apply":
        if not args.name:
            raise ValueError(_("Give the name of the preset to apply."))
        # Le nom affiché l'emporte ; le nom enregistré reste accepté dans toutes les langues.
        wanted = _strip_accents_lower(args.name)
        names = [(ctx.config.preset_label(key), key) for key in presets] + [(key, key) for key in presets]
        match_name = next((key for name, key in names if _strip_accents_lower(name) == wanted), None)
        if not match_name:
            raise ValueError(_("Preset not found: {name}").format(name=args.name))
        p = presets[match_name]
        commands = [
            _eq_command(0x80),
            *_eq_band_commands(p["bands"]),
            _tone_command("bass", _("Bass"), p["bass"]),
            _tone_command("treble", _("Treble"), p["treble"]),
        ]
        _execute_all(ctx, commands)
        print(_("Preset applied: {name}").format(name=ctx.config.preset_label(match_name)))
        return 0
    raise ValueError(_("Unknown preset action: {action}").format(action=args.action))


def _cmd_sonic(args: argparse.Namespace, ctx: Context) -> int:
    mode = _strip_accents_lower(args.mode)
    if mode == "off":
        if args.timer is not None or args.vol is not None:
            raise ValueError(_("--timer and --vol cannot be used with “sonic off”."))
        _execute_all(ctx, [_sonic_play_command(t, False) for t in (1, 2, 4)])
        print(_("Sonic mode: off"))
        return 0
    stype = SONIC_ALIASES.get(mode)
    if stype is None:
        raise ValueError(
            _("Unknown Sonic mode: {name} (choices: {choices}).").format(
                name=args.mode, choices="off, relax, focus, mask"
            )
        )
    commands: list[Command] = []
    if args.timer is not None:
        timers = dict(SONIC_TIMERS_PINK if stype == 4 else SONIC_TIMERS_ALPHA_BETA)
        if args.timer not in timers:
            choices = ", ".join(f"{code} = {_(label)}" for code, label in timers.items())
            raise ValueError(
                _("Invalid timer for {mode}: {value} (choices: {choices}).").format(
                    mode=args.mode, value=args.timer, choices=choices
                )
            )
        commands.append(_sonic_timer_command(stype, args.timer))
    if args.vol is not None:
        if not 0 <= args.vol <= 100:
            raise ValueError(_("Invalid Sonic volume: {value} (expected: 0..100).").format(value=args.vol))
        commands.append(_sonic_volume_command(stype, args.vol))
    commands.append(_sonic_play_command(stype, True))
    _execute_all(ctx, commands)
    print(_("Sonic mode: {mode} on").format(mode=args.mode))
    return 0


def _cmd_key(args: argparse.Namespace, ctx: Context) -> int:
    key = KEY_ALIASES.get(_strip_accents_lower(args.key))
    if not key:
        raise ValueError(
            _("Unknown button: {name} (choices: {choices}).").format(
                name=args.key, choices=", ".join(sorted(KEY_ALIASES))
            )
        )
    with ctx.session() as session:
        session.pump(0.02)
        session._check_link()  # une coupure antérieure à l'envoi reste une erreur ordinaire
        try:
            session.execute(_key_command(key))
        except Exception:
            session.pump(0.3)  # le signal de déconnexion peut suivre de peu l'échec d'écriture
            if key != "POWER" or not session.link_lost:
                raise
            print(
                _(
                    "POWER button: the turntable closed the connection before acknowledging. "
                    "It has probably gone into standby, but this is not confirmed."
                ),
                file=sys.stderr,
            )
            return EXIT_POWER_UNCONFIRMED
    print(_("Button sent: {key}").format(key=key))
    return 0


def _cmd_fw_check(args: argparse.Namespace, ctx: Context) -> int:
    print(_(fota.FIRMWARE_CHECK_NOTICE), file=sys.stderr, flush=True)
    mac = args.mac or ctx.config.last_mac
    norm_ver = parse_strict_version(args.version)
    if args.version and not norm_ver:
        raise ValueError(
            _("Invalid value for {command} (choices: {choices}).").format(command="--version", choices="XX.YY.ZZ, V55")
        )
    if not mac or not norm_ver:
        info = _fetch_state_dict(ctx, require_state=False)
        mac = mac or info["mac"]
        norm_ver = norm_ver or parse_strict_version(info["fw_short"])
        if not norm_ver:
            raise RuntimeError(_("The firmware version of the turntable could not be read."))
    print(
        _("Checking the official Philips server for {model} ({address}), current version: {version}…").format(
            model=args.model, address=mac, version=norm_ver
        )
    )
    res = check_latest_firmware(mac=mac, current_version=norm_ver, model_name=args.model)
    if res.update_available:
        print(_("Update available: {version}").format(version=res.latest_version))
        if res.md5_hash:
            print(f"MD5: {res.md5_hash}")
        if res.whats_new:
            print(_("What’s new:"))
            print(res.whats_new)
    else:
        print(_("Up to date: {message}").format(message=res.message))
    return 0


def _read_event(session: BaseSession, frame: bytes, want: str, timeout_s: float = 1.5) -> dict | None:
    """Envoie `frame` et renvoie le premier événement de type `want`, ou None à l'expiration."""
    session.pump(0.02)
    session._check_link()
    mark = len(session.messages)
    session.write(frame)
    deadline = time.monotonic() + timeout_s
    while True:
        while mark < len(session.messages):
            ev = session.messages[mark].event
            mark += 1
            if ev["type"] == want:
                return ev
        session._check_link()
        if time.monotonic() >= deadline:
            return None
        session.pump(0.04)


def _cmd_speakers(args: argparse.Namespace, ctx: Context) -> int:
    action = (args.action or "status").lower()
    if action not in ("status", "on", "off"):
        raise ValueError(
            _("Invalid value for {command} (choices: {choices}).").format(command="speakers", choices="status, on, off")
        )
    with ctx.session() as session:
        fw = _read_event(session, cmd_get_fw_version(), "fw_short_version")
        if not fw_supports_speakers(fw["version"] if fw else None):
            print(_("Built-in speaker control requires custom firmware 00.00.57 or newer."), file=sys.stderr)
            return EXIT_SPEAKERS_UNSUPPORTED
        frame = cmd_get_speakers_status() if action == "status" else cmd_set_speakers(action == "on")
        ev = _read_event(session, frame, "speakers_status")
    if ev is None:
        raise RuntimeError(_("The built-in speakers did not answer: no command was confirmed."))
    if ev["jack_inserted"]:
        print(_("Built-in speakers: off (headphones connected)"))
    elif action == "off":
        print(_("Built-in speakers: off"))
    elif action == "on":
        print(_("Built-in speakers: on"))
    else:  # status, aucun casque branché
        print(_("Built-in speakers: on (no headphones connected)"))
    return 0


class _Parser:
    """Analyseur dont les textes viennent de nos traductions ; « usage » et les erreurs restent ceux d'argparse."""

    def __init__(self, parser: argparse.ArgumentParser) -> None:
        self.parser = parser
        self._arguments = parser.add_argument_group(_("Arguments"))
        self._options = parser.add_argument_group(_("Options"))
        self.add("-h", "--help", action="help", help=_("Show this help and exit"))

    def add(self, *names: str, help: str = "", **kwargs: Any) -> None:
        group = self._options if names[0].startswith("-") else self._arguments
        # argparse interprète les « % » : une traduction ne doit pas pouvoir l'en empêcher.
        group.add_argument(*names, help=help.replace("%", "%%"), **kwargs)


def build_parser() -> argparse.ArgumentParser:
    """Commandes et options, identiques dans toutes les langues ; seule l'aide est traduite."""
    root = _Parser(
        argparse.ArgumentParser(
            prog="stevie-ctl",
            description=_("Command-line control of the Philips TAV3000 (The Stevie) turntable"),
            epilog=_("Unofficial app for the Philips TAV3000 “The Stevie” turntable"),
            add_help=False,
        )
    )
    root.add("--version", action="version", version=f"stevie-ctl {__version__}", help=_("Show the version and exit"))
    sub = root.parser.add_subparsers(dest="command", required=True, title=_("Commands"), metavar="COMMAND")

    def command(name: str, text: str) -> _Parser:
        return _Parser(sub.add_parser(name, help=text.replace("%", "%%"), description=text, add_help=False))

    p = command("status", _("Show the current state of the turntable"))
    p.add("--json", action="store_true", help=_("Output in JSON format"))

    p = command("vol", _("Set the volume (0..32, +N or -N)"))
    p.add("value", help=_("Absolute or relative level (e.g. 12, +2, -1)"))

    p = command("mute", _("Turn mute on or off, or toggle it"))
    p.add("state", nargs="?", default="toggle", help="on | off | toggle")

    p = command("source", _("Change the audio source"))
    p.add("name", help="phono | bt | audio_in | aura")

    p = command("eq", _("Choose a built-in sound style"))
    p.add("style", help=" | ".join(key for _bit, key, _label in EQ_SIMPLE_PRESETS))

    p = command("preset", _("List or apply an EQ preset saved on this computer"))
    p.add("action", choices=["list", "apply"])
    p.add("name", nargs="?", help=_("Name of the preset to apply"))

    p = command("sonic", _("Control the built-in Sonic mode"))
    p.add("mode", help="off | relax | focus | mask")
    p.add("--timer", type=int, default=None, help=_("Timer code (1/2/4 or 16/64/256)"))
    p.add("--vol", type=int, default=None, help=_("Sonic volume (0..100)"))

    p = command("key", _("Send a button of the virtual remote control"))
    p.add("key", help="power | mute | play | next | prev | vol_up | vol_down | eq | ...")

    p = command("speakers", _("Turn the built-in speakers on or off (custom firmware only)"))
    p.add("action", nargs="?", default="status", choices=["status", "on", "off"])

    if fota.FIRMWARE_UPDATE_ENABLED:
        p = command("fw-check", _("Check for updates on the official Philips server (read only)"))
        p.add("--mac", default=None, help=_("Bluetooth address (otherwise the connected or saved turntable)"))
        p.add("--version", default=None, help=_("Current version (e.g. 0.0.55)"))
        p.add("--model", default="TAV3000", help=_("Model name sent to the server (default: TAV3000)"))
    return root.parser


def run(argv: list[str] | None, open_session: Callable[[ConfigStore], BaseSession]) -> int:
    """Analyse la ligne de commande, exécute la commande et renvoie le code de retour."""
    setup(saved_language())  # avant l'aide, sans créer de configuration
    parser = build_parser()
    args = parser.parse_args(argv)
    ctx = Context(ConfigStore(), open_session)
    handlers = {
        "status": _cmd_status,
        "vol": _cmd_vol,
        "mute": _cmd_mute,
        "source": _cmd_source,
        "eq": _cmd_eq,
        "preset": _cmd_preset,
        "sonic": _cmd_sonic,
        "key": _cmd_key,
        "speakers": _cmd_speakers,
        "fw-check": _cmd_fw_check,
    }
    try:
        return handlers[args.command](args, ctx)
    except KeyboardInterrupt:
        print(_("Interrupted."), file=sys.stderr)
        return 130
    except Exception as exc:
        print(_("Error: {error}").format(error=exc), file=sys.stderr)
        return EXIT_ERROR
