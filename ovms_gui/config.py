"""Réglages persistants (~/.config/ovms-gui/settings.json)."""

from __future__ import annotations

import json
import os
import shutil
from pathlib import Path

from . import APP_NAME


def _xdg(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default)


CONFIG_DIR = _xdg("XDG_CONFIG_HOME", ".config") / APP_NAME
DATA_DIR = _xdg("XDG_DATA_HOME", ".local/share") / APP_NAME
SETTINGS_FILE = CONFIG_DIR / "settings.json"
AUTOSTART_FILE = _xdg("XDG_CONFIG_HOME", ".config") / "autostart" / f"{APP_NAME}.desktop"

DEFAULTS: dict = {
    "ovms_bin": "",                      # vide = détection automatique
    "model_repo": str(DATA_DIR / "models"),
    "rest_port": 8000,
    "expose_network": False,             # False = 127.0.0.1, True = 0.0.0.0
    "default_device": "",                # vide = détection automatique par OVMS
    "log_level": "INFO",
    "idle_unload_seconds": 300,          # 0 = jamais ; comme le keep-alive d'Ollama
    "use_cache": True,                   # --cache_dir : rechargements rapides
    "start_server_on_launch": True,
    "hf_token": "",
    "hf_endpoint": "",
    "extra_args": "",
    "system_prompt": "",
}


class Settings:
    def __init__(self) -> None:
        self.data = dict(DEFAULTS)
        self.load()

    def load(self) -> None:
        try:
            stored = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
            self.data.update({k: v for k, v in stored.items() if k in DEFAULTS})
        except (OSError, ValueError):
            pass

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.data, indent=2, ensure_ascii=False), encoding="utf-8")
        os.chmod(tmp, 0o600)  # peut contenir un jeton Hugging Face
        tmp.replace(SETTINGS_FILE)

    def __getitem__(self, key: str):
        return self.data[key]

    def __setitem__(self, key: str, value) -> None:
        self.data[key] = value

    # --- valeurs dérivées -------------------------------------------------
    @property
    def repo(self) -> Path:
        return Path(self.data["model_repo"]).expanduser()

    @property
    def config_json(self) -> Path:
        return self.repo / "config.json"

    @property
    def bind_address(self) -> str:
        return "0.0.0.0" if self.data["expose_network"] else "127.0.0.1"

    @property
    def base_url(self) -> str:
        return f"http://127.0.0.1:{int(self.data['rest_port'])}"

    def find_ovms(self) -> str | None:
        """Chemin de l'exécutable ovms, ou None s'il est introuvable."""
        candidates = [
            self.data["ovms_bin"],
            shutil.which("ovms") or "",
            str(DATA_DIR / "ovms" / "bin" / "ovms"),
            str(Path.home() / "ovms" / "bin" / "ovms"),
            str(Path.home() / "intel" / "ovms" / "bin" / "ovms"),
            "/opt/ovms/bin/ovms",
        ]
        for c in candidates:
            if c:
                p = Path(c).expanduser()
                if p.is_file() and os.access(p, os.X_OK):
                    return str(p)
        return None


# --- lancement à l'ouverture de session ---------------------------------------
def autostart_enabled() -> bool:
    return AUTOSTART_FILE.exists()


def set_autostart(enabled: bool, command: str) -> None:
    if not enabled:
        AUTOSTART_FILE.unlink(missing_ok=True)
        return
    AUTOSTART_FILE.parent.mkdir(parents=True, exist_ok=True)
    AUTOSTART_FILE.write_text(
        "[Desktop Entry]\nType=Application\nName=OVMS GUI\n"
        f"Exec={command} --hidden\nIcon=ovms-gui\nX-GNOME-Autostart-enabled=true\n",
        encoding="utf-8",
    )
