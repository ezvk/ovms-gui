"""Moteurs OVMS côte à côte : construits par Nix, vérifiés, choisis explicitement.

Pas de Qt ici : logique pure, testable seule.

- OVMS publie des releases (GitHub) et des builds hebdomadaires (« weekly »), pas de nightly.
  Les nightlies d'OpenVINO ne contiennent que le runtime : les greffer sous un OVMS, qui
  embarque son OpenVINO, GenAI et ses greffons GPU/NPU compilés ensemble, est exclu.
- Un moteur téléchargé ne tourne pas tel quel sous NixOS (chargeur level-zero, pilotes,
  jinja2) : il est construit par la recette du système (horde), exportée dans
  /etc/ovms-gui/engine.nix. Sans ce fichier, l'installation est désactivée.
- Les pilotes GPU/NPU et le chargeur level-zero appartiennent au système : jamais touchés ici.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import socket
import time
from dataclasses import asdict, dataclass, field
from pathlib import Path

from .config import DATA_DIR

ENGINES_DIR = DATA_DIR / "engines"
BUILDER = Path(os.environ.get("OVMS_GUI_ENGINE_BUILDER", "/etc/ovms-gui/engine.nix"))
PACKAGE = "ovms_ubuntu26.tar.gz"
SYSTEM, CUSTOM = "system", "custom"
MAX_INSTALLED = 3

STORAGE = "https://storage.openvinotoolkit.org"
FILETREE_URL = f"{STORAGE}/filetree.json"
WEEKLY_BASE = f"{STORAGE}/repositories/openvino_model_server/packages/weekly/"
RELEASES_API = "https://api.github.com/repos/openvinotoolkit/model_server/releases?per_page=10"
RELEASE_BASE = "https://github.com/openvinotoolkit/model_server/releases/download/"

_WEEKLY = re.compile(r"\d{4}\.\d+\.\d+\.[0-9a-f]{7,40}")
_RELEASE = re.compile(r"v\d{4}\.\d+(?:\.\d+)?")
# « Available devices for Open VINO: CPU, GPU, NPU » (modelmanager.cpp, OVMS 2026.5)
_DEVICES = re.compile(r"Available devices\b[^:]*:\s*(.*)")


@dataclass
class Build:
    """Une version publiée, installable."""
    channel: str          # "release" | "weekly"
    name: str             # "v2026.5.1" | "2027.0.0.497e7953c"
    date: str = ""

    @property
    def url(self) -> str:
        if self.channel == "release":
            return f"{RELEASE_BASE}{self.name}/{PACKAGE}"
        return f"{WEEKLY_BASE}{self.name}/{PACKAGE}"

    @property
    def sha256_url(self) -> str:
        return self.url + ".sha256"

    @property
    def changelog_url(self) -> str:
        if self.channel == "release":
            return f"https://github.com/openvinotoolkit/model_server/releases/tag/{self.name}"
        return f"{WEEKLY_BASE}{self.name}/changelog.txt"

    @property
    def version(self) -> str:
        """Version numérique (« 2026.5.1 », « 2027.0.0 »), pour comparer avec le moteur en service."""
        n = self.name.removeprefix("v")
        return ".".join(n.split(".")[:3]) if self.channel == "weekly" else n


@dataclass
class Engine:
    """Un moteur installé : lien ENGINES_DIR/<id> vers le magasin Nix + métadonnées."""
    id: str
    channel: str
    build: str
    url: str
    sha256: str
    version: str = ""                       # première ligne de « ovms --version »
    devices: list[str] = field(default_factory=list)
    installed: str = ""

    @property
    def binary(self) -> Path:
        return ENGINES_DIR / self.id / "bin" / "ovms"

    @property
    def label(self) -> str:
        kind = "Release" if self.channel == "release" else "Weekly"
        return f"{kind} {self.build}"


# --------------------------------------------------------------------- analyse
def parse_sha256(text: str) -> str:
    """Empreinte d'un fichier .sha256 (« <hex>  <fichier> » ou « <hex> »)."""
    tok = (text.split() or [""])[0].lower()
    if not re.fullmatch(r"[0-9a-f]{64}", tok):
        raise ValueError("fichier .sha256 illisible")
    return tok


def parse_devices(line: str) -> set[str] | None:
    """Périphériques annoncés par OVMS au démarrage ; None si la ligne n'est pas celle-là."""
    m = _DEVICES.search(line)
    if not m:
        return None
    return {d.split(".")[0].upper() for d in re.split(r"[,\s]+", m.group(1).strip()) if d}


def weekly_builds(filetree: dict, limit: int = 6) -> list[Build]:
    """Builds hebdomadaires qui publient l'archive Ubuntu 26.04 et son .sha256, récentes d'abord."""
    def find(node: dict, path: tuple[str, ...]) -> dict | None:
        if not path:
            return node
        for child in node.get("children") or []:
            if child.get("name") == path[0]:
                return find(child, path[1:])
        return None

    root = None
    for prefix in (("production",), ()):
        root = find(filetree, prefix + ("repositories", "openvino_model_server", "packages", "weekly"))
        if root:
            break
    out = []
    for d in (root or {}).get("children") or []:
        files = {f.get("name") for f in d.get("children") or []}
        if _WEEKLY.fullmatch(d.get("name", "")) and {PACKAGE, PACKAGE + ".sha256"} <= files:
            out.append(Build("weekly", d["name"], d.get("last modified", "")[:10]))
    out.sort(key=lambda b: b.date, reverse=True)
    return out[:limit]


def releases(api: list, limit: int = 4) -> list[Build]:
    """Releases GitHub (hors préversions) qui publient l'archive Ubuntu 26.04 et son .sha256."""
    out = []
    for r in api if isinstance(api, list) else []:
        names = {a.get("name") for a in r.get("assets") or []}
        tag = r.get("tag_name", "")
        if (not r.get("prerelease") and not r.get("draft") and _RELEASE.fullmatch(tag)
                and {PACKAGE, PACKAGE + ".sha256"} <= names):
            out.append(Build("release", tag, (r.get("published_at") or "")[:10]))
    return out[:limit]


def build_from_text(text: str) -> Build:
    """« v2026.5.1 » ou « 2027.0.0.497e7953c » saisi à la main."""
    text = text.strip()
    if _RELEASE.fullmatch(text):
        return Build("release", text)
    if _WEEKLY.fullmatch(text):
        return Build("weekly", text)
    raise ValueError("Version inconnue : « v2026.5.1 » (release) ou « 2027.0.0.497e7953c » (weekly).")


# ------------------------------------------------------------------- moteurs
def engine_id(sha256: str) -> str:
    """Identifiant adressé par le contenu : deux téléchargements identiques = un seul moteur."""
    return sha256[:12]


def major(version: str) -> int:
    """Premier composant numérique d'une version (0 si illisible) : compare les millésimes
    sans piège de comparaison de chaînes (« 2027 » > « 2026 » marche, mais pas « 9 » > « 10 »)."""
    try:
        return int(version.strip().split(".")[0])
    except (ValueError, IndexError):
        return 0


def builder_available() -> bool:
    return BUILDER.is_file() and shutil.which("nix-build") is not None


def nix_build_args(build: Build, sha256: str) -> list[str]:
    return [str(BUILDER), "--argstr", "version", build.version, "--argstr", "url", build.url,
            "--argstr", "sha256", sha256, "--out-link", str(ENGINES_DIR / engine_id(sha256))]


def installed() -> list[Engine]:
    out = []
    for meta in sorted(ENGINES_DIR.glob("*.json")):
        try:
            e = Engine(**json.loads(meta.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            continue
        if e.binary.is_file():
            out.append(e)
    return out


def get(eid: str) -> Engine | None:
    return next((e for e in installed() if e.id == eid), None)


def register(e: Engine) -> None:
    ENGINES_DIR.mkdir(parents=True, exist_ok=True)
    e.installed = e.installed or time.strftime("%Y-%m-%d")
    (ENGINES_DIR / f"{e.id}.json").write_text(json.dumps(asdict(e), indent=2), encoding="utf-8")


def remove(eid: str) -> None:
    """Retire le lien (racine du ramasse-miettes Nix) et les métadonnées. Le magasin est
    libéré au prochain nix-collect-garbage ; les modèles et le cache ne sont pas touchés."""
    if not re.fullmatch(r"[0-9a-f]{12}", eid):
        raise ValueError(eid)
    (ENGINES_DIR / eid).unlink(missing_ok=True)
    (ENGINES_DIR / f"{eid}.json").unlink(missing_ok=True)


def resolve(choice: str, custom: str = "") -> str | None:
    """Exécutable du moteur choisi, ou None. Jamais de repli sur un autre moteur."""
    if choice == SYSTEM:
        return shutil.which("ovms")
    if choice == CUSTOM:
        p = Path(custom).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    e = get(choice)
    return str(e.binary) if e else None


def describe(choice: str, custom: str = "") -> str:
    if choice == SYSTEM:
        return "OVMS du système"
    if choice == CUSTOM:
        return f"Exécutable choisi : {custom or '(aucun)'}"
    e = get(choice)
    return e.label if e else f"Moteur {choice} (absent)"


def cache_dir(choice: str) -> Path:
    """Un cache de compilation par moteur : jamais de blobs GPU/NPU d'un autre OpenVINO.
    Celui du système reste à son ancienne place (pas de recompilation après la mise à jour)."""
    if choice == SYSTEM:
        return DATA_DIR / "cache"
    return DATA_DIR / "cache-engines" / (choice or CUSTOM)


def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]
