"""Installation et contrôle des moteurs OVMS (la partie Qt de engines.py).

Déroulé d'une installation, asynchrone et annulable ; rien ne touche au moteur en service :
  1. empreinte .sha256 publiée à côté de l'archive ;
  2. nix-build de la recette du système (/etc/ovms-gui/engine.nix), qui télécharge,
     vérifie l'empreinte, corrige les binaires et pose le lanceur (level-zero, pilotes) ;
  3. témoin : le nouveau moteur, lancé à vide sur un port libre, doit annoncer au moins les
     périphériques que voit le moteur du système (« Available devices… »), sinon refus ;
  4. enregistrement. L'activation reste un geste explicite (page Moteur).
"""

from __future__ import annotations

import json
import shutil
import tempfile
import time
from pathlib import Path

from PySide6.QtCore import QObject, QProcess, QTimer, QUrl, Signal
from PySide6.QtNetwork import QNetworkAccessManager, QNetworkReply, QNetworkRequest

from . import engines
from .backend import attach_lines, present_devices


def _get(nam: QNetworkAccessManager, url: str, timeout_ms: int = 20000) -> QNetworkReply:
    req = QNetworkRequest(QUrl(url))
    req.setTransferTimeout(timeout_ms)
    req.setAttribute(QNetworkRequest.RedirectPolicyAttribute,
                     QNetworkRequest.NoLessSafeRedirectPolicy)
    return nam.get(req)


class DeviceProbe(QObject):
    """Lance un binaire ovms sur une configuration vide, lit « Available devices », l'arrête."""
    done = Signal(object, str)          # set[str] | None, 20 dernières lignes du journal

    def __init__(self, binary: str, env=None, timeout_ms: int = 90000,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.tmp: Path | None = Path(tempfile.mkdtemp(prefix="ovms-gui-sonde-"))
        (self.tmp / "config.json").write_text('{"model_config_list": []}', encoding="utf-8")
        self.devices: set[str] | None = None
        self.tail: list[str] = []
        self.p = QProcess(self)
        self.p.setProcessChannelMode(QProcess.MergedChannels)
        if env is not None:
            self.p.setProcessEnvironment(env)
        attach_lines(self.p, self._line)
        self.p.finished.connect(self._end)
        self.p.errorOccurred.connect(lambda e: e == QProcess.FailedToStart and (
            self.tail.append(self.p.errorString()), self._end()))
        self.timer = QTimer(self, singleShot=True, interval=timeout_ms)
        self.timer.timeout.connect(self.p.kill)
        self.timer.start()
        self.p.start(binary, ["--rest_port", str(engines.free_port()),
                              "--rest_bind_address", "127.0.0.1",
                              "--config_path", str(self.tmp / "config.json"),
                              "--log_level", "INFO"])

    def _line(self, line: str) -> None:
        self.tail = (self.tail + [line])[-20:]
        d = engines.parse_devices(line)
        if d is not None and self.devices is None:
            self.devices = d
            self.p.terminate()

    def cancel(self) -> None:
        if self.p.state() != QProcess.NotRunning:
            self.p.kill()

    def _end(self, *_args) -> None:
        if self.tmp is None:
            return
        self.timer.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)
        self.tmp = None
        self.done.emit(self.devices, "\n".join(self.tail))


class Catalog(QObject):
    """Versions publiées : releases GitHub et builds hebdomadaires."""
    ready = Signal(list, str)           # list[engines.Build], erreur éventuelle

    def __init__(self, nam: QNetworkAccessManager, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.nam = nam
        self._pending = 0
        self._builds: list[engines.Build] = []
        self._errors: list[str] = []

    def refresh(self) -> None:
        if self._pending:
            return
        self._builds, self._errors, self._pending = [], [], 2
        for url, parse in ((engines.RELEASES_API, engines.releases),
                           (engines.FILETREE_URL, engines.weekly_builds)):
            reply = _get(self.nam, url, 60000)
            reply.finished.connect(lambda r=reply, f=parse: self._done(r, f))

    def _done(self, reply: QNetworkReply, parse) -> None:
        if reply.error() != QNetworkReply.NoError:
            self._errors.append(f"{reply.url().host()} : {reply.errorString()}")
        else:
            try:
                self._builds += parse(json.loads(bytes(reply.readAll()).decode("utf-8")))
            except (ValueError, TypeError, AttributeError) as e:
                self._errors.append(f"{reply.url().host()} : réponse illisible ({e})")
        reply.deleteLater()
        self._pending -= 1
        if not self._pending:
            self.ready.emit(self._builds, " ; ".join(self._errors))


class EngineInstaller(QObject):
    step = Signal(int, str)             # numéro d'étape (1-4), libellé
    log = Signal(str)
    finished = Signal(bool, str)        # succès, message

    STEPS = ["Empreinte", "Construction Nix", "Contrôle des périphériques", "Enregistrement"]

    def __init__(self, backend, parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.backend = backend
        self.nam = backend.nam
        self.build: engines.Build | None = None
        self.sha = ""
        self.proc: QProcess | None = None
        self.probe: DeviceProbe | None = None
        self.required: set[str] = set()
        self._reply: QNetworkReply | None = None
        self._cancelled = False
        self._ver: QProcess | None = None
        self._ver_timer = QTimer(self, singleShot=True, interval=15000)
        self._ver_timer.timeout.connect(lambda: self._ver and self._ver.kill())
        self.log.connect(lambda line: backend.write_log("moteur", line))

    def running(self) -> bool:
        return self.build is not None

    def install(self, build: engines.Build) -> None:
        if self.running():
            return
        if not engines.builder_available():
            self.finished.emit(False, f"Installation impossible : {engines.BUILDER} ou nix-build absent.")
            return
        self.build, self._cancelled = build, False
        self.step.emit(1, self.STEPS[0])
        self.log.emit(f"Empreinte : {build.sha256_url}")
        self._reply = _get(self.nam, build.sha256_url)
        self._reply.finished.connect(self._on_sha)

    def cancel(self) -> None:
        self._cancelled = True
        if self._reply is not None:
            self._reply.abort()
        if self.proc is not None:
            self.proc.terminate()
        if self.probe is not None:
            self.probe.cancel()
        if self._ver is not None:
            self._ver.kill()

    def _finish(self, ok: bool, message: str) -> None:
        if not ok and self.sha and not engines.get(engines.engine_id(self.sha)):
            engines.remove(engines.engine_id(self.sha))     # lien de construction orphelin
        self.build, self.sha, self.proc, self.probe = None, "", None, None
        self.log.emit(message)
        self.finished.emit(ok, message)

    def _on_sha(self) -> None:
        reply, self._reply = self._reply, None
        reply.deleteLater()
        if self._cancelled:
            return self._finish(False, "Installation annulée.")
        if reply.error() != QNetworkReply.NoError:
            return self._finish(False, f"Empreinte introuvable : {reply.errorString()}")
        try:
            self.sha = engines.parse_sha256(bytes(reply.readAll()).decode("utf-8", "replace"))
        except ValueError as e:
            return self._finish(False, f"Empreinte : {e}")
        eid = engines.engine_id(self.sha)
        if engines.get(eid):
            self.sha = ""            # ne pas retirer l'existant dans _finish
            return self._finish(False, f"Ce moteur est déjà installé ({eid}).")
        self.step.emit(2, self.STEPS[1])
        engines.ENGINES_DIR.mkdir(parents=True, exist_ok=True)
        args = engines.nix_build_args(self.build, self.sha)
        self.log.emit("$ nix-build " + " ".join(args))
        self.proc = QProcess(self)
        self.proc.setProcessChannelMode(QProcess.MergedChannels)
        attach_lines(self.proc, self.log.emit)
        self.proc.finished.connect(self._on_built)
        self.proc.errorOccurred.connect(lambda e: e == QProcess.FailedToStart and self._finish(
            False, f"nix-build introuvable : {self.proc.errorString()}"))
        self.proc.start("nix-build", args)

    def _on_built(self, code: int, _status) -> None:
        if self.proc is None:
            return
        if self._cancelled:
            return self._finish(False, "Installation annulée.")
        binary = engines.ENGINES_DIR / engines.engine_id(self.sha) / "bin" / "ovms"
        if code != 0 or not binary.is_file():
            return self._finish(False, f"La construction Nix a échoué (code {code}) : voir le journal.")
        self.step.emit(3, self.STEPS[2])
        system = engines.resolve(engines.SYSTEM)
        if system:
            self.log.emit("Référence : périphériques vus par le moteur du système…")
            self._start_probe(system, self._on_reference)
        else:
            self._on_reference(present_devices(), "")

    def _start_probe(self, binary: str, slot) -> None:
        self.probe = DeviceProbe(binary, self.backend._env(), parent=self)
        self.probe.done.connect(slot)

    def _on_reference(self, devices, _tail: str) -> None:
        if self._cancelled:
            return self._finish(False, "Installation annulée.")
        self.required = set(devices or {"CPU"})
        self.log.emit("Attendus : " + ", ".join(sorted(self.required)))
        binary = str(engines.ENGINES_DIR / engines.engine_id(self.sha) / "bin" / "ovms")
        self._start_probe(binary, self._on_probe)

    def _on_probe(self, devices, tail: str) -> None:
        if self._cancelled:
            return self._finish(False, "Installation annulée.")
        seen = set(devices or ())
        self.log.emit("Vus par le nouveau moteur : " + (", ".join(sorted(seen)) or "aucune ligne « Available devices »"))
        if devices is None or not self.required <= seen:
            missing = ", ".join(sorted(self.required - seen)) or "?"
            return self._finish(False, f"Refusé : {missing} manquant(s) pour ce moteur.\n{tail}")
        self.step.emit(4, self.STEPS[3])
        self._seen = sorted(seen)
        binary = engines.ENGINES_DIR / engines.engine_id(self.sha) / "bin" / "ovms"
        # --version en asynchrone : waitForFinished figeait la fenêtre (et la barre) jusqu'à 15 s.
        self._ver = QProcess(self)
        self._ver.finished.connect(self._on_version)
        self._ver.errorOccurred.connect(lambda e: e == QProcess.FailedToStart and self._on_version())
        self._ver.start(str(binary), ["--version"])
        self._ver_timer.start()

    def _on_version(self, *_args) -> None:
        p, self._ver = self._ver, None
        if p is None:
            return
        self._ver_timer.stop()
        lines = bytes(p.readAllStandardOutput()).decode("utf-8", "replace").strip().splitlines()
        version = lines[0] if lines else ""
        p.deleteLater()
        if self._cancelled:
            return self._finish(False, "Installation annulée.")
        e = engines.Engine(id=engines.engine_id(self.sha), channel=self.build.channel,
                           build=self.build.name, url=self.build.url, sha256=self.sha,
                           version=version, devices=self._seen)
        engines.register(e)
        label = e.label
        self.sha = ""
        self._finish(True, f"{label} installé ({', '.join(e.devices)}). Pas encore utilisé : "
                           "choisissez-le dans la liste quand vous le voulez.")


class ModelTrial(QObject):
    """Essai d'un moteur sur les modèles activés : instance à part, port libre, vrai config.json.
    Rapporte les modèles servis et ceux qui ne chargent pas (lignes d'erreur du journal)."""
    progress = Signal(str)
    finished = Signal(dict, str)        # nom -> "ok" | message d'erreur ; message global

    def __init__(self, backend, binary: str, cache: Path, timeout_s: int = 600,
                 parent: QObject | None = None) -> None:
        super().__init__(parent)
        self.backend = backend
        self.wanted = sorted(backend.enabled_names())
        self.errors: dict[str, str] = {}
        self.served: set[str] = set()
        self.port = engines.free_port()
        self.t0 = time.monotonic()
        self.timeout_s = timeout_s
        self._done = False
        self.p = QProcess(self)
        self.p.setProcessChannelMode(QProcess.MergedChannels)
        self.p.setProcessEnvironment(backend._env())
        self.p.setWorkingDirectory(str(backend.settings.repo))
        attach_lines(self.p, self._line)
        self.p.finished.connect(lambda *_: self._end("Le moteur s'est arrêté pendant l'essai."))
        self.timer = QTimer(self, interval=2000)
        self.timer.timeout.connect(self._poll)
        cache.mkdir(parents=True, exist_ok=True)
        self.p.start(binary, ["--rest_port", str(self.port), "--rest_bind_address", "127.0.0.1",
                              "--config_path", str(backend.settings.config_json),
                              "--cache_dir", str(cache), "--log_level", "INFO"])
        self.timer.start()

    def _line(self, line: str) -> None:
        self.backend.write_log("essai", line)
        low = line.lower()
        if "error" in low or "failed" in low:
            for name in self.wanted:
                if name in line and name not in self.errors:
                    self.errors[name] = line.split("]")[-1].strip()[:300]

    def _poll(self) -> None:
        elapsed = int(time.monotonic() - self.t0)
        self.progress.emit(f"{len(self.served)}/{len(self.wanted)} modèles prêts · {elapsed} s")
        if elapsed > self.timeout_s:
            return self._end(f"Délai de {self.timeout_s} s dépassé.")
        req = QNetworkRequest(QUrl(f"http://127.0.0.1:{self.port}/v3/models"))
        req.setTransferTimeout(1500)
        r = self.backend.nam.get(req)
        r.finished.connect(lambda: self._on_models(r))

    def _on_models(self, r: QNetworkReply) -> None:
        if r.error() == QNetworkReply.NoError:
            try:
                self.served = {m["id"] for m in json.loads(bytes(r.readAll()).decode()).get("data", [])}
            except (ValueError, KeyError, TypeError, AttributeError):
                pass
        r.deleteLater()
        if all(n in self.served or n in self.errors for n in self.wanted):
            self._end("")

    def cancel(self) -> None:
        self._end("Essai annulé.")

    def _end(self, message: str) -> None:
        if self._done:
            return
        self._done = True
        self.timer.stop()
        if self.p.state() != QProcess.NotRunning:
            self.p.finished.disconnect()
            self.p.terminate()
            if not self.p.waitForFinished(15000):
                self.p.kill()
        result = {n: "ok" if n in self.served else self.errors.get(n, "non chargé")
                  for n in self.wanted}
        self.finished.emit(result, message)
