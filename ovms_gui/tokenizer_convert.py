"""Conversion du tokeniseur Hugging Face d'un modèle OpenVINO (openvino_tokenizer.xml).

OVMS ne sert un modèle de texte que s'il trouve openvino_tokenizer.xml et
openvino_detokenizer.xml à côté du modèle. Certains dépôts OpenVINO du Hub ne les ont pas,
alors qu'ils ont le tokenizer.json d'origine (vu le 2026-12-12 avec
citizeneric/Nanbeige4.1-3B-Heretic-openvino).

On n'ajoute aucun outil : le moteur en service embarque openvino_tokenizers (<moteur>/lib/python,
même version que le serveur qui lira le résultat) et son outil convert_tokenizer. On lance
cet outil tel quel (convert_hf_tokenizer, options par défaut + --with-detokenizer), dans un
processus à part, vers un dossier temporaire. Puis on vérifie avant d'installer quoi que ce
soit : sur des phrases témoins (français, anglais, code, emoji, CJK), les identifiants de
jetons d'OpenVINO doivent être ceux du tokeniseur Hugging Face, et le détokeniseur doit
rendre le même texte. Au moindre écart, rien n'est installé.

Il faut à notre interpréteur numpy, transformers et tokenizers : c'est convert_tokenizer qui
lit le tokeniseur d'origine par transformers.AutoTokenizer (sans trust_remote_code).
"""
from __future__ import annotations

import importlib.util
import shutil
import sys
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QProcessEnvironment, Signal

from .backend import Backend, attach_lines
from .gguf_convert import engine_python

OUTPUTS = ("openvino_tokenizer.xml", "openvino_tokenizer.bin",
           "openvino_detokenizer.xml", "openvino_detokenizer.bin")
SOURCES = ("tokenizer.json", "tokenizer_config.json", "tokenizer.model", "vocab.json")
MODELS = ("openvino_model.xml", "openvino_language_model.xml")
WORK = ".tokeniseur-en-cours"
DEPS = ("numpy", "transformers", "tokenizers")

# Exécuté par l'interpréteur d'ovms-gui, isolé (-I) : Python du moteur, modèle, sortie.
SCRIPT = r"""
import sys
sys.path.insert(0, sys.argv[1])
src, out = sys.argv[2], sys.argv[3]
from openvino_tokenizers.cli_tools.convert_tokenizer import convert_hf_tokenizer
import openvino_tokenizers
print("openvino_tokenizers", getattr(openvino_tokenizers, "__version__", "?"), flush=True)
sys.argv = ["convert_tokenizer", src, "--with-detokenizer", "-o", out]
convert_hf_tokenizer()
print("Conversion terminée, vérification…", flush=True)

import numpy as np
import openvino as ov
from transformers import AutoTokenizer
hf = AutoTokenizer.from_pretrained(src)
core = ov.Core()
tok = core.compile_model(out + "/openvino_tokenizer.xml", "CPU")
det = core.compile_model(out + "/openvino_detokenizer.xml", "CPU")
SAMPLES = [
    "Bonjour, où est l'hôtel ? « Déjà-vu », c'était l'été.",
    "The quick brown fox jumps over the lazy dog.",
    "def f(x):\n    return {'a': [1, 2.5, -3]}  # commentaire\n",
    "Emoji 🚀🔥 et symboles ½ € ∑ → ✓",
    "日本語のテキストと中文混合 with English",
    "   espaces en tête et\ttabulations\n\nlignes vides",
    "1234567890 3.14159 2026-12-12 0xFF",
]
bad = 0
for s in SAMPLES:
    ref = list(hf(s)["input_ids"])
    got = tok([s])["input_ids"][0].tolist()
    back = det(np.array([got], dtype=np.int64))["string_output"][0]
    want = hf.decode(ref, skip_special_tokens=True)
    if ref != got:
        bad += 1
        print("ÉCART jetons :", repr(s[:40]), "HF", ref[:12], "OV", got[:12], flush=True)
    elif back != want:
        bad += 1
        print("ÉCART texte :", repr(want[:60]), "≠", repr(back[:60]), flush=True)
print(f"VERIF {len(SAMPLES) - bad}/{len(SAMPLES)}", flush=True)
sys.exit(3 if bad else 0)
"""


def needs_tokenizer(path: Path) -> bool:
    """Modèle OpenVINO de texte sans tokeniseur converti, mais avec celui d'origine."""
    path = Path(path)
    return (not (path / "openvino_tokenizer.xml").exists()
            and any((path / f).exists() for f in MODELS)
            and any((path / f).exists() for f in SOURCES))


def missing_python_deps() -> list[str]:
    return [m for m in DEPS if importlib.util.find_spec(m) is None]


class TokenizerConverter(QObject):
    """tokenizer.json d'un modèle installé → openvino_(de)tokenizer.xml à côté, vérifiés."""

    log = Signal(str)
    finished = Signal(bool, str)          # réussite, message

    def __init__(self, backend: Backend) -> None:
        super().__init__(backend)
        self.backend = backend
        self.proc: QProcess | None = None
        self._cancelled = False
        self.script = SCRIPT                 # remplaçable par les tests

    def running(self) -> bool:
        return self.proc is not None

    def convert(self, path: Path) -> None:
        if self.proc is not None:
            return
        path = Path(path)
        pydir = engine_python(self.backend.ovms or "")
        if not needs_tokenizer(path):
            return self.finished.emit(False, "Ce modèle a déjà son tokeniseur OpenVINO, ou n'a pas "
                                             "de tokeniseur d'origine (tokenizer.json) à convertir.")
        if pydir is None:
            return self.finished.emit(False, "Le moteur en service n'embarque pas openvino_tokenizers "
                                             "(lib/python) : conversion impossible avec lui.")
        if missing := missing_python_deps():
            return self.finished.emit(False, "Il manque à ovms-gui : " + ", ".join(missing)
                                      + " (demandé par convert_tokenizer d'OpenVINO).")
        self.path, self.work = path, path / WORK
        self._cancelled = False
        shutil.rmtree(self.work, ignore_errors=True)       # reste d'un essai interrompu
        try:
            self.work.mkdir()
        except OSError as e:
            return self.finished.emit(False, str(e))
        proc = QProcess(self)
        proc.setProcessChannelMode(QProcess.MergedChannels)
        env = QProcessEnvironment.systemEnvironment()
        env.insert("OPENVINO_LOG_LEVEL", env.value("OPENVINO_LOG_LEVEL", "3"))
        env.insert("HF_HUB_OFFLINE", "1")                  # tout est sur le disque
        proc.setProcessEnvironment(env)
        # transformers peut demander « run the custom code? [y/N] » : entrée fermée = non,
        # jamais de blocage ni de code distant (vu avec le tokeniseur de lfm3-vl).
        proc.setStandardInputFile(QProcess.nullDevice())
        attach_lines(proc, self.log.emit)
        proc.finished.connect(self._done)
        proc.errorOccurred.connect(lambda e: e == QProcess.FailedToStart and self._done(-1, None))
        self.proc = proc
        self.log.emit(f"Conversion du tokeniseur de {path.name} (sur CPU)…")
        proc.start(sys.executable, ["-I", "-c", self.script, str(pydir), str(path), str(self.work)])

    def cancel(self) -> None:
        if self.proc is not None:
            self._cancelled = True
            self.proc.kill()

    def _done(self, code: int, _status) -> None:
        proc, self.proc = self.proc, None
        if proc is None:
            return
        proc.deleteLater()
        try:
            if self._cancelled:
                return self.finished.emit(False, "Conversion annulée.")
            missing = [f for f in OUTPUTS if not (self.work / f).is_file()]
            if code == 3:
                return self.finished.emit(False, "Tokeniseur converti, mais il ne donne pas les mêmes "
                                                 "jetons ou le même texte que l'original : rien n'est "
                                                 "installé (détails dans le journal ci-dessus).")
            if code != 0 or missing:
                why = f"code {code}" if code != 0 else "fichiers absents : " + ", ".join(missing)
                return self.finished.emit(False, f"Échec de la conversion ({why}).")
            if taken := [f for f in OUTPUTS if (self.path / f).exists()]:
                return self.finished.emit(False, "Déjà présents dans le modèle : " + ", ".join(taken))
            for f in OUTPUTS:
                (self.work / f).rename(self.path / f)
            self.finished.emit(True, "Tokeniseur converti, vérifié et installé. Redémarrez le serveur "
                                     "(ou désactivez puis réactivez le modèle) pour qu'OVMS le serve.")
        finally:
            shutil.rmtree(self.work, ignore_errors=True)
