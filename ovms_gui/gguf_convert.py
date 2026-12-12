"""Conversion durable d'un GGUF en modèle OpenVINO (IR), avec le GenAI du moteur en service.

OVMS sait servir un GGUF, mais le convertit en mémoire à CHAQUE chargement. GenAI propose
de garder le résultat : `enable_save_ov_model` (openvino/genai/llm_pipeline.hpp, « serialize
ov model (xml/bin) generated from gguf model on disk for re-use »). Ouvrir le GGUF une fois
avec cette propriété écrit à côté du fichier openvino_model.xml/.bin, openvino_tokenizer.xml
et openvino_detokenizer.xml (gguf_modeling.cpp, tokenizer_impl.cpp ; essai amont
tests/python_tests/test_gguf_frontend.py::test_tiny_gguf_saved_ir, qui recharge ce
résultat par le chemin IR ordinaire et compare la génération).

On n'ajoute aucun outil : on importe l'openvino_genai qu'OVMS embarque (<moteur>/lib/python,
même version que le serveur qui servira le résultat), dans un processus à part, sur CPU.
Le résultat est ensuite importé comme n'importe quel modèle local (liens + graph.pbtxt).
"""
from __future__ import annotations

import os
import shutil
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

from .backend import Backend, attach_lines, human_size
from .config import DATA_DIR

CONVERTED_DIR = DATA_DIR / "converted"
READERS = [("Automatique (LEGACY, puis FRONTEND si refusé)", ""),
           ("LEGACY (llama, qwen2, qwen3)", "LEGACY"),
           ("FRONTEND (plus d'architectures, préversion)", "FRONTEND")]
OUTPUTS = ("openvino_model.xml", "openvino_model.bin", "openvino_tokenizer.xml",
           "openvino_detokenizer.xml")

# Variable qui porte le sys.path d'ovms-gui jusqu'au processus enfant (voir child_env).
SYSPATH_ENV = "OVMS_GUI_SYSPATH"
# Début commun des scripts enfants : le Python du moteur en tête, puis les chemins d'ovms-gui.
PRELUDE = (
    "import os, sys\n"
    "sys.path.insert(0, sys.argv[1])\n"
    "sys.path += [p for p in os.environ.get('" + SYSPATH_ENV + "', '').split(os.pathsep)\n"
    "             if p and p not in sys.path]\n"
)

# Exécuté par l'interpréteur d'ovms-gui, isolé (-I) : chemin du Python du moteur, GGUF, lecteur.
SCRIPT = PRELUDE + r"""
import openvino_genai as genai
print("GenAI", genai.get_version(), "| lecteur", sys.argv[3], flush=True)
props = {"enable_save_ov_model": True, "GGUF_READER": sys.argv[3]}
genai.LLMPipeline(sys.argv[2], "CPU", **props)
print("Conversion terminée.", flush=True)
"""


def child_env(env: QProcessEnvironment) -> QProcessEnvironment:
    """Transmet notre sys.path au processus enfant.

    Sous NixOS, le lanceur d'ovms-gui ajoute ses bibliothèques (numpy, transformers…) par
    site.addsitedir, dans le processus seulement : sys.executable relancé en -I ne les voit
    pas (« No module named 'numpy' », vu sur utu le 2026-12-12). -I ignore PYTHONPATH,
    d'où une variable à nous, relue par PRELUDE.
    """
    env.insert(SYSPATH_ENV, os.pathsep.join(p for p in sys.path if p))
    return env


def engine_python(ovms: str) -> Path | None:
    """Le dossier Python embarqué par un moteur OVMS (lib/python), s'il a openvino_genai."""
    if not ovms:
        return None
    root = Path(ovms).resolve().parent.parent
    path = root / "lib" / "python"
    return path if (path / "openvino_genai").is_dir() else None


def missing_python_deps() -> list[str]:
    """Modules dont l'openvino embarqué a besoin et que notre interpréteur n'a pas."""
    missing = []
    for mod in ("numpy",):
        try:
            __import__(mod)
        except ImportError:
            missing.append(mod)
    return missing


def mem_available() -> int:
    """Mémoire disponible (MemAvailable + swap libre), en octets ; 0 si inconnue."""
    try:
        info = dict(line.split(":", 1) for line in Path("/proc/meminfo").read_text().splitlines())
        kb = int(info["MemAvailable"].split()[0]) + int(info.get("SwapFree", "0 kB").split()[0])
        return kb * 1024
    except (OSError, KeyError, ValueError):
        return 0


def memory_warning(gguf: Path) -> str:
    """Avertissement si la conversion risque de manquer de mémoire ("" sinon).

    Mesuré sur utu le 2026-11-01 : un GGUF de 18 Go, ouvert par le lecteur FRONTEND, est
    monté à 28,2 Go de RAM + 18 Go de swap avant de planter. On demande au moins 2,5 fois
    la taille du fichier, ordre de grandeur et non garantie.
    """
    try:
        size = gguf.stat().st_size
    except OSError:
        return ""
    avail = mem_available()
    if avail and size * 2.5 > avail:
        return (f"Fichier de {human_size(size)} pour {human_size(avail)} de mémoire disponible "
                "(swap compris) : la conversion risque d'échouer ou de geler la machine "
                "(GGUF de 18 Go : 28 Go de RAM + 18 Go de swap, 2026-11-01).")
    return ""


class GgufConverter(QObject):
    """GGUF → dossier IR dans ~/.local/share/ovms-gui/converted/<nom>, puis import."""

    log = Signal(str)
    finished = Signal(bool, str)          # réussite, message

    def __init__(self, backend: Backend) -> None:
        super().__init__(backend)
        self.backend = backend
        self.proc: QProcess | None = None
        self._cancelled = False

    def running(self) -> bool:
        return self.proc is not None

    def convert(self, gguf: Path, name: str, reader: str = "", device: str = "") -> None:
        if self.proc is not None:
            return
        gguf = Path(gguf).expanduser().resolve()
        pydir = engine_python(self.backend.ovms or "")
        parts = Path(name).parts
        if not name or Path(name).is_absolute() or ".." in parts or not 1 <= len(parts) <= 2:
            return self.finished.emit(False, "Nom invalide : « modèle » ou « organisation/modèle ».")
        if not gguf.is_file() or gguf.suffix.lower() != ".gguf":
            return self.finished.emit(False, f"Pas un fichier .gguf : {gguf}")
        if pydir is None:
            return self.finished.emit(False, "Le moteur en service n'embarque pas openvino_genai "
                                             "(lib/python) : conversion impossible avec lui.")
        if missing := missing_python_deps():
            return self.finished.emit(False, "Il manque à ovms-gui : " + ", ".join(missing)
                                      + " (demandé par l'openvino d'OVMS).")
        if (self.backend.settings.repo / name).exists():
            return self.finished.emit(False, f"« {name} » existe déjà dans le dossier des modèles.")
        out = CONVERTED_DIR / name
        if out.exists():
            return self.finished.emit(False, f"{out} existe déjà (conversion précédente) : "
                                             "retirez-le ou choisissez un autre nom.")
        self.name, self.out, self.device, self.gguf, self.pydir = name, out, device, gguf, pydir
        self._cancelled = False
        try:
            out.mkdir(parents=True)
            # GenAI écrit à côté du chemin qu'on lui donne : un lien dans le dossier de sortie,
            # le GGUF d'origine n'est ni copié ni modifié.
            os.symlink(gguf, out / gguf.name)
        except OSError as e:
            self._cleanup()
            return self.finished.emit(False, str(e))
        self._start(reader or "LEGACY", auto=not reader)

    def _start(self, reader: str, auto: bool) -> None:
        self.reader, self.auto, self._fallback = reader, auto, False
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("OPENVINO_LOG_LEVEL", env.value("OPENVINO_LOG_LEVEL", "3"))
        proc.setProcessEnvironment(child_env(env))

        def line(text: str) -> None:
            if "GGUF_READER" in text and "FRONTEND" in text and reader == "LEGACY":
                self._fallback = True       # GenAI suggère lui-même le lecteur FRONTEND
            self.log.emit(text)
        attach_lines(proc, line)
        proc.finished.connect(self._done)
        proc.errorOccurred.connect(lambda e: e == QProcess.FailedToStart and self._done(-1, None))
        self.proc = proc
        self.log.emit(f"Conversion de {self.gguf.name} (lecteur {reader}, sur CPU)…")
        proc.start(sys.executable, ["-I", "-c", SCRIPT, str(self.pydir),
                                    str(self.out / self.gguf.name), reader])

    def cancel(self) -> None:
        if self.proc is not None:
            self._cancelled = True
            self.proc.kill()

    def _cleanup(self) -> None:
        shutil.rmtree(self.out, ignore_errors=True)
        parent = self.out.parent
        if parent != CONVERTED_DIR and parent.is_dir() and not any(parent.iterdir()):
            parent.rmdir()

    def _done(self, code: int, _status) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        proc.deleteLater()
        if self._cancelled:
            self._cleanup()
            return self.finished.emit(False, "Conversion annulée.")
        missing = [f for f in OUTPUTS if not (self.out / f).is_file()]
        if code != 0 or missing:
            if self.auto and self.reader == "LEGACY" and self._fallback:
                for f in OUTPUTS:
                    (self.out / f).unlink(missing_ok=True)
                self.log.emit("Le lecteur LEGACY ne connaît pas ce modèle : essai avec FRONTEND.")
                return self._start("FRONTEND", auto=True)
            self._cleanup()
            why = f"code {code}" if code != 0 else "fichiers absents : " + ", ".join(missing)
            return self.finished.emit(False, f"Échec de la conversion ({why}).")
        (self.out / self.gguf.name).unlink(missing_ok=True)   # le lien seulement
        ok, msg = self.backend.import_local(self.out, self.name, "text_generation", self.device)
        if not ok:
            return self.finished.emit(False, f"Converti dans {self.out}, mais l'import a échoué : {msg}")
        self.finished.emit(True, f"Converti et activé ({human_size(_dir_size(self.out))}, "
                                 f"lecteur {self.reader}). Le GGUF d'origine peut être retiré.")


def _dir_size(path: Path) -> int:
    return sum(f.stat().st_size for f in path.iterdir() if f.is_file())
