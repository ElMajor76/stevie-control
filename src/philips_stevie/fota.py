"""Official Philips FOTA server client & BLE OTA transfer manager (zero external deps)."""

from __future__ import annotations

from collections import deque
from contextlib import contextmanager
from dataclasses import dataclass, field
import errno
import hashlib
import json
import logging
import os
from pathlib import Path
import queue
import re
import stat
import struct
import sys
import tempfile
import threading
import time
from typing import Callable, Iterator
import urllib.error
import urllib.parse
import urllib.request
import zlib

from .config import DATA_DIR
from .i18n import N_, _
from .protocol import (
    cmd_fw_update_packet,
    cmd_fw_update_start,
    cmd_get_fw_cur_ver,
    cmd_get_fw_rbv,
    cmd_get_fw_update_size,
    cmd_set_fw_cur_ver,
    cmd_set_fw_rbv,
)

FOTA_BASE_URL = "https://prod.tpvdevices.com/"
log = logging.getLogger("philips_stevie")
FIRMWARE_CACHE_DIR = DATA_DIR / "firmware"
RESUME_STATE_PATH = DATA_DIR / "ota_resume.json"
# STEVIE_FIRMWARE_UPDATE=0 retire la mise à jour de l'interface et bloque requêtes et transfert.
FIRMWARE_UPDATE_ENABLED = os.environ.get("STEVIE_FIRMWARE_UPDATE") != "0"

# Avertissements communs à Linux, Windows et la CLI, à traduire par `_()` au moment de l'affichage.
FIRMWARE_WARNING = N_(
    "Updating the firmware is a sensitive operation. An interruption or error during the transfer could permanently "
    "damage your turntable. Do not turn it off or disable Bluetooth while the update is in progress. This app is not "
    "made or approved by Philips, and the official Philips app remains available."
)
FIRMWARE_CHECK_NOTICE = N_(
    "Checking for updates contacts a Philips server and sends it your turntable’s Bluetooth address. "
    "This app is not made or approved by Philips."
)
FIRMWARE_CONFIRM = N_("I understand that my turntable could be permanently damaged and I accept this risk.")
MIN_FW_SIZE = 1024
MAX_FW_SIZE = 16 * 1024 * 1024
MAX_RESPONSE_SIZE = 1024 * 1024  # réponse JSON du serveur


def _require_enabled() -> None:
    """Dernière protection, en plus de l'interface : ni requête, ni téléchargement, ni transfert."""
    if not FIRMWARE_UPDATE_ENABLED:
        raise RuntimeError(_("Firmware updates are turned off in this app."))


@dataclass(frozen=True)
class FotaCheckResult:
    update_available: bool
    current_version: str
    latest_version: str | None
    download_url: str | None
    md5_hash: str | None
    whats_new: str
    force_upgrade: bool
    message: str


def normalize_version_str(ver: str) -> str:
    """Normalize versions like '0.0.55', 'V55', or '00.00.55' to 'XX.YY.ZZ'."""
    s = (ver or "").strip()
    m = re.search(r"(\d+)\.(\d+)\.(\d+)", s)
    if m:
        return f"{int(m.group(1)) % 100:02d}.{int(m.group(2)) % 100:02d}.{int(m.group(3)) % 100:02d}"
    m = re.search(r"[vV](\d+)", s)
    if m:
        return f"00.00.{int(m.group(1)) % 100:02d}"
    digits = "".join(ch for ch in s if ch.isdigit())
    if digits:
        d = digits[-6:].rjust(6, "0")
        return f"{d[0:2]}.{d[2:4]}.{d[4:6]}"
    return "00.00.00"


def parse_strict_version(ver: str | None) -> str | None:
    """Renvoie « XX.YY.ZZ », ou None si la version est absente, ambiguë, trop grande ou nulle.

    À la différence de normalize_version_str(), rien n'est deviné ni tronqué : le résultat
    peut servir à identifier une image ou à prouver qu'une version est installée.
    """
    s = (ver or "").strip()
    m = re.search(r"(?<![\d.])(\d+)\.(\d+)\.(\d+)(?!\.?\d)", s)
    if m:
        parts = [int(g) for g in m.groups()]
    elif m := re.fullmatch(r"[vV](\d+)", s):
        parts = [0, 0, int(m.group(1))]
    elif re.fullmatch(r"\d{6}", s):
        parts = [int(s[0:2]), int(s[2:4]), int(s[4:6])]
    else:
        return None
    if max(parts) > 99 or not any(parts):
        return None
    return "{:02d}.{:02d}.{:02d}".format(*parts)


def infer_version_from_filename(path: Path) -> str | None:
    """Extract version like 'V55' or '0.0.55' from a firmware filename."""
    name = path.name
    if re.search(r"\d+\.\d+\.\d+", name):
        return parse_strict_version(name)
    m = re.search(r"(?:^|[_\-\s])([vV]\d+)(?:[_\-\s.]|$)", name)
    return parse_strict_version(m.group(1)) if m else None


def compute_file_md5(path: Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


# Nom BLE inscrit dans les images du TAV3000 ; le TAV5000 s'annonce « The Stevie Pro-LE ».
MODEL_MARKER = b"The Stevie-LE"
_SAME_MODEL_NAMES = (MODEL_MARKER, b"Philips TAV3000-LE")
_BLE_NAME_RE = re.compile(
    rb"(?<![\x20-\x7e])((?:The|Philips) [\x20-\x7e]{1,24}-LE(?:-?[A-Z])?)(?![\x20-\x7e])"
)
_OTHER_MODEL_RE = re.compile(rb"The Stevie Pro|TAV5000")


@dataclass(frozen=True)
class FirmwareCheck:
    """Résultat du contrôle d'une image acceptée."""

    size: int
    md5: str
    md5_verified: bool
    warnings: tuple[str, ...]


def _size_error(size: int) -> str:
    return _("Invalid firmware size ({size} bytes; expected between {minimum} and {maximum}).").format(
        size=size, minimum=MIN_FW_SIZE, maximum=MAX_FW_SIZE
    )


def read_firmware_file(path: Path) -> bytes:
    """Lit une image sans jamais charger plus que la taille maximale d'un firmware.

    Lève OSError si ce n'est pas un fichier ordinaire lisible, ValueError s'il est trop gros.
    """
    info = path.stat()
    if not stat.S_ISREG(info.st_mode):  # un tube ou un périphérique pourrait bloquer la lecture
        code = errno.EISDIR if stat.S_ISDIR(info.st_mode) else errno.EINVAL
        raise OSError(code, os.strerror(code), str(path))
    if info.st_size > MAX_FW_SIZE:
        raise ValueError(_size_error(info.st_size))
    with path.open("rb") as fh:
        data = fh.read(MAX_FW_SIZE + 1)
    if len(data) > MAX_FW_SIZE:  # le fichier a grossi entre-temps
        raise ValueError(_size_error(len(data)))
    return data


def _md5_error(expected: str, received: str) -> str:
    return _("Invalid MD5 checksum (expected: {expected}, received: {received}).").format(
        expected=expected, received=received
    )


# Bluetrum (zklx / QUEN) container constants and validation helpers.
_BLUETRUM_ENVELOPE_SIZE = 0x16
_BLUETRUM_FOT_SIZE = 0x200
_BLUETRUM_FOT_MAGIC = b"FOT\x00"
_BLUETRUM_CHIP_PREFIX = b"QUEN"
_BLUETRUM_CHIPID = b"QUEN\x01\x00\x00\x00"
_BLUETRUM_BOOT_SEED = 0x474D564C
_BLUETRUM_XAPP_SEED = 0x50504158
_BLUETRUM_DOWN_MAGIC = b"\xc4\xcf\xd7\xce"
_BLUETRUM_INFO_MAGIC = b"INFO"
_BLUETRUM_XCOD_MAGIC = b"\xd8\xc3\xcf\xc4"
_BLUETRUM_XRES_MAGIC = b"\xd8\xd2\xc5\xd3"
_BLUETRUM_B3_DELTA = (0x00, 0x01, 0x03, 0x06, 0x0C, 0x18, 0x31, 0x62)
_BLUETRUM_B3_XOR = tuple(int(f"{val:08b}"[::-1], 2) for val in reversed(_BLUETRUM_B3_DELTA))


def _bluetrum_crc16(buf: bytes, init: int = 0xFFFF) -> int:
    """Compute CRC-16/CCITT-FALSE (poly 0x1021, no reflection, no xorout)."""
    crc = init & 0xFFFF
    for byte in buf:
        crc ^= byte << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021 if crc & 0x8000 else crc << 1) & 0xFFFF
    return crc


def _bluetrum_lfsr(buf: bytes, seed: int) -> bytes:
    """XOR buffer with the Bluetrum 32-bit Fibonacci LFSR keystream (mask 0xc5)."""
    state = seed & 0xFFFFFFFF
    b0 = state & 0xFF
    b3 = (state >> 24) & 0xFF
    for i, delta in enumerate(_BLUETRUM_B3_XOR):
        if (b0 >> i) & 1:
            b3 ^= delta
    state = (state & 0x00FFFFFF) | (b3 << 24)
    out = bytearray(len(buf))
    for idx, byte in enumerate(buf):
        out[idx] = byte ^ (state & 0xFF)
        for _ in range(8):
            fb = (state ^ (state >> 2) ^ (state >> 6) ^ (state >> 7)) & 1
            state = (state >> 1) | (fb << 31)
    return bytes(out)


def _validate_bluetrum_container(data: bytes) -> list[str]:
    """Validate internal integrity of a Bluetrum 'zklx' firmware container.

    Returns a list of English technical fault strings (empty when valid).
    """
    faults: list[str] = []
    size = len(data)
    base = _BLUETRUM_ENVELOPE_SIZE
    if size < base + _BLUETRUM_FOT_SIZE:
        return ["Container is too short for the primary FOT header."]

    fot = data[base : base + _BLUETRUM_FOT_SIZE]
    if fot[:4] != _BLUETRUM_FOT_MAGIC:
        faults.append("Primary FOT header magic mismatch.")
        return faults

    xcod_rel, _unused, fot2_rel, boot_rel = struct.unpack_from("<IIII", fot, 0x60)
    fot2_pos = base + fot2_rel
    if fot2_pos < base or fot2_pos + _BLUETRUM_FOT_SIZE > size:
        faults.append("Secondary FOT header is out of bounds.")
    elif data[fot2_pos : fot2_pos + _BLUETRUM_FOT_SIZE] != fot:
        faults.append("Primary and secondary FOT headers do not match.")

    if fot[0x10:0x18] != _BLUETRUM_CHIPID:
        faults.append("Unexpected chip ID in FOT header.")

    boot_pos = base + boot_rel
    if boot_pos < base or boot_pos + 0x400 > size:
        faults.append("Boot metadata region is out of bounds.")
    else:
        boot_hdr = _bluetrum_lfsr(data[boot_pos : boot_pos + 0x40], _BLUETRUM_BOOT_SEED)
        hmagic = boot_hdr[:4]
        if hmagic[0] != 0x5A or (sum(hmagic) & 0xFF) != 0:
            faults.append("Invalid boot header magic or byte sum.")
        if boot_hdr[0x04:0x0C] != _BLUETRUM_CHIPID:
            faults.append("Unexpected chip ID in boot header.")
        stored_bh_crc = struct.unpack_from("<H", boot_hdr, 62)[0]
        if _bluetrum_crc16(boot_hdr[:62]) != stored_bh_crc:
            faults.append("Invalid boot header CRC-16.")

        rt_crc = struct.unpack_from("<H", data, boot_pos + 0x80)[0]
        rt_seed = _BLUETRUM_XAPP_SEED ^ (rt_crc * 0x00010001)
        region_table = _bluetrum_lfsr(data[boot_pos + 0x40 : boot_pos + 0x80], rt_seed)
        if _bluetrum_crc16(region_table) != rt_crc:
            faults.append("Invalid region table CRC-16.")

        down_sec = data[boot_pos + 0xC0 : boot_pos + 0x100]
        if down_sec[:4] != _BLUETRUM_DOWN_MAGIC or (sum(down_sec) & 0xFF) != 0:
            faults.append("Invalid DOWN section magic or byte sum.")

        info_sec = data[boot_pos + 0x100 : boot_pos + 0x400]
        if info_sec[:4] != _BLUETRUM_INFO_MAGIC or (sum(info_sec) & 0xFF) != 0:
            faults.append("Invalid INFO section magic or byte sum.")

        bootoff, bootsz, bootcrc = struct.unpack_from("<IIH", boot_hdr, 0x14)
        bc_pos = boot_pos + bootoff
        if bootsz == 0 or (bootsz % 512) != 0 or bc_pos < base or bc_pos + bootsz > size:
            faults.append("Boot code offset or size is invalid.")
        else:
            bc_plain = bytearray()
            base_bc_seed = _BLUETRUM_BOOT_SEED ^ (bootcrc * 0x00010001)
            for idx in range(bootsz // 512):
                blk = data[bc_pos + idx * 512 : bc_pos + (idx + 1) * 512]
                bc_plain.extend(_bluetrum_lfsr(blk, base_bc_seed ^ (idx + 1)))
            if _bluetrum_crc16(bc_plain) != bootcrc:
                faults.append("Invalid boot code CRC-16.")

    xcod_pos = base + xcod_rel
    if xcod_pos < base or xcod_pos + 16 > size:
        faults.append("XCOD header is out of bounds.")
    else:
        xcod_hdr = data[xcod_pos : xcod_pos + 16]
        xcod_hsize, xcod_dsize, _xcod_wtw, xcod_crc = struct.unpack_from("<IIHH", xcod_hdr, 4)
        if xcod_hdr[:4] != _BLUETRUM_XCOD_MAGIC or xcod_hsize < 16 or _bluetrum_crc16(xcod_hdr[:14]) != xcod_crc:
            faults.append("Invalid XCOD header.")
        elif xcod_pos + xcod_hsize + xcod_dsize + 16 > size:
            faults.append("XRES header is out of bounds.")
        else:
            xres_pos = xcod_pos + xcod_hsize + xcod_dsize
            xres_hdr = data[xres_pos : xres_pos + 16]
            xres_hsize, xres_dsize, _xres_wtw, xres_crc = struct.unpack_from("<IIHH", xres_hdr, 4)
            if (
                xres_hdr[:4] != _BLUETRUM_XRES_MAGIC
                or xres_hsize < 16
                or _bluetrum_crc16(xres_hdr[:14]) != xres_crc
                or xres_pos + xres_hsize + xres_dsize > size
            ):
                faults.append("Invalid XRES header.")

    return faults


def validate_firmware_image(data: bytes, official_md5: str | None = None) -> FirmwareCheck:
    """Contrôle une image avant tout envoi ; lève ValueError si elle doit être refusée.

    Format constaté sur l'image officielle V55 : CRC32 des octets 8 à la fin à l'offset 4,
    taille totale à l'offset 8 (uint32 little-endian), puis le nom BLE du modèle.

    Toujours bloquants : taille aberrante, MD5 officiel différent, autre modèle identifié.
    Taille d'en-tête, CRC32 et marqueur absent bloquent aussi, sauf si le MD5 fourni par le
    serveur officiel correspond : le fichier est alors exactement celui publié pour ce modèle,
    et l'écart (nouveau format possible) devient un avertissement.
    """
    size = len(data)
    if not (MIN_FW_SIZE <= size <= MAX_FW_SIZE):
        raise ValueError(_size_error(size))
    md5 = hashlib.md5(data).hexdigest()
    official = (official_md5 or "").strip().lower()
    if official and official != md5:
        raise ValueError(_md5_error(official, md5))

    names = set(_BLE_NAME_RE.findall(data))
    foreign = sorted(names - set(_SAME_MODEL_NAMES)) or _OTHER_MODEL_RE.findall(data)
    if foreign:
        raise ValueError(
            _("This firmware is made for another model ({model}), not for the TAV3000.").format(
                model=foreign[0].decode("ascii")
            )
        )

    problems: list[str] = []
    crc, header_size = struct.unpack_from("<II", data, 4)
    if header_size != size:
        problems.append(
            _("The size stated in the file header ({stated}) differs from the actual size ({actual}).").format(
                stated=header_size, actual=size
            )
        )
    elif crc != zlib.crc32(data[8:]):
        problems.append(_("The CRC32 checksum in the file header is wrong."))
    if MODEL_MARKER not in names:
        problems.append(_("The file does not mention the TAV3000 model (“The Stevie-LE”)."))
    if data[:4] != b"zklx":
        log.warning("Conteneur firmware : en-tête magic inattendu (%r)", data[:4])
        problems.append(_("The internal structure of the firmware file is invalid."))
    else:
        base = _BLUETRUM_ENVELOPE_SIZE
        if size >= base + _BLUETRUM_FOT_SIZE:
            fot = data[base : base + _BLUETRUM_FOT_SIZE]
            if fot[:4] == _BLUETRUM_FOT_MAGIC and fot[0x10:0x14] != _BLUETRUM_CHIP_PREFIX:
                raise ValueError(_("This firmware is made for another chip, not for the TAV3000."))
        faults = _validate_bluetrum_container(data)
        if faults:
            log.warning("Structure interne du firmware invalide : %s", "; ".join(faults))
            problems.append(_("The internal structure of the firmware file is invalid."))
    if problems and not official:
        raise ValueError(" ".join((_("The firmware file is not valid."), *problems)))
    return FirmwareCheck(size, md5, bool(official), tuple(problems))


def _parse_fota_response(raw_text: str) -> tuple[int, dict]:
    """Lève ValueError si la réponse n'est pas un objet JSON."""
    top = json.loads(raw_text) if raw_text.strip() else {}
    if not isinstance(top, dict):
        raise ValueError("objet JSON attendu")
    try:
        status_code = int(top.get("statusCode") or 0)
    except (TypeError, ValueError, OverflowError):
        status_code = 0
    body_raw = top.get("body", {})
    if isinstance(body_raw, str):
        try:
            body = json.loads(body_raw)
        except json.JSONDecodeError:
            body = {"message": body_raw}
    else:
        body = body_raw
    return status_code, body if isinstance(body, dict) else {}


def _text(body: dict, key: str) -> str:
    """Champ texte ; un null JSON vaut une chaîne vide, pas « None »."""
    return str(body.get(key) or "").strip()


def _flag(value: object) -> bool:
    """Booléen JSON, ou son équivalent en texte ou en nombre ; « false » en texte reste faux."""
    return str(value).strip().lower() in ("true", "1", "yes")


def _post_json(
    url: str,
    payload: dict,
    bearer_token: str | None = None,
    timeout: float = 20.0,
) -> tuple[int, dict]:
    data = json.dumps(payload).encode("utf-8")
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "Accept-Encoding": "identity",
    }
    if bearer_token:
        headers["Authorization"] = f"Bearer {bearer_token}"
    req = urllib.request.Request(url, data=data, headers=headers, method="POST")
    try:
        with _open_https(req, timeout) as resp:
            text = resp.read(MAX_RESPONSE_SIZE).decode("utf-8", errors="replace")
        try:
            return _parse_fota_response(text)
        except ValueError as err:
            raise RuntimeError(
                _("The firmware check failed (code {code}): {error}").format(code=resp.status, error=text[:200])
            ) from err
    except urllib.error.HTTPError as err:
        with err:
            text = err.read(MAX_RESPONSE_SIZE).decode("utf-8", errors="replace")
        try:
            return _parse_fota_response(text)
        except ValueError:
            raise RuntimeError(_("HTTP error {code} from the firmware server: {error}").format(code=err.code, error=text[:200])) from err


def check_latest_firmware(
    mac: str,
    current_version: str,
    model_name: str = "TAV3000",
    base_url: str = FOTA_BASE_URL,
    timeout: float = 20.0,
) -> FotaCheckResult:
    """Query Philips official FOTA API (register -> signon -> latestfirmware)."""
    _require_enabled()
    norm_ver = normalize_version_str(current_version)
    base = base_url.rstrip("/") + "/"

    # 1. Register device (200 OK or 450 already registered)
    reg_status, reg_body = _post_json(
        base + "register",
        {
            "deviceid": mac,
            "devicetype": "BT_SPEAKER",
            "modelname": model_name,
            "chipsetvendor": "RSR",
            "chipsetsolution": "JL7012C6",
            "fwversion": norm_ver,
        },
        timeout=timeout,
    )
    if reg_status not in (200, 450):
        msg = reg_body.get("message") or f"HTTP {reg_status}"
        raise RuntimeError(
            _("Registration with the firmware server failed (code {code}): {error}").format(code=reg_status, error=msg)
        )

    # 2. Sign-on to obtain bearer token
    sign_status, sign_body = _post_json(
        base + "signon",
        {"deviceid": mac},
        timeout=timeout,
    )
    if sign_status != 200 or not sign_body.get("token"):
        msg = sign_body.get("message") or f"HTTP {sign_status}"
        raise RuntimeError(
            _("Sign-in to the firmware server failed (code {code}): {error}").format(code=sign_status, error=msg)
        )
    token = str(sign_body["token"])

    # 3. Check latest firmware
    fw_status, fw_body = _post_json(
        base + "latestfirmware",
        {
            "deviceid": mac,
            "modelname": model_name,
            "fwversion": norm_ver,
        },
        bearer_token=token,
        timeout=timeout,
    )
    if fw_status == 415:
        return FotaCheckResult(
            update_available=False,
            current_version=norm_ver,
            latest_version=norm_ver,
            download_url=None,
            md5_hash=None,
            whats_new="",
            force_upgrade=False,
            message=str(fw_body.get("message") or _("The firmware is already up to date.")),
        )
    if fw_status == 200:
        latest = _text(fw_body, "fwversion") or None
        url = _text(fw_body, "downloadurl") or None
        md5_hash = _text(fw_body, "firmwarehash") or None
        whats_new = _text(fw_body, "whatsnew")
        force = _flag(fw_body.get("forceupgrade"))
        default_message = _("An update is available.") if url else _("The firmware is already up to date.")
        return FotaCheckResult(
            update_available=bool(url),
            current_version=norm_ver,
            latest_version=latest,
            download_url=url,
            md5_hash=md5_hash,
            whats_new=whats_new,
            force_upgrade=force,
            message=str(fw_body.get("message") or default_message),
        )
    msg = fw_body.get("message") or f"HTTP {fw_status}"
    raise RuntimeError(_("The firmware check failed (code {code}): {error}").format(code=fw_status, error=msg))


class _HttpsOnlyRedirectHandler(urllib.request.HTTPRedirectHandler):
    """Refuse toute redirection qui quitterait HTTPS ; le jeton ne suit jamais vers un autre serveur."""

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        _require_https(newurl)
        new_req = super().redirect_request(req, fp, code, msg, headers, newurl)
        if new_req is not None and _origin(newurl) != _origin(req.full_url):
            new_req.remove_header("Authorization")
        return new_req


def _origin(url: str) -> tuple[str | None, int]:
    parsed = urllib.parse.urlparse(url)
    return parsed.hostname, parsed.port or 443


def _require_https(url: str) -> None:
    parsed = urllib.parse.urlparse(url)
    if parsed.scheme.lower() != "https" or not parsed.hostname:
        raise ValueError(_("Download refused: the firmware address does not use HTTPS."))


def _open_https(req: urllib.request.Request, timeout: float):
    _require_https(req.full_url)
    handlers: list[urllib.request.BaseHandler] = [_HttpsOnlyRedirectHandler()]
    if sys.platform == "win32":
        import ssl
        import truststore

        handlers.append(urllib.request.HTTPSHandler(context=truststore.SSLContext(ssl.PROTOCOL_TLS_CLIENT)))
    return urllib.request.build_opener(*handlers).open(req, timeout=timeout)


def download_firmware(
    url: str,
    dest_dir: Path = FIRMWARE_CACHE_DIR,
    expected_md5: str | None = None,
    on_progress: Callable[[int, int, int], None] | None = None,
    timeout: float = 60.0,
) -> Path:
    """Download a firmware image atomically into dest_dir and verify MD5 if provided."""
    _require_enabled()
    _require_https(url)
    dest_dir.mkdir(parents=True, exist_ok=True)
    parsed = urllib.parse.urlparse(url)
    raw_name = Path(urllib.parse.unquote(parsed.path)).name
    safe_name = re.sub(r"[^A-Za-z0-9._\-]", "_", raw_name)
    if not safe_name or safe_name.startswith("."):  # vide, « . », « .. » ou fichier caché
        safe_name = "philips_firmware.bin"
    final_path = dest_dir / safe_name
    if final_path.resolve().parent != dest_dir.resolve():  # lien symbolique vers un autre dossier
        raise OSError(errno.EINVAL, os.strerror(errno.EINVAL), str(final_path))

    md5 = hashlib.md5()
    downloaded = 0
    tmp_path: Path | None = None
    try:
        req = urllib.request.Request(url, headers={"Accept-Encoding": "identity"})
        with _open_https(req, timeout) as resp:
            length = str(resp.headers.get("Content-Length") or "").strip()
            total = int(length) if re.fullmatch(r"[0-9]{1,18}", length) else 0
            if total > MAX_FW_SIZE:
                raise ValueError(_("Download refused: the file is too large to be a firmware."))
            fd, tmp_name = tempfile.mkstemp(prefix=".firmware.", suffix=".part", dir=dest_dir)
            tmp_path = Path(tmp_name)
            with os.fdopen(fd, "wb") as out:
                while True:
                    chunk = resp.read(32768)
                    if not chunk:
                        break
                    downloaded += len(chunk)
                    if downloaded > MAX_FW_SIZE:
                        raise ValueError(_("Download refused: the file is too large to be a firmware."))
                    out.write(chunk)
                    md5.update(chunk)
                    if on_progress:
                        pct = int(downloaded * 100 / total) if total > 0 else 0
                        on_progress(downloaded, total, pct)
                out.flush()
                os.fsync(out.fileno())
        if total > 0 and downloaded != total:
            raise ValueError(
                _("Incomplete download ({received} of {total} bytes).").format(received=downloaded, total=total)
            )
        actual_md5 = md5.hexdigest()
        if expected_md5 and actual_md5.lower() != expected_md5.strip().lower():
            raise ValueError(_md5_error(expected_md5, actual_md5))
        tmp_path.replace(final_path)
        return final_path
    except BaseException:
        if tmp_path is not None:
            try:
                tmp_path.unlink(missing_ok=True)
            except OSError:
                pass
        raise


class ResumeStore:
    """Mémorise l'image en cours d'envoi, pour ne reprendre qu'avec exactement la même."""

    def __init__(self, path: Path) -> None:
        self.path = path

    def matches(self, record: dict) -> bool:
        try:
            return json.loads(self.path.read_text(encoding="utf-8")) == record
        except (OSError, ValueError):
            return False

    def save(self, record: dict) -> None:
        """Écrit atomiquement ; en cas d'échec, efface l'ancien enregistrement et relance OSError."""
        tmp_name: str | None = None
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
            fd, tmp_name = tempfile.mkstemp(prefix=f".{self.path.name}.", dir=self.path.parent)
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                json.dump(record, fh)
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, self.path)
        except OSError:
            for leftover in (tmp_name, self.path):
                try:
                    if leftover is not None:
                        Path(leftover).unlink(missing_ok=True)
                except OSError:
                    pass  # l'erreur d'origine, relancée ci-dessous, arrête déjà le transfert
            raise

    def clear(self) -> None:
        self.path.unlink(missing_ok=True)


@dataclass(eq=False)
class _OtaSession:
    """État propre à une mise à jour ; un thread garde sa session, jamais la suivante."""

    data: bytes
    target_ver: str
    previous_ver: str | None
    record: dict
    chunk_size: int = 489
    rbv: int = 0
    resuming: bool = False
    requested_end: int = 0  # fin de la dernière fenêtre demandée
    issued_end: int = 0  # fin du dernier paquet écrit avec succès
    # Fin du paquet en cours d'écriture, 0 sinon : la platine peut y répondre avant le retour de l'écriture.
    inflight_end: int = 0
    stalled_windows: int = 0
    device_confirmed: bool = False
    link_lost: bool = False
    accept_version: bool = False
    deadline: float = 0.0
    timer_gen: int = 0
    cancel_timer: Callable[[], None] | None = None
    closed: threading.Event = field(default_factory=threading.Event)
    jobs: queue.SimpleQueue = field(default_factory=queue.SimpleQueue)


def _schedule_with_thread(delay_s: float, callback: Callable[[], None]) -> Callable[[], None]:
    timer = threading.Timer(delay_s, callback)
    timer.daemon = True
    timer.start()
    return timer.cancel


class BleOtaManager:
    """State machine implementing Philips FirmwareAPI BLE OTA protocol.

    Chaque étape est surveillée par un délai maximal et chaque session se termine par un seul
    appel à on_complete. La fin du transfert n'est pas un succès : le gestionnaire passe par
    VERIFYING, où l'interface se reconnecte et fait lire la version installée.

    on_progress et on_complete peuvent être appelés depuis un autre thread et ne doivent pas
    bloquer. Tous les rappels sont émis hors du verrou, un par un et dans l'ordre : ils peuvent
    donc rappeler le gestionnaire, même depuis un autre thread. on_complete(True, …) n'est émis
    que pour un succès établi ; last_outcome distingue un échec d'un résultat impossible à vérifier.
    """

    IDLE = "IDLE"
    GET_SIZE = "GET_SIZE"
    GET_RBV = "GET_RBV"
    GET_CUR_VER = "GET_CUR_VER"
    SET_RBV = "SET_RBV"
    SET_CUR_VER = "SET_CUR_VER"
    START = "START"
    TRANSFERRING = "TRANSFERRING"
    WAITING_REBOOT = "WAITING_REBOOT"
    VERIFYING = "VERIFYING"

    SUCCESS = "success"
    FAILURE = "failure"
    UNVERIFIED = "unverified"

    DEFAULT_TIMEOUTS: dict[str, float] = {
        GET_SIZE: 15.0,
        GET_RBV: 15.0,
        GET_CUR_VER: 15.0,
        SET_RBV: 15.0,
        SET_CUR_VER: 15.0,
        START: 30.0,
        TRANSFERRING: 30.0,
        WAITING_REBOOT: 120.0,
        VERIFYING: 300.0,
    }
    MIN_CHUNK_SIZE = 20
    MAX_CHUNK_SIZE = 492  # une valeur GATT ne dépasse pas 512 octets, enveloppe de la trame comprise
    MAX_WINDOW_SIZE = 0x7FFF  # l'application officielle lit la fenêtre comme un entier signé
    MAX_STALLED_WINDOWS = 10

    def __init__(
        self,
        write_fn: Callable[[bytes], None],
        get_mtu_fn: Callable[[], int | None],
        on_progress: Callable[[int, int, int, str], None],
        on_complete: Callable[[bool, str], None],
        retry_delay_s: float = 0.05,
        use_threads: bool = True,
        timeouts: dict[str, float] | None = None,
        resume_path: Path | None = None,
        schedule_fn: Callable[[float, Callable[[], None]], Callable[[], None]] = _schedule_with_thread,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._write_fn = write_fn
        self._get_mtu_fn = get_mtu_fn
        self._on_progress = on_progress
        self._on_complete = on_complete
        self._on_verify: Callable[[bool], None] | None = None
        self._get_device_id_fn: Callable[[], str | None] = lambda: None
        self._retry_delay_s = retry_delay_s
        self._use_threads = use_threads
        self._timeouts = {**self.DEFAULT_TIMEOUTS, **(timeouts or {})}
        self._resume = ResumeStore(resume_path or RESUME_STATE_PATH)
        self._schedule = schedule_fn
        self._clock = clock

        self.state = self.IDLE
        self.last_outcome: str | None = None
        self._session: _OtaSession | None = None
        self._job_running = False
        self._lock = threading.RLock()  # à prendre par _transaction() dès qu'un rappel peut partir
        self._depth = 0
        self._outbox: deque[tuple[_OtaSession | None, Callable[[], None]]] = deque()
        self._delivering = False

    # ---------------- État public ----------------

    @property
    def is_active(self) -> bool:
        """Vrai tant que couper la liaison ou fermer l'application peut gêner la mise à jour.

        Faux pendant la vérification : plus rien n'est envoyé, et l'interface doit pouvoir
        se reconnecter et interroger la platine normalement.
        """
        return self.state not in (self.IDLE, self.VERIFYING)

    @property
    def is_verifying(self) -> bool:
        return self.state == self.VERIFYING

    @property
    def can_cancel(self) -> bool:
        """Une fois toute l'image reçue, la platine l'installe : il est trop tard pour annuler."""
        return self.is_active and self.state != self.WAITING_REBOOT

    def set_verify_handler(
        self,
        handler: Callable[[bool], None] | None,
        get_device_id_fn: Callable[[], str | None] = lambda: None,
    ) -> None:
        """handler(liaison_perdue) doit ramener la platine et faire lire sa version courte.

        get_device_id_fn identifie la platine connectée, pour ne pas en vérifier une autre.
        """
        self._on_verify = handler
        self._get_device_id_fn = get_device_id_fn

    def start(
        self,
        fw_path: Path,
        target_version: str | None = None,
        *,
        current_version: str | None = None,
        official_md5: str | None = None,
        expected_md5: str | None = None,
        device_id: str | None = None,
    ) -> None:
        """Contrôle l'image puis lance le transfert.

        official_md5 vient du serveur Philips ; expected_md5 est celui du fichier que
        l'utilisateur a confirmé (refus si le fichier a changé depuis).
        """
        _require_enabled()
        data = read_firmware_file(fw_path)
        check = validate_firmware_image(data, official_md5)
        if expected_md5 and expected_md5.strip().lower() != check.md5:
            raise ValueError(_("The firmware file has changed since it was confirmed."))
        # Sans version, ni la reprise ni la vérification finale ne seraient fiables, et il
        # faudrait annoncer une fausse version à la platine : on refuse.
        target = parse_strict_version(target_version) if target_version else infer_version_from_filename(fw_path)
        if target is None:
            raise ValueError(
                _(
                    "Unknown firmware version: the file name must contain it "
                    "(for example “_V55_” or “0.0.55”)."
                )
            )
        session = _OtaSession(
            data=data,
            target_ver=target,
            previous_ver=parse_strict_version(current_version),
            record={"md5": check.md5, "size": check.size, "version": target, "device": device_id or ""},
        )
        with self._transaction():
            if self.is_verifying:
                raise RuntimeError(_("The previous update is still being verified."))
            if self._session is not None:
                raise RuntimeError(_("A firmware update is already in progress."))
            if self._job_running:
                raise RuntimeError(_("The previous transfer is finishing. Try again in a few seconds."))
            self._session = session
            self.last_outcome = None
            if self._use_threads:
                threading.Thread(target=self._worker_loop, args=(session,), daemon=True).start()
            self._progress(session, 0, _("Preparing the transfer…"))
            self._step(session, self.GET_SIZE, cmd_get_fw_update_size())

    def cancel(self) -> bool:
        """Annule si c'est encore possible ; renvoie False sinon."""
        with self._transaction():
            session = self._session
            if session is None or not self.can_cancel:
                return False
            return self._finish(session, self.FAILURE, _("Update canceled."))

    # ---------------- Verrou et rappels ----------------

    @contextmanager
    def _transaction(self) -> Iterator[None]:
        """Modifie l'état sous verrou ; les rappels demandés partent après sa libération complète."""
        deliver = False
        try:
            with self._lock:
                self._depth += 1
                try:
                    yield
                finally:
                    self._depth -= 1
                    deliver = self._depth == 0 and bool(self._outbox) and not self._delivering
                    if deliver:
                        self._delivering = True
        finally:  # même après une erreur, sinon plus aucun rappel ne partirait
            if deliver:
                self._deliver()

    def _deliver(self) -> None:
        """Émet les rappels en attente. Un seul thread à la fois : la fin ne double jamais la progression."""
        error: Exception | None = None
        try:
            while True:
                with self._lock:
                    if not self._outbox:
                        self._delivering = False
                        break
                    session, action = self._outbox.popleft()
                    if session is not None and not self._is_current(session):
                        continue  # session terminée ou remplacée entre-temps
                try:
                    action()
                except Exception as exc:  # les rappels suivants, dont la fin, doivent partir
                    error = error or exc
        except BaseException:
            self._delivering = False
            raise
        if error is not None:
            raise error

    # ---------------- Travaux, écritures et délais ----------------

    def _is_current(self, session: _OtaSession) -> bool:
        return self._session is session and not session.closed.is_set()

    def _submit(self, session: _OtaSession, job: Callable[[], None]) -> None:
        if self._use_threads:
            session.jobs.put(job)
        else:
            self._outbox.append((session, lambda: self._run_job(session, job)))

    def _run_job(self, session: _OtaSession, job: Callable[[], None]) -> None:
        # start() refuse une nouvelle session tant qu'un travail tourne : une écriture d'une
        # session terminée ne peut donc pas tomber dans la suivante.
        with self._lock:
            if not self._is_current(session):
                return
            self._job_running = True
        try:
            job()
        except Exception as exc:
            self._finish(session, self.FAILURE, _("Internal error during the update: {error}").format(error=exc))
        finally:
            with self._lock:
                self._job_running = False

    def _worker_loop(self, session: _OtaSession) -> None:
        while True:
            job = session.jobs.get()
            if job is None or session.closed.is_set():
                return
            self._run_job(session, job)

    def _step(self, session: _OtaSession, state: str, frame: bytes | None = None) -> None:
        """Change d'étape, relance son délai maximal et confie la trame au thread d'envoi."""
        with self._transaction():
            if not self._is_current(session):
                return
            self.state = state
            self._arm_watchdog(session, self._timeouts[state])
            if frame is not None:
                self._submit(session, lambda: self._safe_write(session, frame))

    def _arm_watchdog(self, session: _OtaSession, delay_s: float) -> None:
        with self._lock:
            if session.cancel_timer is not None:
                session.cancel_timer()
            session.timer_gen += 1
            gen = session.timer_gen
            session.deadline = self._clock() + delay_s
            session.cancel_timer = self._schedule(delay_s, lambda: self._on_watchdog(session, gen))

    def _on_watchdog(self, session: _OtaSession, gen: int) -> None:
        with self._transaction():
            if not self._is_current(session) or gen != session.timer_gen:
                return
            remaining = session.deadline - self._clock()
            if remaining > 0.001:  # des paquets sont partis entre-temps
                deadline = session.deadline
                self._arm_watchdog(session, remaining)
                session.deadline = deadline
                return
            state = self.state
            if state == self.VERIFYING:
                self._finish_unverified(session, _("The turntable did not report its version in time."))
            elif state == self.WAITING_REBOOT:
                self._finish(
                    session,
                    self.FAILURE,
                    _(
                        "Timed out: the whole firmware was sent, but the turntable neither confirmed nor restarted. "
                        "Wait a few minutes before turning it off, then check its version."
                    ),
                )
            else:
                self._finish(
                    session,
                    self.FAILURE,
                    _("Timed out: the turntable no longer responds (step {step}).").format(step=state),
                )

    def _safe_write(
        self, session: _OtaSession, frame: bytes, retries: int = 5, packet_end: int = 0
    ) -> bool:
        """Écrit une trame, avec de nouveaux essais ; packet_end est la fin des données d'un paquet d'image."""
        last_exc: Exception | None = None
        for attempt in range(retries):
            if attempt and session.closed.wait(self._retry_delay_s):
                return False
            with self._lock:
                if not self._is_current(session):
                    return False
                session.inflight_end = packet_end
            try:
                self._write_fn(frame)
                return True
            except Exception as exc:
                last_exc = exc
                with self._lock:
                    session.inflight_end = 0
        self._finish(session, self.FAILURE, _("Bluetooth LE write error: {error}").format(error=last_exc))
        return False

    def _progress(self, session: _OtaSession, done: int, text: str) -> None:
        with self._transaction():
            if self._is_current(session):
                total = len(session.data)
                self._outbox.append(
                    (session, lambda: self._on_progress(done, total, int(done * 100 / total), text))
                )

    def _finish(self, session: _OtaSession, outcome: str, message: str) -> bool:
        """Clôt la session ; seul le premier appel compte."""
        with self._transaction():
            if not self._is_current(session):
                return False
            session.closed.set()
            if session.cancel_timer is not None:
                session.cancel_timer()
            session.jobs.put(None)
            self._session = None
            self.state = self.IDLE
            self.last_outcome = outcome
            self._outbox.append((None, lambda: self._on_complete(outcome == self.SUCCESS, message)))
            return True

    # ---------------- Transfert ----------------

    # _begin_transfer, _handle_*, _enter_verification, _notify_verify et _check_installed_version
    # sont toujours appelées dans une transaction, avec la session courante.

    def _begin_transfer(self, session: _OtaSession) -> None:
        self._step(session, self.START)

        def job() -> None:
            # Mémorisé avant le premier octet : la platine ne doit jamais contenir une autre
            # image que celle de l'enregistrement.
            try:
                self._resume.save(session.record)
            except OSError as exc:
                self._finish(session, self.FAILURE, _("The transfer details could not be saved: {error}").format(error=exc))
                return
            self._safe_write(session, cmd_fw_update_start())

        self._submit(session, job)

    def _forget_image(self) -> None:
        try:
            self._resume.clear()
        except OSError:
            pass  # sans danger : cet enregistrement ne vaut que pour cette même image

    def _handle_window(self, session: _OtaSession, offset: int, window: int, first: bool) -> None:
        total = len(session.data)
        if first:
            limit = session.rbv if session.resuming else 0
            if offset > limit:
                self._finish(
                    session,
                    self.FAILURE,
                    _(
                        "Transfer refused: the turntable asks to start at byte {requested} instead of {expected}."
                    ).format(requested=offset, expected=limit),
                )
                return
            session.requested_end = session.issued_end = offset

        if window == 0 or offset == total:
            self._count_inflight(session)
        if window == 0 or (offset == total and session.issued_end >= total):
            if session.issued_end < total:
                self._finish(
                    session,
                    self.FAILURE,
                    _(
                        "The turntable stopped the transfer before the end ({sent} of {total} bytes)."
                    ).format(sent=session.issued_end, total=total),
                )
                return
            self._step(session, self.WAITING_REBOOT)
            self._progress(session, total, _("The turntable is checking the firmware and restarting…"))
            return

        # Sauter des octets laisserait un trou dans l'image ; redemander une partie est permis.
        end = offset + window
        if window > self.MAX_WINDOW_SIZE or offset > session.requested_end or end > total:
            self._finish(
                session,
                self.FAILURE,
                _(
                    "Inconsistent request from the turntable (bytes {start} to {end} of {total}): transfer stopped."
                ).format(start=offset, end=end, total=total),
            )
            return
        session.stalled_windows = 0 if first or end > session.requested_end else session.stalled_windows + 1
        if session.stalled_windows > self.MAX_STALLED_WINDOWS:
            self._finish(
                session,
                self.FAILURE,
                _("The turntable keeps asking for the same data: transfer stopped."),
            )
            return
        session.requested_end = max(session.requested_end, end)
        self._step(session, self.TRANSFERRING)
        self._submit(session, lambda: self._send_window(session, offset, end))

    @staticmethod
    def _count_inflight(session: _OtaSession) -> None:
        """La platine annonce la fin : elle a pu recevoir le dernier paquet avant le retour de l'écriture."""
        session.issued_end = max(session.issued_end, session.inflight_end)

    def _send_window(self, session: _OtaSession, offset: int, end: int) -> None:
        total = len(session.data)
        for idx, pos in enumerate(range(offset, end, session.chunk_size)):
            chunk_end = min(end, pos + session.chunk_size)
            with self._lock:
                if not self._is_current(session) or self.state != self.TRANSFERRING:
                    return
            frame = cmd_fw_update_packet(session.data[pos:chunk_end], idx & 0xFF)
            if not self._safe_write(session, frame, packet_end=chunk_end):
                return
            with self._lock:
                session.issued_end = max(session.issued_end, chunk_end)
                session.inflight_end = 0
                if self._is_current(session) and self.state == self.TRANSFERRING:
                    session.deadline = self._clock() + self._timeouts[self.TRANSFERRING]
        with self._transaction():
            if self.state == self.TRANSFERRING:
                self._progress(
                    session,
                    end,
                    _("Transferring… {percent}% ({done} / {total} KiB)").format(
                        percent=int(end * 100 / total), done=end // 1024, total=total // 1024
                    ),
                )

    def handle_event(self, ev: dict) -> bool:
        """Traite un événement de la platine ; renvoie True s'il ne concerne que l'OTA."""
        etype = ev.get("type")
        # Fonctions de l'interface : jamais appelées sous le verrou.
        mtu = self._get_mtu_fn() if etype == "fw_update_size" and self._session else None
        device = self._get_device_id_fn() if etype == "fw_short_version" and self._session else None
        with self._transaction():
            session = self._session
            if session is None:
                return False
            return self._dispatch_event(session, self.state, ev, mtu, device)

    def _dispatch_event(
        self, session: _OtaSession, state: str, ev: dict, mtu: int | None, device: str | None
    ) -> bool:
        etype = ev.get("type")
        if etype == "fw_update_size" and state == self.GET_SIZE:
            dev_size = int(ev.get("packet_size") or 0)
            if dev_size < self.MIN_CHUNK_SIZE:
                self._finish(
                    session,
                    self.FAILURE,
                    _("The turntable reported an invalid packet size ({size}).").format(size=dev_size),
                )
                return True
            # Une trame ajoute 20 octets aux données, et l'écriture ATT 3 de plus.
            session.chunk_size = min(dev_size, self.MAX_CHUNK_SIZE, max(self.MIN_CHUNK_SIZE, (mtu or 517) - 23))
            self._progress(session, 0, _("Checking whether a transfer can be resumed…"))
            self._step(session, self.GET_RBV, cmd_get_fw_rbv())
            return True

        if etype == "fw_rbv" and state == self.GET_RBV:
            session.rbv = int(ev.get("rbv") or 0)
            if session.rbv != 0:
                self._step(session, self.GET_CUR_VER, cmd_get_fw_cur_ver())
            else:
                self._step(session, self.SET_CUR_VER, cmd_set_fw_cur_ver(session.target_ver))
            return True

        if etype == "fw_cur_ver" and state == self.GET_CUR_VER:
            # L'application officielle ne compare que la version ; on exige aussi que la dernière
            # image envoyée à cette platine soit la même, au bit près.
            session.resuming = (
                parse_strict_version(str(ev.get("version") or "")) == session.target_ver
                and session.rbv <= len(session.data)
                and self._resume.matches(session.record)
            )
            if session.resuming:
                self._begin_transfer(session)
            else:
                self._step(session, self.SET_RBV, cmd_set_fw_rbv(0))
            return True

        if etype == "fw_rbv_ack" and state == self.SET_RBV:
            self._step(session, self.SET_CUR_VER, cmd_set_fw_cur_ver(session.target_ver))
            return True

        if etype == "fw_cur_ver_ack" and state == self.SET_CUR_VER:
            self._begin_transfer(session)
            return True

        first = etype == "fw_ota_start_resp" and state == self.START
        if first or (etype == "fw_ota_packet_resp" and state == self.TRANSFERRING):
            self._handle_window(session, int(ev.get("offset") or 0), int(ev.get("packet_size") or 0), first)
            return True

        if etype == "fw_ota_complete_notify":
            self._handle_complete_notify(session, state, ev)
            return True

        if etype == "fw_short_version" and state == self.VERIFYING:
            self._check_installed_version(session, str(ev.get("version") or ""), device)
            return False  # l'interface affiche aussi cette version

        # Les réponses OTA tardives ou en double ne sont pas pour le reste de l'interface.
        return str(etype).startswith("fw_ota_")

    def _handle_complete_notify(self, session: _OtaSession, state: str, ev: dict) -> None:
        if state not in (self.START, self.TRANSFERRING, self.WAITING_REBOOT, self.VERIFYING):
            return  # reste d'une session précédente
        if not ev.get("success"):
            self._forget_image()
            self._finish(
                session,
                self.FAILURE,
                _("The turntable reported an update error (code {code}).").format(code=ev.get("code")),
            )
        elif state == self.VERIFYING:
            session.device_confirmed = True
        else:
            self._count_inflight(session)
            if session.issued_end < len(session.data):
                self._finish(
                    session,
                    self.FAILURE,
                    _("The turntable reported the end of the update before receiving the whole firmware."),
                )
                return
            session.device_confirmed = True
            self._enter_verification(session)

    # ---------------- Vérification après redémarrage ----------------

    def _enter_verification(self, session: _OtaSession) -> None:
        self._forget_image()
        self._step(session, self.VERIFYING)
        self._progress(
            session,
            len(session.data),
            _("Transfer finished, to be verified: waiting for the turntable to restart…"),
        )
        self._notify_verify(session)

    def _notify_verify(self, session: _OtaSession) -> None:
        handler, link_lost = self._on_verify, session.link_lost
        if handler is None:
            self._finish_unverified(session, _("No reconnection is planned."))
        else:
            self._outbox.append((session, lambda: handler(link_lost)))

    def allow_version_check(self) -> None:
        """Accepte la version lue sans redémarrage constaté (la liaison n'est jamais tombée)."""
        with self._lock:
            if self.is_verifying and self._session is not None:
                self._session.accept_version = True

    def verification_unavailable(self, reason: str) -> None:
        """Appelé par l'interface quand la platine n'a pas pu être retrouvée ; `reason` est une phrase entière."""
        with self._transaction():
            if self.is_verifying and self._session is not None:
                self._finish_unverified(self._session, reason)

    def _finish_unverified(self, session: _OtaSession, reason: str) -> None:
        sentences = [_("The update could not be verified."), reason]
        if session.device_confirmed:
            sentences.append(_("The turntable confirmed that it received the update."))
        sentences.append(
            _("Reconnect the turntable and check that its version is {version}.").format(version=session.target_ver)
        )
        self._finish(session, self.UNVERIFIED, " ".join(sentences))

    def _check_installed_version(self, session: _OtaSession, raw_version: str, device: str | None) -> None:
        # Avant le redémarrage, la platine annonce encore l'ancienne version.
        if not (session.link_lost or session.accept_version):
            return
        expected_device = session.record["device"]
        if expected_device and device and device.lower() != expected_device.lower():
            self._finish_unverified(session, _("Another turntable answered."))
            return
        installed = parse_strict_version(raw_version)
        if installed is None:
            return
        if installed != session.target_ver:
            if session.link_lost:
                self._finish(
                    session,
                    self.FAILURE,
                    _(
                        "The update failed: the turntable reports version {installed} instead of {expected}."
                    ).format(installed=installed, expected=session.target_ver),
                )
            else:
                self._finish_unverified(
                    session,
                    _("The turntable has not restarted and still reports version {version}.").format(version=installed),
                )
            return
        if session.previous_ver is not None and session.previous_ver != installed:
            self._finish(
                session,
                self.SUCCESS,
                _("Update successful: version {version} installed.").format(version=installed),
            )
            return
        why = (
            _("This version was already installed before the update.")
            if session.previous_ver is not None
            else _("The version installed before the update is unknown.")
        )
        if session.device_confirmed:
            self._finish(
                session,
                self.SUCCESS,
                " ".join((
                    _("The turntable confirmed the update and is running version {version}.").format(version=installed),
                    _("Comparing versions cannot prove that the update succeeded."),
                    why,
                )),
            )
        else:
            self._finish(
                session,
                self.UNVERIFIED,
                " ".join((
                    _("The update could not be verified."),
                    _("The turntable reports version {version}.").format(version=installed),
                    why,
                )),
            )

    def handle_disconnect(self) -> bool:
        """Renvoie True si la perte de liaison est prise en charge par la mise à jour."""
        with self._transaction():
            session = self._session
            if session is None:
                return False
            already_lost = session.link_lost
            session.link_lost = True
            if self.state == self.VERIFYING:
                if already_lost:
                    return False  # la reconnexion elle-même a été coupée
                self._notify_verify(session)
            elif self.state == self.WAITING_REBOOT:
                self._enter_verification(session)
            else:
                self._finish(session, self.FAILURE, _("Bluetooth connection lost during the update."))
            return True
