"""Configuration persistante et profils EQ (stdlib uniquement, sans PyGObject)."""

from __future__ import annotations

from collections.abc import Mapping
import json
import os
from pathlib import Path
import shutil
import sys
import threading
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
    if environ.get("FLATPAK_ID"):  # seuls ces dossiers sont conservés entre deux lancements
        config = Path(environ.get("XDG_CONFIG_HOME") or home / ".config")
        data = Path(environ.get("XDG_DATA_HOME") or home / ".local" / "share")
        return config / APP_DIR_NAME, data / APP_DIR_NAME
    return home / ".config" / APP_DIR_NAME, home / ".local" / "share" / APP_DIR_NAME


CONFIG_DIR, DATA_DIR = user_dirs()
CONFIG_PATH = CONFIG_DIR / "config.json"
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


def _valid_language(value: object) -> str:
    return value if isinstance(value, str) and value in LANGUAGES else AUTO


def saved_language(path: Path | None = None) -> str:
    """Langue choisie, lue sans créer ni modifier la configuration (pour l'aide de la CLI, par exemple)."""
    try:
        return _valid_language(json.loads((path or CONFIG_PATH).read_text(encoding="utf-8-sig")).get("language"))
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


class ConfigStore:
    """Persists device_id, last connected turntable, compact mode & custom EQ presets."""

    def __init__(self, path: Path = CONFIG_PATH) -> None:
        self.path = path
        self.data: dict = self._load()
        dirty = False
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

    def _load(self) -> dict:
        if self.path.exists():
            try:
                # « utf-8-sig » accepte aussi la marque que certains éditeurs Windows ajoutent.
                loaded = json.loads(self.path.read_text(encoding="utf-8-sig"))
                if isinstance(loaded, dict):
                    return loaded
            except (OSError, ValueError):
                pass
        return {}

    def save(self) -> None:
        """Écrit la configuration de façon atomique : une coupure ne laisse jamais un fichier tronqué."""
        text = json.dumps(self.data, indent=2, ensure_ascii=False) + "\n"
        self.path.parent.mkdir(parents=True, exist_ok=True)
        target = Path(os.path.realpath(self.path))  # conserve un éventuel lien symbolique
        tmp = target.with_name(f".{target.name}.{os.getpid()}-{threading.get_ident()}.tmp")
        try:
            tmp.write_text(text, encoding="utf-8")
            if target.exists():
                shutil.copymode(target, tmp)
            _replace(tmp, target)
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise

    @property
    def device_id(self) -> str:
        return str(self.data["device_id"])

    @property
    def last_mac(self) -> str | None:
        val = self.data.get("last_mac")
        return str(val) if val else None

    @last_mac.setter
    def last_mac(self, value: str | None) -> None:
        self.data["last_mac"] = value
        self.save()

    @property
    def last_name(self) -> str | None:
        val = self.data.get("last_name")
        return str(val) if val else None

    @last_name.setter
    def last_name(self, value: str | None) -> None:
        self.data["last_name"] = value
        self.save()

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
                "bands": [int(x) for x in list(val.get("bands", [0] * 7))[:7]],
                "bass": int(val.get("bass", 0)),
                "treble": int(val.get("treble", 0)),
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
            "bands": [max(-5, min(5, int(b))) for b in bands[:7]],
            "bass": max(-5, min(5, int(bass))),
            "treble": max(-5, min(5, int(treble))),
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
