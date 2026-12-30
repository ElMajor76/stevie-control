"""Configuration persistante et profils EQ (stdlib uniquement, sans PyGObject)."""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path, PurePosixPath
import shutil
import sys
import tempfile
import time
import uuid

from .i18n import AUTO, LANGUAGES, N_, _

APP_DIR_NAME = "philips-stevie"


def user_dirs(
    platform: str = sys.platform, environ: Mapping[str, str] = os.environ, home: Path | None = None
) -> tuple[Path, Path]:
    """Dossiers (configuration, données locales) de l'application pour ce système."""
    home = home or Path.home()
    if platform == "win32":
        roaming = Path(environ.get("APPDATA") or home / "AppData" / "Roaming")
        local = Path(environ.get("LOCALAPPDATA") or home / "AppData" / "Local")
        return roaming / APP_DIR_NAME, local / APP_DIR_NAME

    def xdg(name: str, default: Path) -> Path:
        value = environ.get(name) or ""
        # La norme XDG demande d'ignorer un chemin relatif ; Flatpak fournit toujours les siens.
        usable = value and (environ.get("FLATPAK_ID") or PurePosixPath(value).is_absolute())
        return (Path(value) if usable else default) / APP_DIR_NAME

    return xdg("XDG_CONFIG_HOME", home / ".config"), xdg("XDG_DATA_HOME", home / ".local" / "share")


CONFIG_DIR, DATA_DIR = user_dirs()
CONFIG_PATH = CONFIG_DIR / "config.json"
# Premier emplacement de l'application sous Linux, où XDG_CONFIG_HOME était ignoré.
OLD_CONFIG_DIR = Path.home() / ".config" / APP_DIR_NAME
DEVICE_ID_PREFIX = "pc-windows" if sys.platform == "win32" else "pc-linux"
REPLACE_ATTEMPTS = 5

# Les clés sont enregistrées dans les configurations existantes : ne pas les changer.
DEFAULT_EQ_PRESETS: dict[str, dict] = {
    "Plat (0 dB)": {"bands": [0, 0, 0, 0, 0, 0, 0], "bass": 0, "treble": 0},
    "Vinyle": {"bands": [1, 1, 0, 0, 1, 2, 1], "bass": 1, "treble": 1},
    "Écoute de nuit": {"bands": [-2, -1, 1, 2, 1, 0, -1], "bass": -2, "treble": -1},
    "Rock": {"bands": [3, 2, 0, -1, 1, 2, 3], "bass": 2, "treble": 2},
    "Jazz / Acoustique": {"bands": [1, 2, 1, 0, 1, 2, 2], "bass": 1, "treble": 1},
}

# Nom affiché de ces profils, à traduire.
DEFAULT_EQ_PRESET_LABELS: dict[str, str] = {
    # TRANSLATORS: equalizer preset with no correction
    "Plat (0 dB)": N_("Flat (0 dB)"),
    # TRANSLATORS: equalizer preset for listening to vinyl records
    "Vinyle": N_("Vinyl"),
    "Écoute de nuit": N_("Night listening"),
    "Rock": N_("Rock"),
    "Jazz / Acoustique": N_("Jazz / Acoustic"),
}


def _path_to_read(path: Path) -> Path:
    """Ce fichier, ou celui de l'ancien emplacement si XDG_CONFIG_HOME désigne un dossier encore vide."""
    if sys.platform != "win32" and not os.environ.get("FLATPAK_ID") and path == CONFIG_DIR / "config.json":
        old = OLD_CONFIG_DIR / "config.json"
        if old != path and not path.exists() and old.exists():
            return old
    return path


def _valid_language(value: object) -> str:
    return value if isinstance(value, str) and value in LANGUAGES else AUTO


def saved_language(path: Path | None = None) -> str:
    """Langue choisie, lue sans créer ni modifier la configuration (pour l'aide de la CLI, par exemple)."""
    try:
        text = _path_to_read(path or CONFIG_PATH).read_text(encoding="utf-8-sig")
        return _valid_language(json.loads(text).get("language"))
    except (OSError, ValueError, AttributeError):
        return AUTO


def _replace(source: Path, target: Path) -> None:
    """os.replace, réessayé sous Windows si un autre programme lit le fichier à cet instant."""
    for attempt in range(1, REPLACE_ATTEMPTS + 1):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if sys.platform != "win32" or attempt == REPLACE_ATTEMPTS:
                raise
            time.sleep(0.05)


def _level(value: object) -> int:
    """Réglage en dB d'un profil, ramené entre -5 et +5 ; 0 s'il est illisible."""
    try:
        return max(-5, min(5, int(value)))
    except (TypeError, ValueError, OverflowError):
        return 0


def _seven_bands(values: object) -> list[int]:
    bands = [_level(v) for v in values[:7]] if isinstance(values, (list, tuple)) else []
    return bands + [0] * (7 - len(bands))


class ConfigStore:
    """Persists device_id, last connected turntable, compact mode & custom EQ presets."""

    def __init__(self, path: Path | None = None) -> None:
        self.path = path or CONFIG_PATH
        self._damaged = False  # contenu illisible, à mettre de côté avant d'écrire par-dessus
        self._saved = True
        source = _path_to_read(self.path)
        self.data: dict = self._load(source)
        dirty = source != self.path
        if not isinstance(self.data.get("device_id"), str) or not self.data["device_id"]:
            self.data["device_id"] = f"{DEVICE_ID_PREFIX}-{uuid.uuid4().hex[:12]}"
            dirty = True
        if not isinstance(self.data.get("eq_presets"), dict):
            self.data["eq_presets"] = {
                name: {"bands": list(val["bands"]), "bass": int(val["bass"]), "treble": int(val["treble"])}
                for name, val in DEFAULT_EQ_PRESETS.items()
            }
            dirty = True
        if dirty:
            self.save()

    def _load(self, source: Path) -> dict:
        if source.exists():
            content = b"?"
            try:
                content = source.read_bytes()
                # « utf-8-sig » accepte aussi la marque que certains éditeurs Windows ajoutent.
                loaded = json.loads(content.decode("utf-8-sig"))
                if isinstance(loaded, dict):
                    return loaded
            except (OSError, ValueError):
                pass
            # Un fichier vide, ou rempli de zéros par une coupure, ne vaut pas une sauvegarde.
            self._damaged = source == self.path and bool(content.strip(b"\xef\xbb\xbf\0 \t\r\n"))
        return {}

    def _keep_damaged_file(self, target: Path) -> None:
        """Garde le fichier illisible sous « config.json.bak »."""
        backup = target.with_name(target.name + ".bak")
        try:
            shutil.copy2(target, backup)
        except FileNotFoundError:
            pass  # supprimé entre-temps
        except OSError:  # lecture interdite, par exemple : le déplacer suffit
            os.replace(target, backup)
        self._damaged = False

    def save(self) -> None:
        """Écrit la configuration de façon atomique : une coupure ne laisse jamais un fichier tronqué."""
        self._saved = False
        text = json.dumps(self.data, indent=2, ensure_ascii=False) + "\n"
        target = Path(os.path.realpath(self.path))  # conserve un éventuel lien symbolique
        target.parent.mkdir(parents=True, exist_ok=True)
        if self._damaged:
            self._keep_damaged_file(target)
        fd, name = tempfile.mkstemp(prefix=f".{target.name}.", suffix=".tmp", dir=target.parent)
        tmp = Path(name)
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(text)
                fh.flush()
                os.fsync(fh.fileno())
            if target.exists():
                shutil.copymode(target, tmp)
            _replace(tmp, target)
            self._saved = True
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    def _set(self, key: str, value: object) -> None:
        """Enregistre une valeur, sans réécrire le fichier si elle s'y trouve déjà."""
        if self._saved and self.data.get(key) == value:
            return
        self.data[key] = value
        self.save()

    @property
    def device_id(self) -> str:
        return str(self.data["device_id"])

    @property
    def last_mac(self) -> str | None:
        val = self.data.get("last_mac")
        return str(val) if val else None

    @last_mac.setter
    def last_mac(self, value: str | None) -> None:
        self._set("last_mac", value)

    @property
    def last_name(self) -> str | None:
        val = self.data.get("last_name")
        return str(val) if val else None

    @last_name.setter
    def last_name(self, value: str | None) -> None:
        self._set("last_name", value)

    @property
    def compact_mode(self) -> bool:
        return bool(self.data.get("compact_mode", False))

    @compact_mode.setter
    def compact_mode(self, value: bool) -> None:
        self.data["compact_mode"] = bool(value)
        self.save()

    @property
    def language(self) -> str:
        """Code de `i18n.LANGUAGES`, ou « auto » pour suivre le système."""
        return _valid_language(self.data.get("language"))

    @language.setter
    def language(self, value: str) -> None:
        self.data["language"] = _valid_language(value)
        self.save()

    def get_eq_presets(self) -> dict[str, dict]:
        raw = self.data.get("eq_presets", {})
        if not isinstance(raw, dict):
            return {}
        return {
            str(name): {
                "bands": _seven_bands(val.get("bands")),
                "bass": _level(val.get("bass", 0)),
                "treble": _level(val.get("treble", 0)),
            }
            for name, val in raw.items()
            if isinstance(val, dict)
        }

    def preset_label(self, name: str) -> str:
        """Nom à afficher : traduit pour un profil fourni, tel quel pour un profil de l'utilisateur."""
        label = _(DEFAULT_EQ_PRESET_LABELS.get(name, ""))
        # Un profil de l'utilisateur porte déjà ce nom : garder les deux distincts.
        return name if not label or label in self.data.get("eq_presets", {}) else label

    def preset_key(self, label: str) -> str:
        """Clé enregistrée du profil affiché sous ce nom, ou le nom lui-même s'il est nouveau."""
        clean = label.strip()
        return next((key for key in self.get_eq_presets() if self.preset_label(key) == clean), clean)

    def save_eq_preset(self, name: str, bands: list[int], bass: int, treble: int) -> str:
        """Enregistre un profil et renvoie sa clé ; un nom déjà affiché remplace le profil correspondant."""
        clean = self.preset_key(name)
        if not clean:
            raise ValueError(_("The preset name cannot be empty."))
        presets = self.data.setdefault("eq_presets", {})
        presets[clean] = {
            "bands": _seven_bands(bands),
            "bass": _level(bass),
            "treble": _level(treble),
        }
        self.save()
        return clean

    def delete_eq_preset(self, name: str) -> bool:
        presets = self.data.get("eq_presets")
        if isinstance(presets, dict) and name in presets:
            del presets[name]
            self.save()
            return True
        return False
