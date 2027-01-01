"""Philips TAV3000 ("The Stevie") BLE GATT protocol framing, commands & decoders."""

from __future__ import annotations

from dataclasses import dataclass
import struct
import zlib

from .i18n import N_, _

SERVICE_UUID = "80727376-7380-8365-8665-658568737983"
CHAR_UUID = "80727376-7380-8365-8665-667669658073"
CCCD_UUID = "00002902-0000-1000-8000-00805f9b34fb"

DEVICE_NAME_PATTERNS = ("The Stevie", "TAV3000", "TAV5000")

# Capacités utiles à l'application : numéro de bit annoncé par la platine -> nom.
FEATURE_NAMES: dict[int, str] = {
    0: "volume",
    1: "equalizer",
    2: "bass_treble",
    13: "sources",
    17: "playback",
    28: "remote_keys",
    31: "sound_style",
    32: "auracast",
    34: "sleep_timer",
    38: "le_audio",
    60: "auracast_tx_public",
    61: "auracast_tx_private",
    70: "sonic",
    71: "bt_out",
    82: "eq_reset",
    83: "tone_lock",
}

# Identifiants de source, envoyés pour en changer et annoncés par la platine
SOURCE_IDS: dict[str, int] = {
    "NA": 1,
    "ARC": 2,
    "EARC": 4,
    "BLUETOOTH": 8,
    "OPTICAL": 16,
    "USB": 32,
    "AUDIO_IN": 64,
    "AUX": 128,
    "WIFI": 256,
    "ARC_EARC": 512,
    "LE_AUDIO": 1024,
    "TF": 2048,
    "FM": 4096,
    "DAB": 8192,
    "DISC": 16384,
    "AURA": 98304,          # 0x018000
    "USB_AUDIO": 163840,    # 0x028000
    "PHONO": 294912,        # 0x048000
    "BUZZER": 557056,
    "INTERNET_RADIO": 1081344,
    "PODCASTS": 2129920,
    "SPOTIFY_CONNECT": 4227072,
    "GOOGLE_CAST": 8421376,
    "AIRPLAY2": 16809984,
    "TIDAL_CONNECT": 33587200,
    "QOBUZ_CONNECT": 67141632,
    "CASSETTE": 134250496,
    "MICROPHONE": 268468224,
}
SOURCE_NAMES_BY_ID: dict[int, str] = {v: k for k, v in SOURCE_IDS.items()}

# Bits de la liste des sources disponibles, dans la trame d'état principale
SOURCE_LIST_BITS: list[tuple[int, str]] = [
    (2, "ARC"),
    (4, "EARC"),
    (8, "BLUETOOTH"),
    (16, "OPTICAL"),
    (32, "USB"),
    (64, "AUDIO_IN"),
    (128, "AUX"),
    (256, "WIFI"),
    (512, "ARC_EARC"),
    (1024, "LE_AUDIO"),
    (2048, "TF"),
    (4096, "FM"),
    (8192, "DAB"),
    (16384, "DISC"),
    (65536, "AURA"),
    (131072, "USB_AUDIO"),
    (262144, "PHONO"),
    (524288, "BUZZER"),
    (1048576, "INTERNET_RADIO"),
    (2097152, "PODCASTS"),
    (4194304, "SPOTIFY_CONNECT"),
    (8388608, "GOOGLE_CAST"),
    (16777216, "AIRPLAY2"),
    (33554432, "TIDAL_CONNECT"),
    (67108864, "QOBUZ_CONNECT"),
    (134217728, "CASSETTE"),
    (268435456, "MICROPHONE"),
]

# Textes en anglais : passer par `_()` au moment de l'affichage.
SOURCE_LABELS: dict[str, str] = {
    # TRANSLATORS: name of the turntable (record player) input
    "PHONO": N_("Phono (Vinyl)"),
    "BLUETOOTH": "Bluetooth",
    "AUDIO_IN": N_("Audio In (3.5 mm)"),
    "AUX": "AUX",
    "AURA": "Auracast™",
    "USB": "USB",
    "USB_AUDIO": N_("USB audio"),
    # TRANSLATORS: optical digital audio input
    "OPTICAL": N_("Optical"),
    "FM": "FM",
    "DAB": "DAB+",
    "DISC": "CD",
}

# Styles sonores intégrés du TAV3000 (égaliseur de type 1)
# (bit, clé de la ligne de commande, nom à traduire)
EQ_SIMPLE_PRESETS: list[tuple[int, str, str]] = [
    # TRANSLATORS: built-in sound style (tone of the music)
    (0x04, "balanced", N_("Balanced")),
    # TRANSLATORS: built-in sound style (tone of the music)
    (0x02, "warm", N_("Warm")),
    # TRANSLATORS: built-in sound style (tone of the music, more treble), not screen brightness
    (0x01, "bright", N_("Bright")),
    # TRANSLATORS: built-in sound style (tone of the music)
    (0x08, "powerful", N_("Powerful")),
    # TRANSLATORS: built-in sound style (clear, distinct sound), not the action of erasing
    (0x10, "clear", N_("Clear")),
    # TRANSLATORS: sound style set by the user
    (0x80, "custom", N_("Custom")),
]

EQ_7BAND_LABELS: tuple[str, ...] = (
    N_("150 Hz"),
    N_("300 Hz"),
    N_("600 Hz"),
    N_("1.2 kHz"),
    N_("2.5 kHz"),
    N_("5 kHz"),
    N_("10 kHz"),
)

SOUND_STYLES_NEW: dict[int, str] = {
    1: "BRIGHT",
    2: "WARM",
    4: "BALANCED",
    8: "POWERFUL",
    16: "CLEAR",
}

BASIC_EQ_NAMES: dict[int, str] = {
    1: "MUSIC",
    2: "VOICE",
    4: "MOVIE",
    8: "SPORT",
    16: "NEWS",
    32: "SMARTEQ",
    64: "STADIUM",
    128: "CUSTOM",
    256: "STANDARD",
    512: "ENTERTAINMENT",
    1024: "DIALOGUE",
    2048: "ORIGINAL",
}

SLEEP_TIMERS: dict[int, str] = {
    1: "OFF",
    2: "15_MIN",
    4: "30_MIN",
    8: "60_MIN",
    16: "90_MIN",
    32: "120_MIN",
}

REMOTE_KEYS: dict[str, int] = {
    "POWER": 10,
    "BT": 18,
    "AURACAST": 20,
    "AUDIO_IN": 22,
    "PHONO": 29,
    "BT_OUT": 37,
    "MUTE": 38,
    "VOL_UP": 39,
    "VOL_DOWN": 40,
    "PLAY_PAUSE": 87,
    "NEXT": 88,
    "PREV": 89,
    "EQ": 128,
}

# Playback control codes (main=1, sub=8, cmd=17)
PLAYBACK_PLAY_PAUSE = 16
PLAYBACK_PREV = 8
PLAYBACK_NEXT = 4

# Sonic soundscape constants (main=7, sub=4)
# (type, nom, sous-titre), à traduire
SONIC_TYPES: list[tuple[int, str, str]] = [
    (1, N_("Relaxation"), N_("Alpha waves")),
    # TRANSLATORS: soundscape that helps you concentrate
    (2, N_("Focus"), N_("Beta waves")),
    # TRANSLATORS: soundscape that covers surrounding noise
    (4, N_("Sound masking"), N_("Pink noise")),
]
SONIC_TIMERS_ALPHA_BETA: list[tuple[int, str]] = [
    (1, N_("5 min")),
    (2, N_("10 min")),
    (4, N_("15 min")),
]
SONIC_TIMERS_PINK: list[tuple[int, str]] = [
    (16, N_("30 min")),
    (64, N_("1 h")),
    (256, N_("1 h 30 min")),
]
SONIC_VOL_LEVELS: list[tuple[int, str]] = [
    # TRANSLATORS: sound level
    (1, N_("Low")),
    # TRANSLATORS: sound level
    (2, N_("Medium")),
    # TRANSLATORS: sound level
    (4, N_("High")),
]


def db_to_wire(db: int) -> int:
    """Convert -5..+5 dB to Philips wire value 1..11 (6 = 0 dB)."""
    return max(-5, min(5, int(db))) + 6


def wire_to_db(val: int) -> int:
    """Convert Philips wire value 1..11 (6 = 0 dB) to -5..+5 dB."""
    return max(-5, min(5, int(val) - 6))


def bsd_checksum(data: bytes) -> int:
    """Somme de contrôle BSD sur 8 bits (rotation à droite, puis addition)."""
    c = 0
    for b in data:
        c = (((c & 0xFF) >> 1) + ((c & 0x01) << 7) + b) & 0xFF
    return c


def outer_checksum(frame_without_csum: bytes) -> int:
    """Somme de contrôle de la trame extérieure."""
    return (256 - (sum(frame_without_csum[2:]) & 0xFF)) & 0xFF


def build_frame(
    main: int,
    sub: int,
    cmd: int,
    code_l: int = 0,
    code_h: int = 0,
    data_l: int = 0,
    data_h: int = 0,
    ext: bytes = b"",
) -> bytes:
    """Encode an inner command payload (plus optional ext bytes) into a BLE frame."""
    header = bytes(
        [
            main & 0xFF,
            sub & 0xFF,
            cmd & 0xFF,
            code_l & 0xFF,
            code_h & 0xFF,
            data_l & 0xFF,
            data_h & 0xFF,
        ]
    )
    payload = header + bytes([bsd_checksum(header)]) + ext
    body = b"\x55\xaa" + struct.pack("<H", len(payload)) + payload
    return body + bytes([outer_checksum(body)])


@dataclass(frozen=True)
class Packet:
    main: int
    sub: int
    cmd: int
    code_l: int
    code_h: int
    data_l: int
    data_h: int
    inner_csum: int
    ext: bytes
    raw: bytes
    outer_ok: bool
    inner_ok: bool

    @property
    def checksum_ok(self) -> bool:
        return self.outer_ok and self.inner_ok


@dataclass(frozen=True)
class BtOutDeviceEntry:
    mac: bytes
    mac_str: str
    name: str
    connected: bool


@dataclass(frozen=True)
class AuracastBroadcastEntry:
    index: int
    name: str
    encrypted: bool
    has_info: bool
    selected: bool


def parse_frame(raw: bytes) -> Packet:
    """Parse and validate a complete 0x55 0xAA BLE frame."""
    if len(raw) < 13 or raw[0] != 0x55 or raw[1] != 0xAA:
        raise ValueError(f"Invalid frame header or length ({len(raw)} bytes): {raw.hex(' ')}")
    payload_len = struct.unpack_from("<H", raw, 2)[0]
    expected_len = payload_len + 5
    if len(raw) != expected_len:
        raise ValueError(f"Frame length mismatch: got {len(raw)}, expected {expected_len}")
    expected_outer = outer_checksum(raw[:-1])
    outer_ok = raw[-1] == expected_outer
    expected_inner = bsd_checksum(raw[4:11])
    inner_ok = raw[11] == expected_inner
    return Packet(
        main=raw[4],
        sub=raw[5],
        cmd=raw[6],
        code_l=raw[7],
        code_h=raw[8],
        data_l=raw[9],
        data_h=raw[10],
        inner_csum=raw[11],
        ext=raw[12:-1],
        raw=bytes(raw),
        outer_ok=outer_ok,
        inner_ok=inner_ok,
    )


class FrameAccumulator:
    """Reassembles complete 0x55 0xAA frames from fragmented BLE notifications.

    Une trame n'est consommée que si ses deux sommes de contrôle sont justes : sur un faux
    « 55 AA », on avance d'un seul octet pour ne pas perdre une vraie trame qui le suit.
    """

    def __init__(self) -> None:
        self._buf = bytearray()

    def feed(self, chunk: bytes) -> list[bytes]:
        self._buf.extend(chunk)
        frames: list[bytes] = []
        while True:
            idx = self._buf.find(b"\x55\xaa")
            if idx < 0:
                if self._buf.endswith(b"\x55"):
                    self._buf = self._buf[-1:]
                else:
                    self._buf.clear()
                break
            if idx > 0:
                del self._buf[:idx]
            if len(self._buf) < 4:
                break
            payload_len = struct.unpack_from("<H", self._buf, 2)[0]
            if payload_len < 8 or payload_len > 2048:
                del self._buf[:1]
                continue
            if len(self._buf) < 12:
                break
            if bsd_checksum(self._buf[4:11]) != self._buf[11]:
                del self._buf[:1]
                continue
            total_len = payload_len + 5
            if len(self._buf) < total_len:
                break
            frame = bytes(self._buf[:total_len])
            if outer_checksum(frame[:-1]) != frame[-1]:
                del self._buf[:1]
                continue
            del self._buf[:total_len]
            frames.append(frame)
        return frames

    def clear(self) -> None:
        self._buf.clear()


# --- Connection & System Query Commands ---

def cmd_connect_access(device_id: str) -> bytes:
    crc = zlib.crc32(device_id.encode("utf-8")) & 0xFFFFFFFF
    return build_frame(3, 3, 8, *struct.pack("<I", crc))


def cmd_connect_permit() -> bytes:
    return build_frame(3, 3, 5)


def cmd_connect_cancel() -> bytes:
    return build_frame(3, 3, 21, 4)


def cmd_get_system_value2() -> bytes:
    return build_frame(16, 3, 2, 0, 0, 4, 0, b"\x00\x00\xff\xff\xff\xff")


def cmd_get_system_value3() -> bytes:
    return build_frame(16, 3, 3, 0, 0, 4, 0, b"\x00\x00\xff\xff\xff\xff")


def cmd_get_system_value4() -> bytes:
    return build_frame(16, 3, 4, 0, 0, 4, 0, b"\x00\x00\xff\xff\xff\xff")


def cmd_get_all_fw_version() -> bytes:
    return build_frame(16, 1, 1, 16, 0, 6, 0, b"\x00" * 8)


def cmd_get_fw_version() -> bytes:
    """Read short firmware version (XX.YY.ZZ) from (16, 1, 81) with code_l=1."""
    return build_frame(16, 1, 1, 1, 0, 6, 0, b"\x00" * 8)


def cmd_get_fw_update_size() -> bytes:
    return build_frame(16, 1, 4, 0, 1, 0, 0, b"\x00\x00")


def cmd_get_fw_rbv() -> bytes:
    return build_frame(16, 1, 6, 0, 0, 0, 0, b"\x00\x00")


def cmd_set_fw_rbv(offset: int) -> bytes:
    """Set firmware resume offset (V55 ignores offset bytes and resets resume position to 0)."""
    return build_frame(16, 1, 22, 1, 0, 0, 0, b"\x00\x00\x00\x00" + struct.pack(">I", offset & 0xFFFFFFFF))


def cmd_get_fw_cur_ver() -> bytes:
    return build_frame(16, 1, 9, 0, 0, 0, 0, b"\x00\x00")


def cmd_set_fw_cur_ver(version: str) -> bytes:
    """Set target firmware version as 6 ASCII digits (e.g. '00.00.55' -> b'000055')."""
    parts = [p for p in version.strip().split(".") if p.isdigit()]
    if len(parts) == 3:
        digits = f"{int(parts[0]) % 100:02d}{int(parts[1]) % 100:02d}{int(parts[2]) % 100:02d}"
    else:
        raw_digits = "".join(ch for ch in version if ch.isdigit())
        digits = raw_digits[-6:].rjust(6, "0")
    return build_frame(16, 1, 25, 0, 0, 6, 0, b"\x00\x00" + digits.encode("ascii"))


def cmd_fw_update_start() -> bytes:
    return build_frame(16, 2, 17, 0, 0, 0, 0, b"\x00\x00")


def cmd_fw_update_packet(chunk: bytes, sub_index: int) -> bytes:
    crc = zlib.crc32(chunk) & 0xFFFFFFFF
    plen = len(chunk) + 5
    ext = bytes([0, 0, sub_index & 0xFF]) + struct.pack("<I", crc) + chunk
    return build_frame(16, 2, 18, 0, 0, plen & 0xFF, (plen >> 8) & 0xFF, ext)


# --- Control & Query Commands ---

def cmd_set_volume(level: int) -> bytes:
    return build_frame(1, 2, 18, 0, 0, level & 0xFF, 0)


def cmd_volume_step(up: bool) -> bytes:
    return build_frame(1, 2, 19, 1 if up else 2)


def cmd_set_mute(muted: bool) -> bytes:
    return build_frame(1, 2, 20, 1 if muted else 2)


def cmd_set_sound_style_new(style_id: int) -> bytes:
    return build_frame(1, 10, 17, style_id & 0xFF)


def cmd_set_eq_basic(eq_id: int) -> bytes:
    return build_frame(1, 1, 19, eq_id & 0xFF, (eq_id >> 8) & 0xFF)


def cmd_set_eq_simple(preset_bit: int, eq_type: int = 1) -> bytes:
    """Set EQ preset with optional EQ type in upper nibble of code_H (TAV3000 uses eq_type=1)."""
    code_h = ((eq_type & 0x0F) << 4) | ((preset_bit >> 8) & 0x0F)
    return build_frame(1, 1, 19, preset_bit & 0xFF, code_h)


def cmd_get_eq_7band_low() -> bytes:
    return build_frame(1, 1, 2, 1)


def cmd_get_eq_7band_high() -> bytes:
    return build_frame(1, 1, 2, 2)


def cmd_set_eq_7band(bands: list[int]) -> list[bytes]:
    if len(bands) != 7:
        raise ValueError("7-band EQ requires exactly 7 values")
    low_d_l = ((bands[1] & 0x0F) << 4) | (bands[0] & 0x0F)
    low_d_h = ((bands[3] & 0x0F) << 4) | (bands[2] & 0x0F)
    high_d_l = ((bands[5] & 0x0F) << 4) | (bands[4] & 0x0F)
    high_d_h = bands[6] & 0x0F
    return [
        build_frame(1, 1, 18, 1, 0, low_d_l, low_d_h),
        build_frame(1, 1, 18, 2, 0, high_d_l, high_d_h),
    ]


def cmd_reset_eq() -> bytes:
    return build_frame(1, 1, 20, 0x80)


def cmd_get_grey_eq_bass() -> bytes:
    return build_frame(2, 1, 4)


def cmd_get_grey_eq_treble() -> bytes:
    return build_frame(2, 1, 5)


def cmd_set_bass(value: int) -> bytes:
    return build_frame(2, 1, 17, 0, 0, value & 0xFF, 0)


def cmd_set_treble(value: int) -> bytes:
    return build_frame(2, 1, 18, 0, 0, value & 0xFF, 0)


def cmd_reset_bass() -> bytes:
    return build_frame(2, 1, 19, 1)


def cmd_reset_treble() -> bytes:
    return build_frame(2, 1, 19, 2)


def cmd_reset_bass_treble() -> list[bytes]:
    return [cmd_reset_bass(), cmd_reset_treble()]


def cmd_set_source(source_id: int) -> bytes:
    return build_frame(7, 1, 18, *struct.pack("<I", source_id & 0xFFFFFFFF))


def cmd_get_le_audio() -> bytes:
    return build_frame(7, 3, 1)


def cmd_set_le_audio(enabled: bool) -> bytes:
    return build_frame(7, 3, 17, 2 if enabled else 1)


def cmd_set_sleep_timer(timer_id: int) -> bytes:
    return build_frame(6, 2, 17, timer_id & 0xFF)


def cmd_get_playback_ctrl() -> bytes:
    return build_frame(1, 8, 1)


def cmd_playback_ctrl(code: int, long_press: bool = False) -> bytes:
    press = 2 if long_press else 1
    press_time = 2 if long_press else 0
    return build_frame(1, 8, 17, code & 0xFF, 0, press, press_time)


# --- Built-in speakers (custom firmware >= 00.00.57, handler (5, 1, 2)) ---

SPEAKERS_STATUS = 0
SPEAKERS_ON = 1
SPEAKERS_OFF = 2


def cmd_get_speakers_status() -> bytes:
    """Query the built-in-speaker state (and 3.5 mm jack) without changing anything."""
    return build_frame(5, 1, 2, code_l=SPEAKERS_STATUS)


def cmd_set_speakers(enabled: bool) -> bytes:
    """Turn the turntable's built-in speakers on (unmute) or off (mute)."""
    return build_frame(5, 1, 2, code_l=SPEAKERS_ON if enabled else SPEAKERS_OFF)


def fw_supports_speakers(version: str | None) -> bool:
    """True if the firmware version is >= 00.00.57 (custom build).

    Accepts "00.00.57", "000057" and similar; False for None/empty/invalid/older.
    """
    if not version:
        return False
    text = version.strip()
    parts: list[int]
    if "." in text:
        try:
            parts = [int(p) for p in text.split(".")]
        except ValueError:
            return False
    else:
        digits = "".join(ch for ch in text if ch.isdigit())
        if len(digits) < 6:
            return False
        try:
            parts = [int(digits[0:2]), int(digits[2:4]), int(digits[4:6])]
        except ValueError:
            return False
    if len(parts) < 3:
        return False
    return tuple(parts[:3]) >= (0, 0, 57)


# --- Sonic Soundscape Commands (main=7, sub=4) ---

def cmd_get_sonic_play(sonic_type: int) -> bytes:
    return build_frame(7, 4, 5, 0, 0, sonic_type & 0xFF, 0)


def cmd_get_sonic_timer(sonic_type: int) -> bytes:
    return build_frame(7, 4, 3, 0, 0, sonic_type & 0xFF, 0)


def cmd_get_sonic_volume(sonic_type: int) -> bytes:
    return build_frame(7, 4, 4, sonic_type & 0xFF, 0, 0, 0)


def cmd_set_sonic_play(sonic_type: int, play: bool) -> bytes:
    return build_frame(7, 4, 21, 2 if play else 1, 0, sonic_type & 0xFF, 0)


def cmd_set_sonic_timer(sonic_type: int, timer_val: int) -> bytes:
    return build_frame(7, 4, 19, timer_val & 0xFF, (timer_val >> 8) & 0xFF, sonic_type & 0xFF, 0)


def cmd_set_sonic_volume(sonic_type: int, vol: int) -> bytes:
    return build_frame(7, 4, 20, sonic_type & 0xFF, 0, vol & 0xFF, 0)


def cmd_get_bt_out_ctrl() -> bytes:
    return build_frame(1, 12, 1)


def cmd_get_bt_out_paired() -> bytes:
    return build_frame(1, 12, 2, 0, 0, 6, 0)


def cmd_get_bt_out_discover() -> bytes:
    return build_frame(1, 12, 3, 0, 0, 6, 0)


def cmd_set_bt_out_ctrl(enabled: bool) -> bytes:
    return build_frame(1, 12, 17, 2 if enabled else 1)


def cmd_bt_out_connect(mac: bytes) -> bytes:
    if len(mac) != 6:
        raise ValueError("MAC must be 6 bytes")
    return build_frame(1, 12, 20, 0, 0, 6, 0, b"\x00\x00" + mac)


def cmd_bt_out_disconnect(mac: bytes) -> bytes:
    if len(mac) != 6:
        raise ValueError("MAC must be 6 bytes")
    return build_frame(1, 12, 21, 0, 0, 6, 0, b"\x00\x00" + mac)


def cmd_bt_out_unpair(mac: bytes) -> bytes:
    if len(mac) != 6:
        raise ValueError("MAC must be 6 bytes")
    return build_frame(1, 12, 22, 0, 0, 6, 0, b"\x00\x00" + mac)


def cmd_get_auracast_tx_list() -> bytes:
    return build_frame(17, 3, 6)


def cmd_get_auracast_tx_mode() -> bytes:
    return build_frame(17, 3, 7)


def cmd_get_auracast_tx_passwd() -> bytes:
    return build_frame(17, 3, 11)


def cmd_set_auracast_tx_mode(private: bool) -> bytes:
    return build_frame(17, 3, 23, 2 if private else 1)


# La platine met plus de 3 s à démarrer la diffusion et perd un arrêt reçu entre-temps : si elle
# redevient active dans ce délai après un arrêt, il faut renvoyer l'arrêt.
AURACAST_TX_STOP_GUARD_S = 12.0


def cmd_set_auracast_tx_start_stop(start: bool) -> bytes:
    """Start/stop Auracast TX (17, 3, 24): code_h=1 START, code_h=2 STOP."""
    return build_frame(17, 3, 24, 0, 1 if start else 2)


def cmd_set_auracast_tx_passwd(password: str) -> bytes:
    pw_bytes = password.encode("utf-8")
    if not (4 <= len(pw_bytes) <= 16):
        raise ValueError("Auracast password must be 4..16 UTF-8 bytes")
    ext = bytes([0, 0, len(pw_bytes)]) + pw_bytes
    return build_frame(17, 3, 27, 2, 0, len(pw_bytes) + 1, 0, ext)


def cmd_auracast_rx_cur_name() -> bytes:
    return build_frame(17, 3, 1)


def cmd_auracast_rx_program_info() -> bytes:
    return build_frame(17, 3, 5)


def cmd_auracast_rx_scan() -> bytes:
    return build_frame(17, 3, 20)


def cmd_auracast_rx_list() -> bytes:
    return build_frame(17, 3, 2)


def cmd_auracast_rx_select(index: int, name: str, password: str | None = None) -> bytes:
    name_b = name.encode("utf-8")
    if len(name_b) > 255:
        raise ValueError("Auracast broadcast name must be at most 255 UTF-8 bytes")
    if password:
        pw_b = password.encode("utf-8")
        if len(pw_b) > 255:
            raise ValueError("Auracast password must be at most 255 UTF-8 bytes")
        ext = bytes([0, 0, index & 0xFF, len(name_b)]) + name_b + bytes([len(pw_b)]) + pw_b
        dlen = len(name_b) + 3 + len(pw_b)
    else:
        ext = bytes([0, 0, index & 0xFF, len(name_b)]) + name_b
        dlen = len(name_b) + 2
    return build_frame(17, 3, 19, 0, 0, dlen & 0xFF, (dlen >> 8) & 0xFF, ext)


REMOTE_KEY_TABLE_ID = 1  # jeu de touches de la télécommande fournie


def cmd_remote_key(key_code: int, long_press: bool = False) -> bytes:
    """Touche de télécommande (9, 2, 17), en appui court ou long."""
    press = 2 if long_press else 1
    press_time = 2 if long_press else 0
    return build_frame(9, 2, 17, REMOTE_KEY_TABLE_ID, key_code & 0xFF, press, press_time)


# --- Decoders ---
# `raw` est la trame entière : les données commencent à raw[14] et raw[-1] est la somme de contrôle
# extérieure. Un champ qui finit à l'octet n demande donc len(raw) > n + 1.

def decode_feature_bits(sys2: bytes, sys4: bytes | None = None) -> list[str]:
    """Capacités annoncées, sous la forme « numéro:nom »."""
    raw = bytearray()
    if len(sys2) > 98:
        raw.extend(sys2[94:98])
    if len(sys2) > 114:
        raw.extend(sys2[104:114])
        ext3_enabled = (raw[-1] & 0x80) == 0x80
        if ext3_enabled and sys4 is not None and len(sys4) > 164:
            raw.extend(sys4[144:164])
    enabled: list[str] = []
    for byte_idx, val in enumerate(raw):
        for bit in range(8):
            if (val >> bit) & 1:
                idx = byte_idx * 8 + bit
                name = FEATURE_NAMES.get(idx, f"bit_{idx}")
                enabled.append(f"{idx}:{name}")
    return enabled


def decode_source_mask(mask: int) -> list[str]:
    """Décode le masque des sources disponibles."""
    return [name for bit, name in SOURCE_LIST_BITS if (mask & bit) == bit]


def decode_fw_version(raw: bytes) -> str:
    """Decode ASCII firmware version string from (16, 1, 81) response."""
    if len(raw) <= 15:
        return ""
    body = raw[14:-1]
    return body.rstrip(b"\x00").decode("utf-8", errors="replace").strip()


def decode_short_fw_version(raw: bytes) -> str:
    """Decode 6-byte ASCII firmware version as XX.YY.ZZ from (16, 1, 81/89)."""
    if len(raw) < 21:
        return ""
    return (
        f"{raw[14:16].decode('ascii', errors='replace')}."
        f"{raw[16:18].decode('ascii', errors='replace')}."
        f"{raw[18:20].decode('ascii', errors='replace')}"
    )


def parse_auracast_rx_list(raw: bytes) -> dict:
    """Parse Auracast RX broadcast list from (17, 3, 82/34)."""
    status = raw[7] if len(raw) > 7 else 0
    if status not in (2, 4) or len(raw) < 20:
        return {
            "status": status,
            "cur_page": 0,
            "is_last": True,
            "cur_index": 0,
            "broadcasts": [],
        }
    cur_page = raw[15] & 0x07
    is_last = bool((raw[15] >> 3) & 1)
    cur_idx = raw[16] & 0x1F
    broadcasts: list[AuracastBroadcastEntry] = []
    limit = len(raw) - 1
    i = 17
    seq = 1
    while i < limit:
        nlen = raw[i]
        if nlen == 0 or i + 3 + nlen > limit:
            break
        sta = raw[i + 1]
        nidx = raw[i + 2]
        name = raw[i + 3 : i + 3 + nlen].rstrip(b"\x00").decode("utf-8", errors="replace").strip()
        broadcasts.append(
            AuracastBroadcastEntry(
                index=nidx or seq,
                # TRANSLATORS: default name of a nearby Auracast broadcast
                name=name or _("Broadcast {number}").format(number=seq),
                encrypted=bool(sta & 1),
                has_info=bool(sta & 2),
                selected=(cur_idx > 0 and seq == cur_idx),
            )
        )
        seq += 1
        i += 3 + nlen
    return {
        "status": status,
        "cur_page": cur_page,
        "is_last": is_last,
        "cur_index": cur_idx,
        "broadcasts": broadcasts,
    }


def parse_auracast_rx_current(raw: bytes) -> dict:
    """Parse current Auracast RX broadcast name from (17, 3, 81/33)."""
    status = raw[7] if len(raw) > 7 else 0
    dlen = (raw[9] | (raw[10] << 8)) if len(raw) > 10 else 0
    name_len = max(0, dlen - 2)
    index = raw[14] if len(raw) > 15 else -1
    name = ""
    if status == 4 and name_len > 0 and len(raw) > 16:
        end = min(len(raw) - 1, 16 + name_len)
        name = raw[16:end].rstrip(b"\x00").decode("utf-8", errors="replace").strip()
    return {
        "status": status,
        "index": index if status == 4 else -1,
        "name": name,
    }


def format_mac(mac: bytes) -> str:
    return ":".join(f"{b:02X}" for b in mac)


def parse_bt_out_list(raw: bytes) -> dict:
    """Décode une page de la liste BT Out (appareils associés ou détectés)."""
    status = raw[7] if len(raw) > 7 else 1
    if status == 1 or len(raw) < 20:
        return {
            "status": status,
            "cur_page": 0,
            "total_pages": 0,
            "cur_bt_no": 0,
            "devices": [],
        }
    page_byte = raw[14]
    cur_page = page_byte & 0x0F
    total_pages = (page_byte >> 4) & 0x0F
    cur_bt_no = (raw[15] >> 4) & 0x0F
    devices: list[BtOutDeviceEntry] = []
    # Strip trailing outer checksum byte so name bytes never bleed into checksum.
    limit = len(raw) - 1
    i = 16
    idx_1based = 1
    while i < limit:
        entry_len = raw[i]
        if entry_len < 6 or i + 1 + entry_len > limit:
            break
        mac = bytes(raw[i + 1 : i + 7])
        name_bytes = bytes(raw[i + 7 : i + 1 + entry_len])
        name = name_bytes.rstrip(b"\x00").decode("utf-8", errors="replace").strip()
        devices.append(
            BtOutDeviceEntry(
                mac=mac,
                mac_str=format_mac(mac),
                name=name or format_mac(mac),
                connected=(cur_bt_no > 0 and idx_1based == cur_bt_no),
            )
        )
        idx_1based += 1
        i += 1 + entry_len
    return {
        "status": status,
        "cur_page": cur_page,
        "total_pages": total_pages,
        "cur_bt_no": cur_bt_no,
        "devices": devices,
    }


def parse_auracast_tx_passwd(raw: bytes) -> str:
    """Parse AURACAST_TX_PASSWD response/notify (17, 3, 11/39/91)."""
    if len(raw) <= 15 or raw[7] != 2:
        return ""
    pw_len = raw[14]
    if not (4 <= pw_len <= 16) or len(raw) <= 15 + pw_len:
        return ""
    return raw[15 : 15 + pw_len].rstrip(b"\x00").decode("utf-8", errors="replace")


def parse_auracast_tx_status(raw: bytes) -> dict:
    """Parse AURACAST_TX_MODE_CTRL response/notify (17, 3, 7/39/87)."""
    mode_type = raw[7] if len(raw) > 7 else 0
    status = raw[14] if len(raw) > 15 else 0
    return {
        "mode_type": mode_type,  # 1=public, 2=private
        "private": (mode_type & 2) == 2,
        "status": status,        # 1=stopped, 2=started
        "active": (status & 2) == 2,
        "raw": raw.hex(" "),
    }


def _slice(buf: bytes | None, start: int, length: int) -> bytes | None:
    """Champ d'une trame, ou None s'il manque ou déborde sur la somme de contrôle finale."""
    if buf is None or len(buf) <= start + length:
        return None
    return buf[start : start + length]


def decode_system_state(
    sys2: bytes | None,
    sys3: bytes | None = None,
    sys4: bytes | None = None,
) -> dict:
    """Extract human-readable device capabilities and state from the three system state frames."""
    state: dict = {}
    if sys2 is None:
        return state

    state["sys2_len"] = len(sys2)
    state["sys3_len"] = len(sys3) if sys3 else 0
    state["sys4_len"] = len(sys4) if sys4 else 0
    state["features"] = decode_feature_bits(sys2, sys4)

    def u16(b: bytes | None) -> int | None:
        return None if b is None else int.from_bytes(b, "little")

    if (b := _slice(sys2, 18, 2)) is not None:
        eq_type = (b[1] >> 4) & 0x0F
        mask = b[0] | ((b[1] & 0x0F) << 8)
        state["eq_basic_list_raw"] = b.hex(" ")
        state["eq_type"] = eq_type
        state["eq_list_mask"] = mask
        state["eq_basic_list"] = [name for bit, name in BASIC_EQ_NAMES.items() if mask & bit]
    if (b := _slice(sys2, 20, 4)) is not None:
        state["eq_7band_raw"] = b.hex(" ")
        state["eq_7band_nibbles"] = [
            b[0] & 0x0F,
            (b[0] >> 4) & 0x0F,
            b[1] & 0x0F,
            (b[1] >> 4) & 0x0F,
            b[2] & 0x0F,
            (b[2] >> 4) & 0x0F,
            b[3] & 0x0F,
        ]
    if (b := _slice(sys2, 24, 2)) is not None:
        val = b[0] | ((b[1] & 0x0F) << 8)
        state["eq_target_raw"] = b.hex(" ")
        state["eq_target_type"] = (b[1] >> 4) & 0x0F
        state["eq_target_bit"] = val
        state["eq_target"] = BASIC_EQ_NAMES.get(val, f"UNKNOWN({val})")
    if (b := _slice(sys2, 26, 2)) is not None:
        state["volume_max"] = b[0]
        state["volume_max_raw"] = b.hex(" ")
    if (b := _slice(sys2, 28, 2)) is not None:
        state["volume"] = b[0]
        state["volume_raw"] = b.hex(" ")
    if (b := _slice(sys2, 30, 2)) is not None:
        state["mute"] = {1: True, 2: False}.get(b[0])  # None : état non annoncé
        state["mute_raw"] = b.hex(" ")
    if (b := _slice(sys2, 40, 2)) is not None:
        state["bass_raw"] = b.hex(" ")
        state["bass_wire"] = b[0]
        state["bass_db"] = wire_to_db(b[0])
    if (b := _slice(sys2, 42, 2)) is not None:
        state["treble_raw"] = b.hex(" ")
        state["treble_wire"] = b[0]
        state["treble_db"] = wire_to_db(b[0])
    if (b := _slice(sys2, 90, 2)) is not None:
        state["device_status_raw"] = b.hex(" ")
    if (b := _slice(sys2, 92, 2)) is not None:
        state["device_err_raw"] = b.hex(" ")
    if (b := _slice(sys2, 94, 4)) is not None:
        state["feature_mask_0_raw"] = b.hex(" ")
    if (b := _slice(sys2, 100, 2)) is not None:
        state["src_list_16_raw"] = b.hex(" ")
    if (b := _slice(sys2, 102, 2)) is not None:
        state["src_ctrl_16_raw"] = b.hex(" ")
    if (b := _slice(sys2, 104, 10)) is not None:
        state["feature_mask_ext_raw"] = b.hex(" ")
    if (b := _slice(sys2, 114, 6)) is not None:
        state["src_ext_list_ctrl_raw"] = b.hex(" ")
        list_low = _slice(sys2, 100, 2) or b"\x00\x00"
        ctrl_low = _slice(sys2, 102, 2) or b"\x00\x00"
        list_32 = int.from_bytes(list_low + b[0:2], "little")
        ctrl_32 = int.from_bytes(ctrl_low + b[2:4], "little")
        state["src_list_32"] = hex(list_32)
        state["src_list_names"] = decode_source_mask(list_32)
        state["src_ctrl_32"] = hex(ctrl_32)
        # ctrl_32 == 0 : la platine est en veille (FUNC_IDLE). On le détecte passivement
        # sans la réveiller. On n'expose alors PAS src_current : tous les consommateurs
        # testent `"src_current" in st` avant de l'utiliser, donc la dernière source connue
        # reste affichée, aucun faux bouton ne s'active et SourceSwitch n'est pas pollué.
        state["standby"] = ctrl_32 == 0
        if ctrl_32 != 0:
            state["src_current"] = SOURCE_NAMES_BY_ID.get(ctrl_32, f"0x{ctrl_32:08x}")
    if (b := _slice(sys2, 120, 4)) is not None:
        state["sound_style_ext_raw"] = b.hex(" ")
        list_mask = u16(b[:2]) or 0
        cur_style = b[2]
        state["sound_style_list"] = [name for bit, name in SOUND_STYLES_NEW.items() if list_mask & bit]
        state["sound_style_current"] = SOUND_STYLES_NEW.get(cur_style, f"UNKNOWN({cur_style})")
    if (b := _slice(sys2, 134, 2)) is not None:
        state["sleep_timer_raw"] = b.hex(" ")
        state["sleep_timer"] = SLEEP_TIMERS.get(b[0], f"UNKNOWN({b[0]})")
    if (b := _slice(sys2, 250, 6)) is not None:
        state["auracast_tx_raw"] = b.hex(" ")
        state["auracast_tx_list_mask"] = b[0] | (b[1] << 8)
        state["auracast_tx_mode_type"] = b[2]
        state["auracast_tx_private"] = (b[2] & 2) == 2
        state["auracast_tx_status"] = b[4]
        state["auracast_tx_active"] = (b[4] & 2) == 2

    if sys3 is not None:
        if (b := _slice(sys3, 84, 4)) is not None:
            state["sys3_vir_keys_raw"] = b.hex(" ")
        if (b := _slice(sys3, 122, 2)) is not None:
            state["bt_out_ctrl_raw"] = b.hex(" ")
            state["bt_out_enabled"] = (b[0] & 2) == 2
        if (b := _slice(sys3, 124, 4)) is not None:
            state["bass_l2_ctrl_raw"] = b.hex(" ")
        if (b := _slice(sys3, 128, 4)) is not None:
            state["treble_l2_ctrl_raw"] = b.hex(" ")
        if (b := _slice(sys3, 102, 2)) is not None:
            state["le_audio_compat_raw"] = b.hex(" ")
            state["le_audio_enabled"] = b[0] == 2

    if sys4 is not None:
        if (b := _slice(sys4, 38, 2)) is not None:
            state["dim_ctrl_raw"] = b.hex(" ")
        if (b := _slice(sys4, 144, 20)) is not None:
            state["feature_mask_ext3_raw"] = b.hex(" ")

    return state


def parse_event(pkt: Packet) -> dict | None:
    """Decode any incoming BLE Packet into a normalized event dict."""
    key = (pkt.main, pkt.sub, pkt.cmd)
    raw = pkt.raw

    # Connection access / permit
    if key == (3, 3, 88):
        return {"type": "connect_access", "code": pkt.code_l}
    if key in ((3, 3, 37), (3, 3, 85)):
        return {"type": "connect_permit", "code": pkt.code_l}

    # Built-in speakers handler reply (custom firmware, (5, 1, 0x52))
    if key == (5, 1, 0x52):
        return {
            "type": "speakers_status",
            "action": pkt.code_l,
            "flags": pkt.data_l,
            "jack_inserted": bool(pkt.data_l & 0x01),
            "on_applied": bool(pkt.data_l & 0x02),
            "off_applied": bool(pkt.data_l & 0x04),
        }

    # System values & firmware version
    if key == (16, 3, 82):
        return {"type": "sys2", "raw": raw}
    if key == (16, 3, 83):
        return {"type": "sys3", "raw": raw}
    if key == (16, 3, 84):
        return {"type": "sys4", "raw": raw}
    if key == (16, 1, 81):
        if pkt.code_l == 1:
            return {"type": "fw_short_version", "version": decode_short_fw_version(raw)}
        return {"type": "fw_version", "version": decode_fw_version(raw)}
    # Réponse OTA trop courte : ignorée plutôt que complétée par une valeur supposée.
    if key == (16, 1, 84) and len(raw) >= 17:
        return {"type": "fw_update_size", "packet_size": struct.unpack_from("<H", raw, 14)[0]}
    if key == (16, 1, 86) and len(raw) >= 19:
        return {"type": "fw_rbv", "rbv": struct.unpack_from("<I", raw, 14)[0]}
    if key == (16, 1, 102):
        return {"type": "fw_rbv_ack"}
    if key == (16, 1, 89):
        return {"type": "fw_cur_ver", "version": decode_short_fw_version(raw)}
    if key == (16, 1, 105):
        return {"type": "fw_cur_ver_ack"}
    if key == (16, 2, 97) and len(raw) >= 21:
        return {
            "type": "fw_ota_start_resp",
            "packet_size": struct.unpack_from("<H", raw, 14)[0],
            "offset": struct.unpack_from("<I", raw, 16)[0],
        }
    if key == (16, 2, 98) and len(raw) >= 21:
        return {
            "type": "fw_ota_packet_resp",
            "packet_size": struct.unpack_from("<H", raw, 14)[0],
            "offset": struct.unpack_from("<I", raw, 16)[0],
        }
    if key == (16, 2, 99):
        return {"type": "fw_ota_complete_ack"}
    if key == (16, 2, 35):
        return {"type": "fw_ota_complete_notify", "success": pkt.code_l == 1, "code": pkt.code_l}

    # Volume & mute
    if key in ((1, 2, 50), (1, 2, 34), (1, 2, 98)):
        return {"type": "volume", "volume": pkt.data_l}
    if key == (1, 2, 99):
        return {"type": "volume_step_ack", "code": pkt.code_l}
    if key in ((1, 2, 84), (1, 2, 36)):
        return {"type": "mute", "muted": pkt.code_l == 1}
    if key == (1, 2, 100):
        return {"type": "mute_ack", "code": pkt.code_l}

    # EQ target & 7-band EQ
    if key in ((1, 1, 83), (1, 1, 35), (1, 1, 51)):
        eq_bit = pkt.code_l | ((pkt.code_h & 0x0F) << 8)
        eq_type = (pkt.code_h >> 4) & 0x0F
        return {"type": "eq_target", "eq_bit": eq_bit, "eq_type": eq_type}
    if key == (1, 1, 99):
        return {"type": "eq_target_ack", "code": pkt.code_l}
    if key in ((1, 1, 100), (1, 1, 52)):
        return {"type": "eq_reset_ack", "code": pkt.code_l}
    if key in ((1, 1, 82), (1, 1, 34)):
        if pkt.code_l == 1:
            return {
                "type": "eq_7band_low",
                "values": [
                    pkt.data_l & 0x0F,
                    (pkt.data_l >> 4) & 0x0F,
                    pkt.data_h & 0x0F,
                    (pkt.data_h >> 4) & 0x0F,
                ],
            }
        if pkt.code_l == 2:
            return {
                "type": "eq_7band_high",
                "values": [
                    pkt.data_l & 0x0F,
                    (pkt.data_l >> 4) & 0x0F,
                    pkt.data_h & 0x0F,
                ],
            }

    if key == (1, 1, 98):
        if pkt.code_l == 1:
            return {
                "type": "eq_7band_ack",
                "part": 1,
                "values": [
                    pkt.data_l & 0x0F,
                    (pkt.data_l >> 4) & 0x0F,
                    pkt.data_h & 0x0F,
                    (pkt.data_h >> 4) & 0x0F,
                ],
            }
        if pkt.code_l == 2:
            return {
                "type": "eq_7band_ack",
                "part": 2,
                "values": [
                    pkt.data_l & 0x0F,
                    (pkt.data_l >> 4) & 0x0F,
                    pkt.data_h & 0x0F,
                ],
            }

    # Bass, Treble & Grey EQ masks (real TAV3000 responds with 97/98 to SET 17/18)
    if key in ((2, 1, 81), (2, 1, 33), (2, 1, 97)):
        return {"type": "bass", "wire": pkt.data_l, "db": wire_to_db(pkt.data_l)}
    if key in ((2, 1, 82), (2, 1, 34), (2, 1, 98)):
        return {"type": "treble", "wire": pkt.data_l, "db": wire_to_db(pkt.data_l)}
    if key in ((2, 1, 99), (2, 1, 51)):
        return {"type": "tone_reset_ack", "code": pkt.code_l}
    if key == (2, 1, 84):
        return {"type": "grey_bass", "mask": pkt.code_l | (pkt.code_h << 8)}
    if key == (2, 1, 85):
        return {"type": "grey_treble", "mask": pkt.code_l | (pkt.code_h << 8)}

    # Source
    if key in ((7, 1, 82), (7, 1, 34)):
        src_id = pkt.code_l | (pkt.code_h << 8) | (pkt.data_l << 16) | (pkt.data_h << 24)
        return {
            "type": "source",
            "source_id": src_id,
            "name": SOURCE_NAMES_BY_ID.get(src_id, f"0x{src_id:08x}"),
        }
    if key == (7, 1, 98):
        src_id = pkt.code_l | (pkt.code_h << 8) | (pkt.data_l << 16) | (pkt.data_h << 24)
        return {
            "type": "source_ack",
            "source_id": src_id,
            "name": SOURCE_NAMES_BY_ID.get(src_id, f"0x{src_id:08x}"),
        }
    if key == (7, 1, 66):
        return {"type": "source_error", "code": pkt.code_l}

    # LE Audio switch
    if key in ((7, 3, 33), (7, 3, 81)):
        return {"type": "le_audio", "enabled": pkt.code_l == 2}
    if key == (7, 3, 97):
        return {"type": "le_audio_ack", "enabled": pkt.code_l == 2}

    # BT Out
    if key in ((1, 12, 81), (1, 12, 33), (1, 12, 97)):
        return {"type": "bt_out_ctrl", "enabled": (pkt.code_l & 2) == 2, "code": pkt.code_l}
    if key in ((1, 12, 82), (1, 12, 34)):
        return {"type": "bt_out_paired", **parse_bt_out_list(raw)}
    if key in ((1, 12, 83), (1, 12, 35)):
        return {"type": "bt_out_discovered", **parse_bt_out_list(raw)}
    if key in ((1, 12, 84), (1, 12, 36)):
        return {"type": "bt_out_conn_status", "status": pkt.code_l, "raw": raw.hex(" ")}
    if key in ((1, 12, 101), (1, 12, 37)):
        return {"type": "bt_out_disconnect", "status": pkt.code_l}
    if key in ((1, 12, 102), (1, 12, 38)):
        return {"type": "bt_out_unpair", "status": pkt.code_l}

    # Playback control (main=1, sub=8)
    if key in ((1, 8, 81), (1, 8, 33)):
        return {"type": "playback_state", "code": pkt.code_l, "playing": pkt.code_l == 1}
    if key == (1, 8, 97):
        return {"type": "playback_ctrl_ack", "code": pkt.code_l}

    # Virtual remote keys (main=9, sub=2)
    if key == (9, 2, 97):
        return {"type": "remote_key_ack", "code": pkt.code_l}

    # Sonic soundscapes (main=7, sub=4)
    if key in ((7, 4, 85), (7, 4, 37)):
        return {"type": "sonic_play", "sonic_type": pkt.data_l, "playing": pkt.code_l == 2, "code": pkt.code_l}
    if key == (7, 4, 83):
        return {"type": "sonic_timer", "sonic_type": pkt.data_l, "timer_val": pkt.code_l | (pkt.code_h << 8)}
    if key == (7, 4, 84):
        return {"type": "sonic_volume", "sonic_type": pkt.code_l, "volume": pkt.data_l | (pkt.data_h << 8)}
    if key == (7, 4, 99):
        return {"type": "sonic_timer_ack", "code": pkt.code_l}
    if key == (7, 4, 100):
        return {"type": "sonic_volume_ack", "code": pkt.code_l}
    if key == (7, 4, 101):
        return {"type": "sonic_play_ack", "code": pkt.code_l}

    # Auracast RX
    if key in ((17, 3, 81), (17, 3, 33)):
        return {"type": "auracast_rx_current", **parse_auracast_rx_current(raw)}
    if key in ((17, 3, 82), (17, 3, 34)):
        return {"type": "auracast_rx_list", **parse_auracast_rx_list(raw)}
    if key in ((17, 3, 85), (17, 3, 37)):
        return {"type": "auracast_rx_program", "code": pkt.code_l, "raw": pkt.raw}
    if key in ((17, 3, 99), (17, 3, 35)):
        return {"type": "auracast_rx_select", "status": pkt.code_l}
    if key in ((17, 3, 100), (17, 3, 36)):
        return {"type": "auracast_rx_scan_status", "status": pkt.code_l}

    # Auracast TX
    if key in ((17, 3, 87), (17, 3, 39)):
        return {"type": "auracast_tx_mode", **parse_auracast_tx_status(raw)}
    if key == (17, 3, 103):
        return {"type": "auracast_tx_mode_ack", "code": pkt.code_l}
    if key in ((17, 3, 91), (17, 3, 43)):
        return {"type": "auracast_tx_passwd", "password": parse_auracast_tx_passwd(raw), "raw": raw.hex(" ")}
    if key == (17, 3, 107):
        return {"type": "auracast_tx_passwd_ack", "code": pkt.code_l}
    if key == (17, 3, 104):
        return {"type": "auracast_tx_start_stop_ack", "code": pkt.code_l, "data": pkt.data_l}

    return None
