"""Page Moteur : moteur en service, moteurs installés, versions disponibles, installation."""

from __future__ import annotations

import shutil

from PySide6.QtCore import Qt, QUrl
from PySide6.QtGui import QDesktopServices
from PySide6.QtWidgets import (QAbstractItemView, QGroupBox, QHBoxLayout, QHeaderView,
                               QInputDialog, QLabel, QMessageBox, QPlainTextEdit, QProgressBar,
                               QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import engines
from .backend import Backend, dir_size, human_size, present_devices
from .engine_installer import Catalog, DeviceProbe, EngineInstaller, ModelTrial
from .pages import browse_executable

NIGHTLY_NOTE = ("OVMS publie des releases et des builds hebdomadaires (« weekly ») ; il n'a pas de "
                "nightly. Les nightlies d'OpenVINO ne contiennent que le moteur d'inférence et ne "
                "peuvent pas remplacer celui qu'OVMS embarque. Les pilotes GPU/NPU et le chargeur "
                "level-zero appartiennent au système (horde, puis nixos-rebuild switch).")
RISK_NOTE = ("⚠ Un autre moteur peut refuser des modèles déjà convertis (TranslateGemma en 2026.5) ou "
             "être plus lent (Whisper sur NPU, 5× en 2026.5.0) : essayez les modèles avant de "
             "l'utiliser. Le contrôle vérifie les périphériques et le chargement, pas la vitesse. "
             "Les services du système ne changent jamais de moteur.")


def _item(text: str, data=None) -> QTableWidgetItem:
    it = QTableWidgetItem(text)
    it.setFlags(Qt.ItemIsEnabled | Qt.ItemIsSelectable)
    if data is not None:
        it.setData(Qt.UserRole, data)
    return it


class EnginePage(QWidget):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.installer = EngineInstaller(backend, self)
        self.catalog = Catalog(backend.nam, self)
        self.probe: DeviceProbe | None = None
        self.trial: ModelTrial | None = None
        self.builds: list[engines.Build] = []

        # ---- en service --------------------------------------------------------
        self.current = QLabel()
        self.current.setWordWrap(True)
        self.current.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.devices = QLabel()
        self.devices.setAccessibleName("Périphériques vus par le serveur")
        self.check_btn = QPushButton("Vérifier les périphériques")
        self.check_btn.setToolTip("Lance le moteur à vide sur un port libre et lit les périphériques qu'il voit")
        self.check_btn.clicked.connect(self.check_devices)
        self.cache = QLabel()
        self.cache_btn = QPushButton("Vider le cache")
        self.cache_btn.clicked.connect(self.clear_cache)
        drivers = QLabel("Pilotes GPU/NPU et chargeur level-zero : ceux du système, jamais modifiés ici.")
        drivers.setObjectName("meta")
        r1 = QHBoxLayout()
        r1.addWidget(self.devices, 1)
        r1.addWidget(self.check_btn)
        r2 = QHBoxLayout()
        r2.addWidget(self.cache, 1)
        r2.addWidget(self.cache_btn)
        cur_box = QGroupBox("En service")
        cv = QVBoxLayout(cur_box)
        cv.addWidget(self.current)
        cv.addLayout(r1)
        cv.addLayout(r2)
        cv.addWidget(drivers)

        # ---- moteurs installés -------------------------------------------------
        self.table = QTableWidget(0, 4)
        self.table.setHorizontalHeaderLabels(["Moteur", "Version", "Périphériques", "Installé le"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 4):
            self.table.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setAccessibleName("Moteurs installés")
        self.table.itemSelectionChanged.connect(self._update_buttons)
        self.table.setMaximumHeight(self.fontMetrics().lineSpacing() * 9)
        self.use_btn = QPushButton("Utiliser")
        self.use_btn.clicked.connect(self.use_selected)
        self.trial_btn = QPushButton("Essayer les modèles")
        self.trial_btn.setToolTip("Charge les modèles activés avec ce moteur, sur un port à part")
        self.trial_btn.clicked.connect(self.trial_selected)
        self.remove_btn = QPushButton("Retirer…")
        self.remove_btn.clicked.connect(self.remove_selected)
        self.custom_btn = QPushButton("Autre exécutable…")
        self.custom_btn.clicked.connect(self.use_custom)
        self.back_btn = QPushButton("Revenir au précédent")
        self.back_btn.clicked.connect(lambda: self.switch(self.backend.settings["previous_engine"]))
        self.system_btn = QPushButton("Revenir à l'OVMS du système")
        self.system_btn.clicked.connect(lambda: self.switch(engines.SYSTEM))
        b = QHBoxLayout()
        for w in (self.use_btn, self.trial_btn, self.remove_btn):
            b.addWidget(w)
        b.addStretch(1)
        for w in (self.custom_btn, self.back_btn, self.system_btn):
            b.addWidget(w)
        inst_box = QGroupBox("Moteurs")
        iv = QVBoxLayout(inst_box)
        iv.addWidget(self.table)
        iv.addLayout(b)

        # ---- disponibles -------------------------------------------------------
        self.avail = QTableWidget(0, 3)
        self.avail.setHorizontalHeaderLabels(["Version", "Canal", "Publiée le"])
        self.avail.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for c in (1, 2):
            self.avail.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.avail.verticalHeader().hide()
        self.avail.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.avail.setSelectionMode(QAbstractItemView.SingleSelection)
        self.avail.setAccessibleName("Versions disponibles")
        self.avail.itemSelectionChanged.connect(self._update_buttons)
        self.refresh_btn = QPushButton("Actualiser")
        self.refresh_btn.clicked.connect(self.refresh_catalog)
        self.notes_btn = QPushButton("Notes de version")
        self.notes_btn.clicked.connect(self.open_notes)
        self.precise_btn = QPushButton("Version précise…")
        self.precise_btn.clicked.connect(self.install_precise)
        self.install_btn = QPushButton("Installer")
        self.install_btn.clicked.connect(self.install_selected)
        self.builder_note = QLabel()
        self.builder_note.setObjectName("banner")
        self.builder_note.setWordWrap(True)
        notes = QLabel(NIGHTLY_NOTE + "\n" + RISK_NOTE)
        notes.setObjectName("meta")
        notes.setWordWrap(True)
        a = QHBoxLayout()
        a.addWidget(self.refresh_btn)
        a.addWidget(self.notes_btn)
        a.addStretch(1)
        a.addWidget(self.precise_btn)
        a.addWidget(self.install_btn)
        avail_box = QGroupBox("Versions disponibles")
        av = QVBoxLayout(avail_box)
        av.addWidget(self.builder_note)
        av.addWidget(self.avail, 1)
        av.addLayout(a)
        av.addWidget(notes)

        # ---- tâche en cours ----------------------------------------------------
        self.task_label = QLabel()
        self.task_bar = QProgressBar()
        self.task_bar.setRange(0, 0)
        self.task_bar.setAccessibleName("Progression de la tâche moteur")
        self.task_cancel = QPushButton("Annuler")
        self.task_cancel.clicked.connect(self.cancel_task)
        self.task_log = QPlainTextEdit(readOnly=True)
        self.task_log.setMaximumBlockCount(3000)
        self.task_log.setPlaceholderText("Journal de l'installation ou de l'essai")
        t = QHBoxLayout()
        t.addWidget(self.task_label)
        t.addWidget(self.task_bar, 1)
        t.addWidget(self.task_cancel)
        self.task_box = QGroupBox("Tâche en cours")
        tv = QVBoxLayout(self.task_box)
        tv.addLayout(t)
        tv.addWidget(self.task_log, 1)
        self.task_box.setVisible(False)

        lay = QVBoxLayout(self)
        lay.addWidget(cur_box)
        lay.addWidget(inst_box)
        lay.addWidget(avail_box, 1)
        lay.addWidget(self.task_box, 1)

        self.installer.step.connect(lambda n, label: self.task_label.setText(
            f"Étape {n}/{len(EngineInstaller.STEPS)} : {label}"))
        self.installer.log.connect(self.task_log.appendPlainText)
        self.installer.finished.connect(self._on_installed)
        self.catalog.ready.connect(self._on_catalog)
        backend.state_changed.connect(lambda _s: self.refresh())
        backend.devices_changed.connect(lambda _d: self.refresh())
        self._catalog_loaded = False
        self.refresh()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.refresh()
        if not self._catalog_loaded:          # aucune requête réseau avant l'ouverture de la page
            self._catalog_loaded = True
            self.refresh_catalog()

    # ------------------------------------------------------------------ affichage
    def busy(self) -> bool:
        return self.installer.running() or self.trial is not None or self.probe is not None

    def refresh(self) -> None:
        s = self.backend.settings
        exe = self.backend.ovms
        desc = engines.describe(s["engine"], s["ovms_bin"])
        if exe:
            version = self.backend.version() or "version inconnue"
            self.current.setText(f"<b>{desc}</b> · {version}<br><span>{exe}</span>")
        else:
            self.current.setText(f"<b>{desc}</b> : <span style='color:#f85149'>introuvable</span>. "
                                 "Choisissez un moteur ci-dessous.")
        seen = self.backend.devices
        if seen is None:
            self.devices.setText("Périphériques : (serveur arrêté : « Vérifier » pour les lire)")
        else:
            chips = [f"✓ {d}" for d in sorted(seen)]
            chips += [f"✗ {d} absent" for d in sorted(self.backend.missing_devices())]
            self.devices.setText("Périphériques vus par le serveur : " + "   ".join(chips))
        cache = engines.cache_dir(s["engine"])
        self.cache.setText(f"Cache de compilation de ce moteur : "
                           f"{human_size(dir_size(cache)) if cache.is_dir() else 'vide'}")

        self.table.setRowCount(0)
        rows = [(engines.SYSTEM, "Système (horde)", shutil.which("ovms") and "PATH" or "absent", "", "")]
        rows += [(e.id, e.label, e.version or e.build, ", ".join(e.devices), e.installed)
                 for e in engines.installed()]
        if s["engine"] == engines.CUSTOM or s["ovms_bin"]:
            rows.append((engines.CUSTOM, "Exécutable choisi", s["ovms_bin"] or "(aucun)", "", ""))
        for row, (eid, label, version, devs, date) in enumerate(rows):
            self.table.insertRow(row)
            mark = "● " if eid == s["engine"] else "○ "
            self.table.setItem(row, 0, _item(mark + label, eid))
            for col, text in enumerate((version, devs, date), start=1):
                self.table.setItem(row, col, _item(text))
        avail = engines.builder_available()
        self.builder_note.setVisible(not avail)
        self.builder_note.setText(
            f"Installation indisponible : la recette Nix du système ({engines.BUILDER}) ou nix-build "
            "est absent. Elle est fournie par horde (module ovms-gui) ; aucun autre moyen n'est "
            "proposé, une archive Ubuntu ne fonctionne pas telle quelle sous NixOS.")
        self._update_buttons()

    def _selected_engine(self) -> str:
        items = self.table.selectedItems()
        return items[0].data(Qt.UserRole) if items else ""

    def _selected_build(self) -> engines.Build | None:
        items = self.avail.selectedItems()
        if not items:
            return None
        row = items[0].row()
        return self.builds[row] if 0 <= row < len(self.builds) else None

    def _update_buttons(self) -> None:
        s = self.backend.settings
        eid = self._selected_engine()
        busy = self.busy()
        self.use_btn.setEnabled(bool(eid) and eid != s["engine"] and not busy)
        managed = eid not in ("", engines.SYSTEM, engines.CUSTOM)
        self.trial_btn.setEnabled(bool(eid) and not busy)
        self.remove_btn.setEnabled(managed and eid != s["engine"] and not busy)
        self.back_btn.setEnabled(bool(s["previous_engine"]) and s["previous_engine"] != s["engine"]
                                 and not busy)
        self.system_btn.setEnabled(s["engine"] != engines.SYSTEM and not busy)
        self.check_btn.setEnabled(self.backend.ovms is not None and not busy)
        self.install_btn.setEnabled(self._selected_build() is not None and engines.builder_available()
                                    and not busy)
        self.precise_btn.setEnabled(engines.builder_available() and not busy)
        self.notes_btn.setEnabled(self._selected_build() is not None)

    # ------------------------------------------------------------------ catalogue
    def refresh_catalog(self) -> None:
        self.refresh_btn.setEnabled(False)
        self.refresh_btn.setText("Actualisation…")
        self.catalog.refresh()

    def _on_catalog(self, builds: list, error: str) -> None:
        self.refresh_btn.setEnabled(True)
        self.refresh_btn.setText("Actualiser")
        installed = {(e.channel, e.build) for e in engines.installed()}
        current = self.backend.version()
        self.builds = builds
        self.avail.setRowCount(len(builds))
        for row, b in enumerate(builds):
            label = b.name
            if (b.channel, b.name) in installed:
                label += "  (installé)"
            elif b.version and current and engines.major(b.version) > engines.major(current.split()[-1]):
                label += "  ⚠ nouvelle version majeure"
            self.avail.setItem(row, 0, _item(label))
            self.avail.setItem(row, 1, _item("Release" if b.channel == "release" else "Weekly"))
            self.avail.setItem(row, 2, _item(b.date))
        if error:
            self.task_log.appendPlainText(f"Liste des versions incomplète : {error}")
        self._update_buttons()

    def open_notes(self) -> None:
        b = self._selected_build()
        if b:
            QDesktopServices.openUrl(QUrl(b.changelog_url))

    # ---------------------------------------------------------------- installation
    def _start_task(self, label: str) -> None:
        self.task_log.clear()
        self.task_label.setText(label)
        self.task_bar.setRange(0, 0)
        self.task_cancel.setEnabled(True)
        self.task_box.setVisible(True)
        self._update_buttons()

    def _end_task(self, ok: bool, message: str) -> None:
        self.task_label.setText(("✓ " if ok else "✗ ") + message.splitlines()[0] if message else "")
        self.task_bar.setRange(0, 1)
        self.task_bar.setValue(1)
        self.task_cancel.setEnabled(False)
        self.refresh()

    def install_selected(self) -> None:
        b = self._selected_build()
        if b:
            self._start_task(f"Installation de {b.name}")
            self.installer.install(b)

    def install_precise(self) -> None:
        text, ok = QInputDialog.getText(self, "Version précise",
                                        "Release (« v2026.5.1 ») ou weekly (« 2027.0.0.497e7953c ») :")
        if not ok or not text.strip():
            return
        try:
            b = engines.build_from_text(text)
        except ValueError as e:
            QMessageBox.warning(self, "Version précise", str(e))
            return
        self._start_task(f"Installation de {b.name}")
        self.installer.install(b)

    def _on_installed(self, ok: bool, message: str) -> None:
        self._end_task(ok, message)
        if len(engines.installed()) > engines.MAX_INSTALLED:
            self.task_log.appendPlainText(
                f"Plus de {engines.MAX_INSTALLED} moteurs installés : pensez à retirer les anciens "
                "(chacun occupe plusieurs centaines de Mo dans le magasin Nix).")

    def cancel_task(self) -> None:
        if self.installer.running():
            self.installer.cancel()
        if self.trial is not None:
            self.trial.cancel()
        if self.probe is not None:
            self.probe.cancel()

    # -------------------------------------------------------------- vérifications
    def check_devices(self) -> None:
        exe = self.backend.ovms
        if not exe:
            return
        self._start_task("Contrôle des périphériques…")
        self.probe = DeviceProbe(exe, self.backend._env(), parent=self)
        self.probe.done.connect(self._on_checked)

    def _on_checked(self, devices, tail: str) -> None:
        self.probe = None
        if tail:
            self.task_log.appendPlainText(tail)
        if devices is None:
            return self._end_task(False, "Aucune ligne « Available devices » : le moteur n'a pas démarré.")
        missing = present_devices() - devices
        msg = "Vus : " + ", ".join(sorted(devices))
        if missing:
            msg += f" ; absents alors que la machine les a : {', '.join(sorted(missing))}"
        self._end_task(not missing, msg)

    def trial_selected(self) -> None:
        eid = self._selected_engine()
        exe = engines.resolve(eid, self.backend.settings["ovms_bin"])
        if not exe:
            QMessageBox.warning(self, "Essayer les modèles", "Ce moteur est introuvable.")
            return
        if self.backend.is_managed():
            answer = QMessageBox.question(
                self, "Essayer les modèles",
                "Le serveur sera arrêté pendant l'essai (les modèles ne tiennent pas deux fois "
                "sur le GPU et le NPU). Continuer ?")
            if answer != QMessageBox.Yes:
                return
            self.backend.stop()
        self._start_task("Essai des modèles…")
        self.trial = ModelTrial(self.backend, exe, engines.cache_dir(eid), parent=self)
        self.trial.progress.connect(self.task_label.setText)
        self.trial.finished.connect(self._on_trial)

    def _on_trial(self, result: dict, message: str) -> None:
        self.trial = None
        for name, status in result.items():
            self.task_log.appendPlainText(f"{'✓' if status == 'ok' else '✗'} {name}"
                                          + ("" if status == "ok" else f" : {status}"))
        bad = [n for n, st in result.items() if st != "ok"]
        summary = message or (f"{len(result) - len(bad)}/{len(result)} modèles chargés")
        self._end_task(not bad and not message, summary)

    # ------------------------------------------------------------------- bascule
    def switch(self, eid: str) -> None:
        s = self.backend.settings
        if not eid or eid == s["engine"]:
            return
        if not engines.resolve(eid, s["ovms_bin"]):
            QMessageBox.warning(self, "Moteur", "Ce moteur est introuvable.")
            return
        s["previous_engine"], s["engine"] = s["engine"], eid
        s.save()
        self.backend.reset_probe()
        self.backend.write_log("moteur", f"moteur choisi : {engines.describe(eid, s['ovms_bin'])}")
        if self.backend.is_managed():
            self.backend.restart()
        self.refresh()

    def use_selected(self) -> None:
        self.switch(self._selected_engine())

    def use_custom(self) -> None:
        path = browse_executable(self)
        if not path:
            return
        s = self.backend.settings
        s["ovms_bin"] = path
        if s["engine"] != engines.CUSTOM:
            self.switch(engines.CUSTOM)
            return
        s.save()                                  # déjà sur « custom » : nouveau chemin seulement
        self.backend.reset_probe()
        if self.backend.is_managed():
            self.backend.restart()
        self.refresh()

    def remove_selected(self) -> None:
        eid = self._selected_engine()
        e = engines.get(eid)
        if not e:
            return
        answer = QMessageBox.question(
            self, "Retirer le moteur",
            f"Retirer {e.label} ? Le magasin Nix sera libéré au prochain ramasse-miettes ; "
            "les modèles ne sont pas touchés.")
        if answer == QMessageBox.Yes:
            engines.remove(eid)
            shutil.rmtree(engines.cache_dir(eid), ignore_errors=True)
            if self.backend.settings["previous_engine"] == eid:
                self.backend.settings["previous_engine"] = ""
                self.backend.settings.save()
            self.refresh()

    def clear_cache(self) -> None:
        cache = engines.cache_dir(self.backend.settings["engine"])
        if self.backend.is_managed():
            QMessageBox.information(self, "Cache", "Arrêtez d'abord le serveur.")
            return
        shutil.rmtree(cache, ignore_errors=True)
        self.refresh()
