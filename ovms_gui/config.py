"""Réglages persistants (~/.config/ovms-gui/settings.json)."""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

from . import APP_NAME


def _xdg(var: str, default: str) -> Path:
    return Path(os.environ.get(var) or Path.home() / default)


CONFIG_DIR = _xdg("XDG_CONFIG_HOME", ".config") / APP_NAME
DATA_DIR = _xdg("XDG_DATA_HOME", ".local/share") / APP_NAME
SETTINGS_FILE = CONFIG_DIR / "settings.json"
AUTOSTART_FILE = _xdg("XDG_CONFIG_HOME", ".config") / "autostart" / f"{APP_NAME}.desktop"

DEFAULTS: dict = {
    # Moteur : « system » (l'ovms du PATH), « custom » (ovms_bin) ou l'identifiant d'un
    # moteur installé par ovms-gui (engines.py). Jamais de repli de l'un sur l'autre.
    "engine": "system",
    "previous_engine": "",
    "ovms_bin": "",                      # utilisé seulement si engine == "custom"
    "model_repo": str(DATA_DIR / "models"),
    "rest_port": 8000,
    "expose_network": False,             # False = 127.0.0.1, True = 0.0.0.0
    "default_device": "",                # vide = choix d'OVMS
    "gpu_budget_gib": 0,                 # mémoire GPU pour les modèles ; 0 = limite TTM (fit.py)
    "log_level": "INFO",
    "idle_unload_seconds": 300,          # 0 = jamais ; comme le keep-alive d'Ollama
    "use_cache": True,                   # --cache_dir : rechargements rapides
    "start_server_on_launch": True,
    "hf_token": "",
    "hf_endpoint": "",
    "extra_args": "",
    "system_prompt": "",
    "temperature": 0.7,                # température d'échantillonnage, si temperature_set
    "temperature_set": False,          # False = défaut du serveur (rien n'est envoyé)
    "max_tokens": 0,                   # jetons max par réponse ; 0 = défaut du serveur
    "theme": "system",                   # system (comme le bureau) / light / dark
    "metrics": True,                     # /metrics d'OVMS, lu par le moniteur
}

# Réglages lus par le processus serveur : les changer demande un redémarrage.
SERVER_KEYS = ("engine", "ovms_bin", "model_repo", "rest_port", "expose_network",
               "idle_unload_seconds", "use_cache", "log_level", "extra_args", "metrics")


class Settings:
    def __init__(self) -> None:
        self.data = dict(DEFAULTS)
        self.load()

    def load(self) -> None:
        try:
            stored = json.loads(SETTINGS_FILE.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if not isinstance(stored, dict):
            return
        self.data.update({k: v for k, v in stored.items() if k in DEFAULTS})
        if "engine" not in stored:
            # Réglages d'avant les moteurs : un chemin choisi à la main reste choisi.
            bin_ = str(stored.get("ovms_bin") or "")
            self.data["engine"] = "custom" if bin_ and bin_ != "/run/current-system/sw/bin/ovms" else "system"

    def save(self) -> None:
        CONFIG_DIR.mkdir(parents=True, exist_ok=True)
        tmp = SETTINGS_FILE.with_suffix(".tmp")
        # 0600 dès la création : le fichier peut contenir un jeton Hugging Face.
        fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump(self.data, f, indent=2, ensure_ascii=False)
        os.chmod(tmp, 0o600)  # un .tmp laissé par une version précédente garde ses droits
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

    @property
    def api_url(self) -> str:
        return self.base_url + "/v3"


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


def launch_command() -> str:
    """Commande à inscrire dans le fichier de démarrage automatique.

    Un chemin stable d'abord : un Python du magasin Nix (nix-shell) peut être effacé par
    le ramasse-miettes."""
    for stable in (Path("/run/current-system/sw/bin/ovms-gui"), Path.home() / ".local/bin/ovms-gui"):
        if stable.is_file():
            return str(stable)
    script = Path(sys.executable).parent / "ovms-gui"      # lanceur créé par pip dans le venv
    if script.is_file():
        return str(script)
    return f"{sys.executable} -m ovms_gui"
