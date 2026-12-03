"""Pilotage d'OVMS : processus serveur, dépôt de modèles, téléchargements."""

from __future__ import annotations

import json
import os
import re
import shlex
import shutil
import subprocess
import time
from dataclasses import dataclass
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from .config import DATA_DIR, Settings

STOPPED, STARTING, RUNNING, EXTERNAL, ERROR = "stopped", "starting", "running", "external", "error"

STATE_LABELS = {
    STOPPED: "Arrêté",
    STARTING: "Démarrage…",
    RUNNING: "En marche",
    EXTERNAL: "En marche (lancé hors de l'application)",
    ERROR: "Erreur",
}

TASKS = {
    "HttpLLMCalculator": "text_generation",
    "EmbeddingsCalculator": "embeddings",
    "RerankCalculator": "rerank",
    "ImageGenCalculator": "image_generation",
    "S2tCalculator": "speech2text",
    "T2sCalculator": "text2speech",
}
TASK_LABELS = {
    "text_generation": "Texte (LLM)",
    "embeddings": "Embeddings",
    "rerank": "Rerank",
    "image_generation": "Image",
    "speech2text": "Transcription",
    "text2speech": "Synthèse vocale",
    "": "?",
}

# Paquets officiels (builds hebdomadaires, cf. doc « Deploying Model Server on Baremetal »)
OVMS_PACKAGES = {
    "Ubuntu 24.04 (et dérivés récents)": "ovms_ubuntu24.tar.gz",
    "Ubuntu 26.04": "ovms_ubuntu26.tar.gz",
    "RHEL 9 / Fedora": "ovms_redhat9.tar.gz",
}
OVMS_PACKAGE_BASE = (
    "https://storage.openvinotoolkit.org/repositories/openvino_model_server/packages/weekly/latest/"
)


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
    graph = path / "graph.pbtxt"
    if graph.is_file():
        text = graph.read_text(encoding="utf-8", errors="replace")
        task = next((t for calc, t in TASKS.items() if calc in text), "")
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
    try:
        text = (path / "graph.pbtxt").read_text(encoding="utf-8", errors="replace")
    except OSError:
        return ""
    m = re.search(r'(?:target_)?device:\s*"([^"]*)"', text)
    return m.group(1) if m else ""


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
            return f"{n:.0f} {unit}" if unit in ("o", "Ko") else f"{n:.1f} {unit}"
        n /= 1024
    return ""


def dir_size(path: Path) -> int:
    """Taille des fichiers, liens suivis (un modèle importé compte pour sa vraie taille)."""
    total = 0
    for root, _dirs, files in os.walk(path, followlinks=True):
        for f in files:
            try:
                total += os.stat(os.path.join(root, f)).st_size
            except OSError:
                pass
    return total


class Backend(QObject):
    state_changed = Signal(str)
    log_line = Signal(str)
    models_changed = Signal()
    pull_log = Signal(str)
    pull_finished = Signal(bool, str)      # succès, nom du modèle
    pull_progress = Signal(int)            # octets déjà présents sur le disque
    install_log = Signal(str)
    install_finished = Signal(bool)

    def __init__(self, settings: Settings, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.settings = settings
        self.state = STOPPED
        self.served: set[str] = set()
        self.last_command = ""
        self._help_text: str | None = None
        self._crashed = False
        self._stopping = False
        self._size_cache: dict[str, tuple[float, int]] = {}

        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        self.proc.readyReadStandardOutput.connect(lambda: self._drain(self.proc, self.log_line))
        self.proc.finished.connect(self._on_server_exit)
        self.proc.errorOccurred.connect(self._on_server_error)

        self.pull_proc: QProcess | None = None
        self.pull_name = ""
        self._pull_timer = QTimer(self)
        self._pull_timer.setInterval(1000)
        self._pull_timer.timeout.connect(
            lambda: self.pull_progress.emit(dir_size(self.settings.repo / self.pull_name)))

        # Journal sur disque (serveur, téléchargements, installation) pour le diagnostic
        self._logfile = None
        try:
            logs = DATA_DIR / "logs"
            logs.mkdir(parents=True, exist_ok=True)
            path = logs / "ovms-gui.log"
            if path.exists() and path.stat().st_size > 2_000_000:
                path.replace(logs / "ovms-gui.log.1")
            self._logfile = open(path, "a", buffering=1, encoding="utf-8")
        except OSError:
            pass
        for sig, tag in ((self.log_line, "serveur"), (self.pull_log, "pull"),
                         (self.install_log, "install")):
            sig.connect(lambda line, tag=tag: self._write_log(tag, line))
        self.install_proc: QProcess | None = None

        self.nam = QNetworkAccessManager(self)
        self._health_reply: QNetworkReply | None = None
        self.timer = QTimer(self)
        self.timer.setInterval(2000)
        self.timer.timeout.connect(self.poll)
        self.timer.start()
        QTimer.singleShot(0, self.poll)

    # ------------------------------------------------------------------ outils
    def _write_log(self, tag: str, line: str) -> None:
        if self._logfile:
            try:
                self._logfile.write(f"{time.strftime('%Y-%m-%d %H:%M:%S')} [{tag}] {line}\n")
            except OSError:
                pass

    @property
    def ovms(self) -> str | None:
        return self.settings.find_ovms()

    def _env(self) -> QProcessEnvironment:
        env = QProcessEnvironment.systemEnvironment()
        ovms = self.ovms
        if ovms:
            lib = Path(ovms).resolve().parent.parent / "lib"
            # uniquement le dossier lib du paquet OVMS, jamais un ~/.local/lib ou /usr/lib quelconque
            if lib.is_dir() and any(lib.glob("libopenvino*")):
                old = env.value("LD_LIBRARY_PATH", "")
                env.insert("LD_LIBRARY_PATH", f"{lib}:{old}" if old else str(lib))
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
        """Exécute une commande ovms courte (gestion de config) et renvoie (ok, sortie)."""
        ovms = self.ovms
        if not ovms:
            return False, "Exécutable ovms introuvable (voir Réglages)."
        try:
            r = subprocess.run([ovms, *args], env=self._env_dict(), capture_output=True,
                               text=True, timeout=timeout)
        except (OSError, subprocess.TimeoutExpired) as e:
            return False, str(e)
        return r.returncode == 0, (r.stdout + r.stderr).strip()

    def supports(self, option: str) -> bool:
        """Vrai si la version d'ovms installée connaît cette option."""
        if self._help_text is None:
            self._help_text = self._run(["--help"], timeout=15)[1]
        return option in self._help_text

    def version(self) -> str:
        ok, out = self._run(["--version"], timeout=15)
        return out.splitlines()[0] if ok and out else ""

    def reset_probe(self) -> None:
        self._help_text = None

    @staticmethod
    def _drain(proc: QProcess, signal) -> None:
        data = bytes(proc.readAllStandardOutput()).decode("utf-8", "replace")
        for line in data.replace("\r", "\n").split("\n"):
            if line.strip():
                signal.emit(line.rstrip())

    def _set_state(self, state: str) -> None:
        if state != self.state:
            self.state = state
            self.state_changed.emit(state)

    # ----------------------------------------------------------------- serveur
    def ensure_repo(self) -> None:
        self.settings.repo.mkdir(parents=True, exist_ok=True)
        cfg = self.settings.config_json
        if not cfg.exists():
            cfg.write_text('{\n    "model_config_list": []\n}\n', encoding="utf-8")

    def server_args(self) -> list[str]:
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
            cache = DATA_DIR / "cache"
            cache.mkdir(parents=True, exist_ok=True)
            args += ["--cache_dir", str(cache)]
        if s["extra_args"].strip():
            args += shlex.split(s["extra_args"])
        return args

    def gpu_diagnostic(self) -> list[str]:
        """Ce dont OpenVINO a besoin pour voir un GPU, tel que le verra le processus ovms."""
        env = self._env()
        nodes = sorted(Path("/dev/dri").glob("renderD*")) if Path("/dev/dri").is_dir() else []
        access = ", ".join(f"{n.name}:{'ok' if os.access(n, os.R_OK | os.W_OK) else 'accès refusé'}"
                           for n in nodes) or "aucun"
        icd_dir = Path(env.value("OCL_ICD_VENDORS", "") or "/etc/OpenCL/vendors")
        icds = sorted(p.name for p in icd_dir.glob("*.icd")) if icd_dir.is_dir() else []
        return [
            f"GPU : nœuds de rendu = {access}",
            f"GPU : pilotes OpenCL ({icd_dir}) = {', '.join(icds) or 'aucun'}",
            f"GPU : LD_LIBRARY_PATH = {env.value('LD_LIBRARY_PATH', '') or '(vide)'}",
        ]

    def is_managed(self) -> bool:
        return self.proc.state() != QProcess.NotRunning

    def start(self) -> None:
        if self.is_managed() or self.state == EXTERNAL:
            return
        ovms = self.ovms
        if not ovms:
            self.log_line.emit("[ovms-gui] Exécutable ovms introuvable : indiquez-le dans Réglages.")
            self._set_state(ERROR)
            return
        self.ensure_repo()
        args = self.server_args()
        self.last_command = shlex.join([ovms, *args])
        self.log_line.emit(f"[ovms-gui] $ {self.last_command}")
        for line in self.gpu_diagnostic():
            self.log_line.emit("[ovms-gui] " + line)
        self._crashed = False
        self._stopping = False
        self.proc.setProcessEnvironment(self._env())
        self.proc.setWorkingDirectory(str(self.settings.repo))
        self.proc.start(ovms, args)
        self._set_state(STARTING)

    def stop(self, wait: bool = False) -> None:
        if not self.is_managed():
            return
        self._stopping = True
        self.proc.terminate()          # SIGTERM : arrêt propre d'OVMS
        if wait:
            if not self.proc.waitForFinished(15000):
                self.proc.kill()
                self.proc.waitForFinished(3000)
        else:
            QTimer.singleShot(15000, lambda: self.is_managed() and self._stopping and self.proc.kill())

    def restart(self) -> None:
        if self.is_managed():
            self.stop(wait=True)
        self.start()

    def _on_server_exit(self, code: int, status) -> None:
        self.served = set()
        if self._stopping:
            self.log_line.emit("[ovms-gui] Serveur arrêté.")
            self._set_state(STOPPED)
        else:
            self._crashed = True
            self.log_line.emit(f"[ovms-gui] Le serveur s'est arrêté de façon inattendue (code {code}).")
            self._set_state(ERROR)
        self._stopping = False
        self.models_changed.emit()

    def _on_server_error(self, err) -> None:
        if err == QProcess.FailedToStart:
            self._crashed = True
            self.log_line.emit(f"[ovms-gui] Impossible de lancer ovms : {self.proc.errorString()}")
            self._set_state(ERROR)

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
            self._set_state(RUNNING if ok else STARTING)
        elif ok:
            self._set_state(EXTERNAL)
        elif not (self._crashed and self.state == ERROR):
            self._set_state(STOPPED)
        if served != self.served:
            self.served = served
            self.models_changed.emit()

    # ----------------------------------------------------------------- modèles
    def enabled_names(self) -> set[str]:
        try:
            cfg = json.loads(self.settings.config_json.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return set()
        names = {m.get("name") for m in cfg.get("mediapipe_config_list", [])}
        names |= {m.get("config", {}).get("name") for m in cfg.get("model_config_list", [])}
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
            try:
                text = graph.read_text(encoding="utf-8", errors="replace")
            except OSError:
                text = ""
            task = next((t for calc, t in TASKS.items() if calc in text), "")
            m = re.search(r'(?:target_)?device:\s*"([^"]*)"', text)
            model = LocalModel(name, path, task, m.group(1) if m else "",
                               name in enabled, name in self.served,
                               linked=any(p.is_symlink() for p in path.iterdir()))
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

    def enable(self, name: str) -> tuple[bool, str]:
        self.ensure_repo()
        ok, out = self._run(["--add_to_config", "--config_path", str(self.settings.config_json),
                             "--model_repository_path", str(self.settings.repo),
                             "--model_name", name])
        self.models_changed.emit()
        return ok, out

    def disable(self, name: str) -> tuple[bool, str]:
        ok, out = self._run(["--remove_from_config", "--config_path",
                             str(self.settings.config_json), "--model_name", name])
        self.models_changed.emit()
        return ok, out

    def delete(self, name: str) -> tuple[bool, str]:
        repo = self.settings.repo.resolve()
        path = (repo / name).resolve()
        if repo not in path.parents or not (path / "graph.pbtxt").exists():
            return False, "Chemin de modèle invalide."
        if name in self.enabled_names():
            ok, out = self.disable(name)
            if not ok:
                return False, out
        try:
            shutil.rmtree(path)
            Path(str(path) + ".lfswip").unlink(missing_ok=True)
            if path.parent != repo and not any(path.parent.iterdir()):
                path.parent.rmdir()
        except OSError as e:
            return False, str(e)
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
        self.ensure_repo()
        repo = self.settings.repo.resolve()
        dest = repo / name
        if dest.exists():
            return False, f"« {name} » existe déjà dans le dossier des modèles."
        if source == dest or repo in source.parents:
            return False, "Ce dossier est déjà dans le dossier des modèles."
        try:
            dest.mkdir(parents=True)
            for entry in sorted(source.iterdir()):
                if entry.name != "graph.pbtxt":
                    os.symlink(entry, dest / entry.name)
        except OSError as e:
            shutil.rmtree(dest, ignore_errors=True)
            return False, str(e)

        source_graph = source / "graph.pbtxt"
        if source_graph.is_file() and not options.strip() and device in ("", graph_device(source)):
            # Graphe d'origine tel quel (il peut porter des réglages propres au modèle).
            # Une copie, pas un lien : « Changer de périphérique » le réécrira.
            shutil.copyfile(source_graph, dest / "graph.pbtxt")
            ok, out = True, ""
        elif not self.supports("--configure"):
            ok, out = False, "Cette version d'ovms ne propose pas --configure."
        else:
            args = ["--configure", "--model_path", str(dest), "--task", task]
            if device:
                args += ["--target_device", device]
            ok, out = self._run(args + shlex.split(options))
            ok = ok and (dest / "graph.pbtxt").is_file()
        if not ok:
            shutil.rmtree(dest, ignore_errors=True)   # liens seulement : la source reste
            if dest.parent != repo and not any(dest.parent.iterdir()):
                dest.parent.rmdir()
            self.models_changed.emit()
            return False, out or "ovms --configure a échoué."
        return self.enable(name)

    def set_device(self, name: str, device: str) -> tuple[bool, str]:
        """Change le périphérique d'un modèle (réécrit graph.pbtxt via --configure).

        ⚠️ --task EST OBLIGATOIRE : OVMS 2026.5 ignore --target_device sans lui (mesuré :
        le graphe réécrit n'avait plus de ligne device, donc CPU par défaut). Et --configure
        repart des valeurs par défaut : les réglages du graphe actuel (parseurs, lots…) sont
        repassés en options, sauf plugin_config, propre à un périphérique, gardé seulement
        si le périphérique ne change pas.
        """
        if not self.supports("--configure"):
            return False, ("Cette version d'ovms ne propose pas --configure : "
                           "retéléchargez le modèle avec le périphérique voulu.")
        path = self.settings.repo / name
        task = guess_task(path)
        args = ["--configure", "--model_path", str(path), "--task", task,
                "--target_device", device]
        for key, value in graph_options(path).items():
            if self.supports("--" + key):
                args += ["--" + key, value]
        note = ""
        plugin = re.search(r"plugin_config:\s*'([^']*)'",
                           (path / "graph.pbtxt").read_text(encoding="utf-8", errors="replace")
                           if (path / "graph.pbtxt").is_file() else "")
        if plugin and plugin.group(1) not in ("", "{}"):
            if graph_device(path).split(".")[0] == device:
                args += ["--plugin_config", plugin.group(1)]
            else:
                note = "\nplugin_config retiré (propre à l'ancien périphérique) : " + plugin.group(1)
        ok, out = self._run(args)
        out += note
        if ok and self.state in (RUNNING, EXTERNAL):
            self.nam.post(self.request("/v1/config/reload", 60000), b"")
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
            self.pull_log.emit("Exécutable ovms introuvable (voir Réglages).")
            self.pull_finished.emit(False, source)
            return
        self.ensure_repo()
        args = ["--pull", "--source_model", source, "--model_repository_path",
                str(self.settings.repo), "--model_name", source]
        if device:
            args += ["--target_device", device]
        if gguf_filename:
            args += ["--gguf_filename", gguf_filename]
            task = task or "text_generation"   # le GGUF n'est géré que pour la génération de texte
        if task:
            args += ["--task", task]
        self.pull_name = source
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.setProcessEnvironment(self._env())
        proc.readyReadStandardOutput.connect(lambda: self._drain(proc, self.pull_log))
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
            self.pull_log.emit("Annulation… (le téléchargement pourra être repris)")
            self.pull_proc.terminate()

    def _on_pull_done(self, code: int, _status) -> None:
        proc, self.pull_proc = self.pull_proc, None
        if proc is None:
            return
        proc.deleteLater()
        self._pull_timer.stop()
        name = self.pull_name
        ok = code == 0 and (self.settings.repo / name / "graph.pbtxt").exists()
        if ok:
            en_ok, out = self.enable(name)
            self.pull_log.emit("Modèle téléchargé et activé." if en_ok
                               else f"Modèle téléchargé, activation impossible : {out}")
        else:
            self.pull_log.emit(f"Échec du téléchargement (code {code}).")
        self.models_changed.emit()
        self.pull_finished.emit(ok, name)

    # ------------------------------------------------------- installation d'OVMS
    def install_ovms(self, package: str) -> None:
        if self.install_proc is not None:
            return
        DATA_DIR.mkdir(parents=True, exist_ok=True)
        url = OVMS_PACKAGE_BASE + package
        script = (f"set -e; cd {shlex.quote(str(DATA_DIR))}; "
                  f"curl -fL --progress-bar -o ovms.tar.gz {shlex.quote(url)}; "
                  "rm -rf ovms; tar -xzf ovms.tar.gz; rm ovms.tar.gz; ./ovms/bin/ovms --version")
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        proc.readyReadStandardOutput.connect(lambda: self._drain(proc, self.install_log))
        proc.finished.connect(self._on_install_done)
        self.install_proc = proc
        self.install_log.emit(f"Téléchargement de {url}")
        proc.start("sh", ["-c", script])

    def _on_install_done(self, code: int, _status) -> None:
        proc, self.install_proc = self.install_proc, None
        if proc:
            proc.deleteLater()
        self.reset_probe()
        self.install_finished.emit(code == 0)
