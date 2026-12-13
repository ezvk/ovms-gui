"""Pilotage d'OVMS : processus serveur, dépôt de modèles, téléchargements."""

from __future__ import annotations

import json
import logging
import logging.handlers
import os
import re
import shlex
import shutil
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from . import engines, sampler
from .config import DATA_DIR, Settings

STOPPED, STARTING, RUNNING, EXTERNAL, ERROR = "stopped", "starting", "running", "external", "error"

STATE_LABELS = {
    STOPPED: "Arrêté",
    STARTING: "Démarrage…",
    RUNNING: "En marche",
    EXTERNAL: "Serveur externe",
    ERROR: "Erreur",
}
STATE_HINTS = {
    EXTERNAL: "Un serveur lancé hors de l'application répond sur ce port ; il n'est pas géré ici.",
}

# Statut de fin d'un téléchargement
PULL_OK, PULL_CANCELLED, PULL_FAILED = "ok", "cancelled", "failed"

TASKS = {
    "HttpLLMCalculator": "text_generation",
    "EmbeddingsCalculator": "embeddings",
    "RerankCalculator": "rerank",
    "ImageGenCalculator": "image_generation",
    "S2tCalculator": "speech2text",
    "T2sCalculator": "text2speech",
}
TASK_LABELS = {
    "text_generation": "Texte",
    "embeddings": "Embeddings",
    "rerank": "Reclassement",
    "image_generation": "Image",
    "speech2text": "Transcription",
    "text2speech": "Synthèse vocale",
    "": "?",
}
DEVICES = [("Automatique", ""), ("CPU", "CPU"), ("GPU", "GPU"), ("NPU", "NPU")]

# Sondage de /v3/models selon l'état : vite pendant un démarrage, rarement à l'arrêt.
POLL_MS = {STARTING: 1000, RUNNING: 3000, EXTERNAL: 3000, STOPPED: 10000, ERROR: 10000}
HEALTH_MISSES = 3      # échecs de suite avant de quitter RUNNING (un chargement NPU peut tarder)


@dataclass
class LocalModel:
    name: str
    path: Path
    task: str = ""
    device: str = ""
    enabled: bool = False
    served: bool = False
    size: int = 0
    linked: bool = False        # importé : liens vers un dossier existant, pas une copie
    gguf: str = ""              # fichier .gguf servi directement ("" sinon)
    gguf_reader: str = ""       # GGUF_READER du graphe ("" = LEGACY, le défaut de GenAI)


def parse_graph(text: str) -> tuple[str, str]:
    """(tâche, périphérique) d'un graph.pbtxt d'OVMS."""
    task = next((t for calc, t in TASKS.items() if calc in text), "")
    m = re.search(r'(?:target_)?device:\s*"([^"]*)"', text)
    return task, (m.group(1) if m else "")


def graph_gguf(text: str) -> str:
    """Le fichier .gguf servi directement par un graphe ("" si ce n'est pas un GGUF)."""
    m = re.search(r'models_path:\s*"(?:\./)?([^"]*\.gguf)"', text)
    return m.group(1) if m else ""


def graph_gguf_reader(path: Path) -> str:
    """GGUF_READER du plugin_config d'un graphe ("" = lecteur par défaut, LEGACY)."""
    try:
        text = (path / "graph.pbtxt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r"plugin_config:\s*'([^']*)'", text)
    try:
        value = json.loads(m.group(1)).get("GGUF_READER", "") if m else ""
    except (ValueError, AttributeError):
        return ""
    return value if isinstance(value, str) else ""


def read_graph(path: Path) -> tuple[str, str]:
    try:
        return parse_graph((path / "graph.pbtxt").read_text(encoding="utf-8", errors="replace"))
    except OSError:
        return "", ""


def is_model_dir(path: Path) -> bool:
    """Vrai si le dossier contient un modèle OpenVINO (fichiers IR openvino_*.xml)."""
    try:
        return any(path.glob("openvino_*.xml"))
    except OSError:
        return False


def find_model_dirs(root: Path, max_depth: int = 3) -> list[Path]:
    """Dossiers de modèles sous root (root compris), sans descendre dans un modèle trouvé."""
    found: list[Path] = []

    def walk(d: Path, depth: int) -> None:
        if is_model_dir(d):
            found.append(d)
            return
        if depth >= max_depth:
            return
        try:
            subdirs = sorted(p for p in d.iterdir() if p.is_dir() and not p.name.startswith("."))
        except OSError:
            return
        for p in subdirs:
            walk(p, depth + 1)

    walk(root, 0)
    return found


def guess_task(path: Path) -> str:
    """Tâche OVMS probable d'un dossier de modèle : graph.pbtxt, sinon fichiers et config.json."""
    task, _ = read_graph(path)
    if task:
        return task
    if (path / "openvino_encoder_model.xml").exists() and (path / "openvino_decoder_model.xml").exists():
        return "speech2text"
    try:
        cfg = json.loads((path / "config.json").read_text(encoding="utf-8"))
        archs = cfg.get("architectures") or []
    except (OSError, ValueError, AttributeError):
        archs = []
    generative = ("ForCausalLM", "ForConditionalGeneration", "LMHeadModel")
    if (path / "openvino_model.xml").exists() and archs and not any(
            a.endswith(generative) for a in archs):
        if any(a.endswith("ForSequenceClassification") for a in archs):
            return "rerank"
        return "embeddings"
    return "text_generation"


def graph_device(path: Path) -> str:
    return read_graph(path)[1]


# Champs d'un graph.pbtxt que --configure réécrit de lui-même : jamais repassés en option.
_GRAPH_OWN = {"models_path", "device", "target_device", "plugin_config"}


def graph_options(path: Path) -> dict[str, str]:
    """Les réglages du nœud (node_options) d'un graph.pbtxt : {"tool_parser": "gemma4", …}.

    Sert à les repasser à --configure quand il réécrit le graphe : sans eux, un simple
    changement de périphérique effaçait les parseurs d'outils et de raisonnement.
    """
    try:
        text = (path / "graph.pbtxt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return {}
    m = re.search(r"node_options:\s*\{.*?\]:\s*\{(.*?)\}", text, re.S)
    if not m:
        return {}
    opts = {}
    for k, v in re.findall(r"^\s*([a-z_]+)\s*:\s*(.+?)\s*,?\s*$", m.group(1), re.M):
        if k not in _GRAPH_OWN:
            opts[k] = v.strip().strip('"\'')
    return opts


def human_size(n: float) -> str:
    for unit in ("o", "Ko", "Mo", "Go"):
        if n < 1024 or unit == "Go":
            return f"{n:.0f} {unit}" if unit in ("o", "Ko") else f"{n:.1f} {unit}".replace(".", ",")
        n /= 1024
    return ""


def dir_size(path: Path) -> int:
    """Taille des fichiers, liens suivis (un modèle importé compte pour sa vraie taille).
    Un lien vers un dossier parent n'est parcouru qu'une fois."""
    total = 0
    seen: set[tuple[int, int]] = set()
    for root, dirs, files in os.walk(path, followlinks=True):
        try:
            st = os.stat(root)
        except OSError:
            dirs[:] = []
            continue
        if (st.st_dev, st.st_ino) in seen:
            dirs[:] = []
            continue
        seen.add((st.st_dev, st.st_ino))
        for f in files:
            try:
                total += os.stat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


def present_devices() -> set[str]:
    """Périphériques que le noyau expose : un nœud de rendu (GPU) et un nœud accel (NPU)."""
    out = {"CPU"}
    if any(Path("/dev/dri").glob("renderD*")):
        out.add("GPU")
    if any(Path("/dev/accel").glob("accel*")):
        out.add("NPU")
    return out


def attach_lines(proc: QProcess, emit) -> None:
    """Sortie de proc → emit, ligne par ligne, sans couper une ligne ni un caractère UTF-8
    entre deux lectures (\\r compte comme une fin de ligne : barres de progression)."""
    buf = bytearray()

    def read() -> None:
        try:
            data = bytes(proc.readAllStandardOutput())
        except RuntimeError:                 # QProcess déjà détruit (fermeture de l'application)
            return
        buf.extend(data.replace(b"\r", b"\n"))
        *lines, rest = bytes(buf).split(b"\n")
        buf[:] = rest
        for raw in lines:
            if raw.strip():
                emit(raw.decode("utf-8", "replace").rstrip())

    def flush(*_args) -> None:
        read()
        if buf.strip():
            emit(bytes(buf).decode("utf-8", "replace").rstrip())
        buf.clear()

    proc.readyReadStandardOutput.connect(read)
    proc.finished.connect(flush)     # branché AVANT les autres slots : le reliquat sort d'abord


def _file_logger() -> logging.Logger:
    log = logging.getLogger("ovms_gui.file")
    if not log.handlers:
        log.propagate = False
        log.setLevel(logging.INFO)
        try:
            logs = DATA_DIR / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            h = logging.handlers.RotatingFileHandler(logs / "ovms-gui.log", maxBytes=2_000_000,
                                                     backupCount=1, encoding="utf-8")
            h.setFormatter(logging.Formatter("%(asctime)s %(message)s", "%Y-%m-%d %H:%M:%S"))
            log.addHandler(h)
        except OSError:
            log.addHandler(logging.NullHandler())
    return log


class Backend(QObject):
    state_changed = Signal(str)
    log_line = Signal(str)
    models_changed = Signal()
    devices_changed = Signal(object)       # set[str] vu par le serveur, ou None
    probed = Signal()                      # premier sondage du port terminé
    pull_log = Signal(str)
    pull_finished = Signal(str, str)       # PULL_*, nom du modèle
    # object, pas int : Signal(int) est un entier 32 bits, débordé au-delà de 2 Go (vu le 2026-12-12).
    pull_progress = Signal(object)         # octets déjà présents sur le disque

    def __init__(self, settings: Settings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.state = STOPPED
        self.served: set[str] = set()
        self.devices: set[str] | None = None
        self.last_command = ""
        self.has_probed = False
        self._help: dict[tuple[str, float], str] = {}
        self._stopping = False
        self._restart_pending = False
        self.metrics_on = False
        self._metrics_refused: set[str] = set()
        self._metrics_retry = False
        self._gen = 0
        self._misses = 0
        self._size_cache: dict[str, tuple[float, int]] = {}

        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        attach_lines(self.proc, self._server_line)
        self.proc.finished.connect(self._on_server_exit)
        self.proc.errorOccurred.connect(self._on_server_error)

        self.pull_proc: QProcess | None = None
        self.pull_name = ""
        self._pull_cancelled = False
        self._pull_timer = QTimer(self)
        self._pull_timer.setInterval(1000)
        self._pull_timer.timeout.connect(
            lambda: self.pull_progress.emit(dir_size(self.settings.repo / self.pull_name)))

        # Journal sur disque (serveur, téléchargements, moteurs) pour le diagnostic
        self._file = _file_logger()
        self.log_line.connect(lambda line: self._file.info("[serveur] %s", line))
        self.pull_log.connect(lambda line: self._file.info("[pull] %s", line))

        self.nam = QNetworkAccessManager(self)
        self._health_reply: QNetworkReply | None = None
        self.timer = QTimer(self)
        self.timer.setInterval(POLL_MS[self.state])
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        QTimer.singleShot(0, self.poll)

    # ------------------------------------------------------------------ outils
    def write_log(self, tag: str, line: str) -> None:
        self._file.info("[%s] %s", tag, line)

    @property
    def ovms(self) -> str | None:
        """Exécutable du moteur choisi dans les réglages, ou None. Aucun repli."""
        return engines.resolve(self.settings["engine"], self.settings["ovms_bin"])

    def _env(self) -> QProcessEnvironment:
        env = QProcessEnvironment.systemEnvironment()
        env.insert("OVMS_MODEL_REPOSITORY_PATH", str(self.settings.repo))
        if self.settings["hf_token"]:
            env.insert("HF_TOKEN", self.settings["hf_token"])
        if self.settings["hf_endpoint"]:
            env.insert("HF_ENDPOINT", self.settings["hf_endpoint"])
        return env

    def _env_dict(self) -> dict[str, str]:
        env = self._env()
        return {k: env.value(k) for k in env.keys()}

    def _run(self, args: list[str], timeout: int = 60) -> tuple[bool, str]:
        """Exécute une commande ovms courte (gestion de config) et renvoie (ok, sortie).
        Synchrone : mesuré à 18 ms pour --help sur utu (2026-12-12)."""
        ovms = self.ovms
        if not ovms:
            return False, "Moteur introuvable (voir la page Moteur)."
        try:
            r = subprocess.run([ovms, *args], env=self._env_dict(), capture_output=True,
                               text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, str(e)
        return r.returncode == 0, (r.stdout + r.stderr).strip()

    def supports(self, option: str) -> bool:
        """Vrai si le moteur choisi connaît cette option (aide mise en cache par binaire)."""
        exe = self.ovms or ""
        try:
            key = (exe, os.stat(exe).st_mtime)
        except OSError:
            return False
        if key not in self._help:
            ok, out = self._run(["--help"], timeout=15)
            if not ok:
                return False                      # un échec n'est jamais mis en cache
            self._help[key] = out
        return option in self._help[key]

    def version(self) -> str:
        ok, out = self._run(["--version"], timeout=15)
        return out.splitlines()[0] if ok and out else ""

    def reset_probe(self) -> None:
        self._help.clear()

    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.timer.setInterval(POLL_MS[state])
            self.state_changed.emit(state)

    # ----------------------------------------------------------------- serveur
    def ensure_repo(self) -> None:
        self.settings.repo.mkdir(parents=True, exist_ok=True)
        cfg = self.settings.config_json
        if not cfg.exists():
            cfg.write_text('{\n    "model_config_list": []\n}\n', encoding="utf-8")

    def server_args(self) -> list[str]:
        """Arguments du serveur. Lève ValueError si « Options ovms en plus » est mal formé."""
        s = self.settings
        args = [
            "--rest_port", str(int(s["rest_port"])),
            "--rest_bind_address", s.bind_address,
            "--config_path", str(s.config_json),
            "--log_level", s["log_level"],
        ]
        idle = int(s["idle_unload_seconds"])
        if idle > 0 and self.supports("idle_unload_timeout_seconds"):
            args += ["--idle_unload_timeout_seconds", str(idle)]
        if s["use_cache"]:
            cache = engines.cache_dir(s["engine"])
            cache.mkdir(parents=True, exist_ok=True)
            args += ["--cache_dir", str(cache)]
        extra = shlex.split(s["extra_args"]) if s["extra_args"].strip() else []
        self.metrics_on = bool(s["metrics"] and "--metrics_enable" not in extra
                               and (self.ovms or "") not in self._metrics_refused
                               and self.supports("metrics_list"))
        if self.metrics_on:
            args += ["--metrics_enable", "--metrics_list", sampler.METRICS_LIST]
        return args + extra

    def server_pid(self) -> int | None:
        """PID du serveur lancé par ovms-gui (None s'il n'en a pas lancé)."""
        pid = self.proc.processId() if self.is_managed() else 0
        return int(pid) or None

    def port_taken(self) -> bool:
        with socket.socket() as sock:
            sock.settimeout(0.3)
            return sock.connect_ex(("127.0.0.1", int(self.settings["rest_port"]))) == 0

    def is_managed(self) -> bool:
        return self.proc.state() != QProcess.NotRunning

    def _fail(self, message: str) -> None:
        self.log_line.emit(f"[ovms-gui] {message}")
        self._set_state(ERROR)

    def start(self) -> None:
        if self.is_managed() or self.state == EXTERNAL:
            return
        ovms = self.ovms
        if not ovms:
            return self._fail("Moteur introuvable : " + engines.describe(
                self.settings["engine"], self.settings["ovms_bin"]) + " (voir la page Moteur).")
        if self.port_taken():
            return self._fail(f"Le port {self.settings['rest_port']} est déjà occupé par un autre "
                              "programme : changez de port dans Réglages.")
        try:
            args = self.server_args()
        except ValueError as e:
            return self._fail(f"« Options ovms en plus » invalides : {e}")
        self.ensure_repo()
        self.last_command = shlex.join([ovms, *args])
        self.log_line.emit(f"[ovms-gui] $ {self.last_command}")
        self._gen += 1
        self._stopping = False
        self._misses = 0
        self._set_devices(None)
        self.proc.setProcessEnvironment(self._env())
        self.proc.setWorkingDirectory(str(self.settings.repo))
        self.proc.start(ovms, args)
        self._set_state(STARTING)

    def stop(self, wait: bool = False) -> None:
        if not self.is_managed():
            return
        self._restart_pending = False          # un arrêt demandé annule un redémarrage en attente
        self._stopping = True
        self.proc.terminate()          # SIGTERM : arrêt propre d'OVMS
        if wait:
            if not self.proc.waitForFinished(15000):
                self.proc.kill()
                self.proc.waitForFinished(3000)
        else:
            gen = self._gen
            QTimer.singleShot(15000, lambda: gen == self._gen and self.is_managed()
                              and self._stopping and self.proc.kill())

    def toggle(self) -> None:
        if self.is_managed():
            self.stop()
        else:
            self.start()

    def restart(self) -> None:
        """Sans bloquer l'interface : le démarrage suit la fin du processus."""
        if not self.is_managed():
            self.start()
            return
        self.stop()
        self._restart_pending = True

    def _server_line(self, line: str) -> None:
        self.log_line.emit(line)
        if "Invalid name in metrics_list" in line and self.metrics_on:
            # Moteur plus ancien que la liste : on relance sans métriques plutôt que sans serveur.
            self._metrics_refused.add(self.ovms or "")
            self._metrics_retry = True
        if "bytes_per_block != 0" in line:
            self.log_line.emit("[ovms-gui] ⚠ Ce GGUF contient un type de quantification que le lecteur "
                               "d'OpenVINO ne lit pas (NVFP4, IQ*, TQ*…) : prenez une autre "
                               "quantification ou un autre publieur (le catalogue le signale avant "
                               "le téléchargement).")
        if "legacy GGUF reader failed" in line:
            self.log_line.emit("[ovms-gui] ⚠ Le lecteur GGUF par défaut (LEGACY) ne connaît pas ce modèle : "
                               "Modèles → Installés → « Lecteur GGUF : FRONTEND », puis Appliquer. "
                               "Une architecture récente peut aussi demander un moteur plus récent (page Moteur).")
        devices = engines.parse_devices(line)
        if devices is not None:
            self._set_devices(devices)

    def _set_devices(self, devices: set[str] | None) -> None:
        if devices != self.devices:
            self.devices = devices
            self.devices_changed.emit(devices)
            missing = self.missing_devices()
            if missing:
                self.log_line.emit(f"[ovms-gui] ⚠ {', '.join(sorted(missing))} présent(s) sur la "
                                   "machine mais absent(s) pour OVMS : chargeur level-zero ou "
                                   "pilote introuvable par ce moteur ?")

    def missing_devices(self) -> set[str]:
        """Périphériques exposés par le noyau mais que le serveur en cours ne voit pas."""
        return present_devices() - self.devices if self.devices is not None else set()

    def _on_server_exit(self, code: int, status) -> None:
        self.served = set()
        if self._metrics_retry and not self._stopping:
            self._metrics_retry = False
            self.log_line.emit("[ovms-gui] Ce moteur ne connaît pas toutes les métriques demandées : "
                               "relance sans métriques (le moniteur n'aura pas les débits d'OVMS).")
            self._set_state(STOPPED)
            QTimer.singleShot(0, self.start)
            return
        if self._stopping or self._restart_pending:
            self.log_line.emit("[ovms-gui] Serveur arrêté.")
            self._set_state(STOPPED)
        else:
            self.log_line.emit(f"[ovms-gui] Le serveur s'est arrêté de façon inattendue (code {code}).")
            self._set_state(ERROR)
        self._stopping = False
        self.models_changed.emit()
        if self._restart_pending:
            self._restart_pending = False
            QTimer.singleShot(0, self.start)

    def _on_server_error(self, err) -> None:
        if err == QProcess.FailedToStart:
            self._fail(f"Impossible de lancer ovms : {self.proc.errorString()}")

    # ------------------------------------------------------------- surveillance
    def request(self, path: str, timeout_ms: int = 0) -> QNetworkRequest:
        req = QNetworkRequest(QUrl(self.settings.base_url + path))
        if timeout_ms:
            req.setTransferTimeout(timeout_ms)
        return req

    def poll(self) -> None:
        if self._health_reply is not None:
            return
        reply = self.nam.get(self.request("/v3/models", 1500))
        self._health_reply = reply
        reply.finished.connect(lambda: self._on_health(reply))

    def _on_health(self, reply: QNetworkReply) -> None:
        self._health_reply = None
        ok = reply.error() == QNetworkReply.NoError
        served: set[str] = set()
        if ok:
            try:
                payload = json.loads(bytes(reply.readAll()).decode("utf-8"))
                served = {m["id"] for m in payload.get("data", [])}
            except (ValueError, KeyError, TypeError, AttributeError):
                ok = False
        reply.deleteLater()

        if self.is_managed():
            if ok:
                self._misses = 0
                self._set_state(RUNNING)
            elif self.state == RUNNING and self._misses + 1 < HEALTH_MISSES:
                self._misses += 1
                return                              # modèle lourd en chargement : on patiente
            else:
                self._set_state(STARTING)
        elif ok:
            self._set_state(EXTERNAL)
        elif self.state != ERROR:                   # ERROR reste jusqu'au prochain start()
            self._set_state(STOPPED)
        if served != self.served:
            self.served = served
            self.models_changed.emit()
        if not self.has_probed:
            self.has_probed = True
            self.probed.emit()

    def _reload(self) -> None:
        """Demande à notre serveur de relire sa configuration (jamais à un serveur externe)."""
        if not self.is_managed():
            return
        r = self.nam.post(self.request("/v1/config/reload", 60000), b"")

        def done() -> None:
            if r.error() != QNetworkReply.NoError:
                self.log_line.emit(f"[ovms-gui] Rechargement refusé : {r.errorString()}")
            r.deleteLater()
        r.finished.connect(done)

    # ----------------------------------------------------------------- modèles
    def enabled_names(self) -> set[str]:
        try:
            cfg = json.loads(self.settings.config_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        if not isinstance(cfg, dict):
            return set()
        names = {m.get("name") for m in cfg.get("mediapipe_config_list") or [] if isinstance(m, dict)}
        names |= {(m.get("config") or {}).get("name")
                  for m in cfg.get("model_config_list") or [] if isinstance(m, dict)}
        return {n for n in names if n}

    def local_models(self, with_size: bool = True) -> list[LocalModel]:
        repo = self.settings.repo
        if not repo.is_dir():
            return []
        enabled = self.enabled_names()
        models: list[LocalModel] = []
        for graph in sorted(repo.glob("*/graph.pbtxt")) + sorted(repo.glob("*/*/graph.pbtxt")):
            path = graph.parent
            name = path.relative_to(repo).as_posix()
            task, device = read_graph(path)
            try:
                linked = any(p.is_symlink() for p in path.iterdir())
            except OSError:                       # supprimé entre-temps
                continue
            model = LocalModel(name, path, task, device, name in enabled, name in self.served,
                               linked=linked)
            try:
                model.gguf = graph_gguf(graph.read_text(encoding="utf-8", errors="replace"))
            except OSError:
                pass
            if model.gguf:
                model.gguf_reader = graph_gguf_reader(path)
            if with_size:
                model.size = self._cached_size(path)
            models.append(model)
        return models

    def _cached_size(self, path: Path) -> int:
        try:
            mtime = path.stat().st_mtime
        except OSError:
            return 0
        hit = self._size_cache.get(str(path))
        if hit and hit[0] == mtime:
            return hit[1]
        size = dir_size(path)
        self._size_cache[str(path)] = (mtime, size)
        return size

    def chat_models(self) -> list[str]:
        return [m.name for m in self.local_models(with_size=False)
                if m.enabled and m.task in ("text_generation", "")]

    def enable(self, name: str, notify: bool = True) -> tuple[bool, str]:
        self.ensure_repo()
        ok, out = self._run(["--add_to_config", "--config_path", str(self.settings.config_json),
                             "--model_repository_path", str(self.settings.repo),
                             "--model_name", name])
        if notify:
            self.models_changed.emit()
        return ok, out

    def disable(self, name: str, notify: bool = True) -> tuple[bool, str]:
        ok, out = self._run(["--remove_from_config", "--config_path",
                             str(self.settings.config_json), "--model_name", name])
        if notify:
            self.models_changed.emit()
        return ok, out

    def delete(self, name: str) -> tuple[bool, str]:
        repo = self.settings.repo.resolve()
        path = (repo / name).resolve()
        if repo not in path.parents or not (path / "graph.pbtxt").exists():
            return False, "Chemin de modèle invalide."
        if name in self.enabled_names():
            ok, out = self.disable(name, notify=False)
            if not ok:
                return False, out
        try:
            shutil.rmtree(path)
            Path(str(path) + ".lfswip").unlink(missing_ok=True)   # reste d'un --pull interrompu
            if path.parent != repo and not any(path.parent.iterdir()):
                path.parent.rmdir()
        except OSError as e:
            return False, str(e)
        finally:
            self.models_changed.emit()
        return True, ""

    def import_local(self, source: Path, name: str, task: str, device: str = "",
                     options: str = "") -> tuple[bool, str]:
        """Ajoute un modèle déjà présent sur le disque, sans le copier.

        Le dossier du dépôt reçoit un lien vers chaque fichier du modèle et son propre
        graph.pbtxt : le dossier d'origine n'est jamais modifié (il peut appartenir à un
        autre utilisateur ou servir à un autre serveur). Supprimer le modèle ensuite ne
        retire que les liens.
        """
        source = Path(source).expanduser().resolve()
        parts = Path(name).parts
        if not name or Path(name).is_absolute() or ".." in parts or not 1 <= len(parts) <= 2:
            return False, "Nom invalide : « modèle » ou « organisation/modèle »."
        if not is_model_dir(source):
            return False, f"Aucun modèle OpenVINO (openvino_*.xml) dans {source}."
        try:
            extra = shlex.split(options)
        except ValueError as e:
            return False, f"Options invalides : {e}"
        self.ensure_repo()
        repo = self.settings.repo.resolve()
        dest = repo / name
        if dest.exists() or dest.is_symlink():
            return False, f"« {name} » existe déjà dans le dossier des modèles."
        if source == dest or repo in source.parents:
            return False, "Ce dossier est déjà dans le dossier des modèles."

        def cleanup() -> None:
            shutil.rmtree(dest, ignore_errors=True)   # liens seulement : la source reste
            if dest.parent != repo and dest.parent.is_dir() and not any(dest.parent.iterdir()):
                dest.parent.rmdir()

        source_graph = source / "graph.pbtxt"
        try:
            dest.mkdir(parents=True)
            for entry in sorted(source.iterdir()):
                if entry.name != "graph.pbtxt":
                    os.symlink(entry, dest / entry.name)
            if source_graph.is_file() and not extra and device in ("", graph_device(source)):
                # Graphe d'origine tel quel (il peut porter des réglages propres au modèle).
                # Une copie, pas un lien : « Changer de périphérique » le réécrira.
                shutil.copyfile(source_graph, dest / "graph.pbtxt")
                ok, out = True, ""
            elif not self.supports("--configure"):
                ok, out = False, "Ce moteur ne propose pas --configure."
            else:
                args = ["--configure", "--model_path", str(dest), "--task", task]
                if device:
                    args += ["--target_device", device]
                ok, out = self._run(args + extra)
                ok = ok and (dest / "graph.pbtxt").is_file()
        except OSError as e:
            ok, out = False, str(e)
        if not ok:
            cleanup()
            self.models_changed.emit()
            return False, out or "ovms --configure a échoué."
        return self.enable(name)

    def set_device(self, name: str, device: str, gguf_reader: str | None = None,
                   options: dict[str, str] | None = None) -> tuple[bool, str]:
        """Change le périphérique d'un modèle (réécrit graph.pbtxt via --configure).

        GGUF servi directement (models_path = fichier .gguf) : --gguf_filename est repassé,
        sinon --configure remet models_path à "." et le modèle ne se charge plus (mesuré le
        2026-12-12). GGUF_READER (LEGACY/FRONTEND, lu par GenAI dans plugin_config) n'est
        pas propre à un périphérique : il est gardé, ou changé par gguf_reader ("" = défaut).

        ⚠️ --task EST OBLIGATOIRE : OVMS 2026.5 ignore --target_device sans lui (mesuré :
        le graphe réécrit n'avait plus de ligne device, donc CPU par défaut). Et --configure
        repart des valeurs par défaut : les réglages du graphe actuel (parseurs, lots…) sont
        repassés en options, sauf plugin_config, propre à un périphérique, gardé seulement
        si le périphérique ne change pas. Périphérique vide = « Automatique » : pas de
        --target_device (« auto-detected based on available devices », ovms --help).
        options remplace des réglages du graphe, ex. {"cache_size": "4"} : cache KV fixe
        de 4 Go (« default is 0 which mean dynamic allocation », ovms --help).
        """
        if not self.supports("--configure"):
            return False, ("Ce moteur ne propose pas --configure : "
                           "retéléchargez le modèle avec le périphérique voulu.")
        path = self.settings.repo / name
        args = ["--configure", "--model_path", str(path), "--task", guess_task(path)]
        if device:
            args += ["--target_device", device]
        wanted = {**graph_options(path), **(options or {})}
        for key in options or {}:
            if not self.supports("--" + key):
                return False, f"Ce moteur ne propose pas --{key}."
        for key, value in wanted.items():
            if self.supports("--" + key):
                args += ["--" + key, value]
        note = ""
        try:
            graph = (path / "graph.pbtxt").read_text(encoding="utf-8", errors="replace")
        except OSError:
            graph = ""
        gguf = graph_gguf(graph)
        if gguf:
            args += ["--gguf_filename", gguf]
        plugin = re.search(r"plugin_config:\s*'([^']*)'", graph)
        raw = plugin.group(1) if plugin else ""
        try:
            config = json.loads(raw) if raw.strip() else {}
        except ValueError:
            config = None
        if config is None or not isinstance(config, dict):
            if raw and graph_device(path).split(".")[0] == device:
                args += ["--plugin_config", raw]
            elif raw:
                note = "\nplugin_config retiré (illisible) : " + raw
        else:
            keep = {k: v for k, v in config.items() if k == "GGUF_READER"}
            if graph_device(path).split(".")[0] == device:
                keep = dict(config)
            elif len(keep) != len(config):
                note = ("\nplugin_config retiré (propre à l'ancien périphérique) : "
                        + json.dumps({k: v for k, v in config.items() if k != "GGUF_READER"}))
            if gguf_reader is not None:
                keep.pop("GGUF_READER", None)
                if gguf_reader:
                    keep["GGUF_READER"] = gguf_reader
            if keep:
                args += ["--plugin_config", json.dumps(keep, separators=(",", ":"))]
        ok, out = self._run(args)
        out += note
        if ok:
            self._reload()
        self.models_changed.emit()
        return ok, out

    # ------------------------------------------------------------ téléchargement
    def pulling(self) -> bool:
        return self.pull_proc is not None

    def pull(self, source: str, device: str = "", task: str = "", gguf_filename: str = "") -> None:
        ovms = self.ovms
        if self.pulling():
            return
        if not ovms:
            self.pull_log.emit("Moteur introuvable (voir la page Moteur).")
            self.pull_finished.emit(PULL_FAILED, source)
            return
        self.ensure_repo()
        args = ["--pull", "--source_model", source, "--model_repository_path",
                str(self.settings.repo), "--model_name", source]
        if device:
            args += ["--target_device", device]
        if gguf_filename:
            args += ["--gguf_filename", gguf_filename]
            # OVMS 2026.5 n'écrit pas un GGUF rangé dans un sous-dossier du dépôt HF (MTP/…,
            # UD-Q4_K_S/…) si ce dossier n'existe pas : « cannot open file to write », curl 23.
            # Mesuré le 2026-12-12 : dossier créé d'avance, téléchargement et graph.pbtxt corrects
            # (models_path "./MTP/….gguf").
            sub = Path(gguf_filename).parent
            if sub != Path("."):
                try:
                    (self.settings.repo / source / sub).mkdir(parents=True, exist_ok=True)
                except OSError as e:
                    self.pull_log.emit(f"Impossible de créer {sub} : {e}")
            task = task or "text_generation"   # le GGUF n'est géré que pour la génération de texte
        if task:
            args += ["--task", task]
        self.pull_name = source
        self._pull_cancelled = False
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.setProcessEnvironment(self._env())
        self._pull_no_task = False

        def line(text: str) -> None:
            if "Could not infer model task" in text:
                self._pull_no_task = True
            self.pull_log.emit(text)
        attach_lines(proc, line)
        proc.finished.connect(self._on_pull_done)
        proc.errorOccurred.connect(lambda e: e == QProcess.FailedToStart and (
            self.pull_log.emit(f"Impossible de lancer ovms : {proc.errorString()}"),
            self._on_pull_done(-1, None)))
        self.pull_proc = proc
        self.pull_log.emit("$ " + shlex.join([ovms, *args]))
        proc.start(ovms, args)
        self._pull_timer.start()

    def cancel_pull(self) -> None:
        if self.pull_proc:
            self._pull_cancelled = True
            self.pull_log.emit("Annulation… (le téléchargement pourra être repris)")
            self.pull_proc.terminate()

    def _on_pull_done(self, code: int, _status) -> None:
        proc, self.pull_proc = self.pull_proc, None
        if proc is None:
            return
        proc.deleteLater()
        self._pull_timer.stop()
        name = self.pull_name
        if self._pull_cancelled:
            status = PULL_CANCELLED
            self.pull_log.emit("Téléchargement annulé.")
        elif code == 0 and (self.settings.repo / name / "graph.pbtxt").exists():
            status = PULL_OK
            en_ok, out = self.enable(name, notify=False)
            self.pull_log.emit("Modèle téléchargé et activé." if en_ok
                               else f"Modèle téléchargé, activation impossible : {out}")
        else:
            status = PULL_FAILED
            self.pull_log.emit(f"Échec du téléchargement (code {code}).")
            if getattr(self, "_pull_no_task", False):
                self.pull_log.emit("OVMS n'a pas trouvé config.json dans ce dépôt : ce n'est pas un export "
                                   "OpenVINO standard (optimum-intel), probablement fait pour un autre "
                                   "moteur. Voir la fiche du modèle.")
        self.models_changed.emit()
        self.pull_finished.emit(status, name)
