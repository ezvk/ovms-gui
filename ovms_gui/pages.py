"""Onglets Serveur (état + journal) et Réglages."""

from __future__ import annotations

import sys
from pathlib import Path

from PySide6.QtCore import Qt
from PySide6.QtGui import QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (QCheckBox, QComboBox, QFileDialog, QFormLayout, QHBoxLayout,
                               QInputDialog, QLabel, QLineEdit, QMessageBox, QPlainTextEdit,
                               QPushButton, QScrollArea, QSizePolicy, QSpinBox, QVBoxLayout, QWidget)

from . import config
from .backend import (EXTERNAL, OVMS_PACKAGES, RUNNING, STARTING, STATE_LABELS, STOPPED, Backend)
from .icons import STATE_COLORS


class ServerPage(QWidget):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.status = QLabel()
        self.url = QLabel()
        self.url.setTextInteractionFlags(Qt.TextSelectableByMouse)
        self.start_btn = QPushButton("Démarrer")
        self.start_btn.clicked.connect(self.toggle)
        self.restart_btn = QPushButton("Redémarrer")
        self.restart_btn.clicked.connect(backend.restart)
        copy_btn = QPushButton("Copier l'URL de l'API")
        copy_btn.clicked.connect(self.copy_url)
        clear_btn = QPushButton("Effacer le journal")

        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(5000)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.log.setLineWrapMode(QPlainTextEdit.NoWrap)
        clear_btn.clicked.connect(self.log.clear)

        top = QHBoxLayout()
        top.addWidget(self.status)
        top.addWidget(self.url, 1)
        top.addWidget(self.start_btn)
        top.addWidget(self.restart_btn)
        top.addWidget(copy_btn)
        top.addWidget(clear_btn)
        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.log, 1)

        backend.log_line.connect(self.log.appendPlainText)
        backend.state_changed.connect(self.on_state)
        self.on_state(backend.state)

    def api_url(self) -> str:
        return self.backend.settings.base_url + "/v3"

    def on_state(self, state: str) -> None:
        self.status.setText(f'<span style="color:{STATE_COLORS[state]}">●</span> <b>{STATE_LABELS[state]}</b>')
        self.url.setText(self.api_url() if state in (RUNNING, EXTERNAL) else "")
        self.start_btn.setText("Arrêter" if state in (RUNNING, STARTING) else "Démarrer")
        self.start_btn.setEnabled(state != EXTERNAL)
        self.restart_btn.setEnabled(state in (RUNNING, STARTING))

    def toggle(self) -> None:
        if self.backend.is_managed():
            self.backend.stop()
        else:
            self.backend.start()

    def copy_url(self) -> None:
        QGuiApplication.clipboard().setText(self.api_url())


class SettingsPage(QWidget):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        s = backend.settings

        self.ovms_bin = QLineEdit(s["ovms_bin"])
        browse = QPushButton("Parcourir…")
        browse.clicked.connect(self.browse_bin)
        self.install_btn = QPushButton("Installer OVMS…")
        self.install_btn.clicked.connect(self.install)
        bin_row = QHBoxLayout()
        bin_row.addWidget(self.ovms_bin, 1)
        bin_row.addWidget(browse)
        bin_row.addWidget(self.install_btn)
        self.detected = QLabel()
        self.detected.setObjectName("meta")
        self.detected.setWordWrap(True)
        self.detected.setSizePolicy(QSizePolicy.Ignored, QSizePolicy.Maximum)
        self.detected.setTextInteractionFlags(Qt.TextSelectableByMouse)

        self.repo = QLineEdit(s["model_repo"])
        browse_repo = QPushButton("Parcourir…")
        browse_repo.clicked.connect(self.browse_repo)
        repo_row = QHBoxLayout()
        repo_row.addWidget(self.repo, 1)
        repo_row.addWidget(browse_repo)

        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setValue(int(s["rest_port"]))
        self.expose = QCheckBox("Accessible depuis le réseau (0.0.0.0) — sinon uniquement cette machine")
        self.expose.setChecked(bool(s["expose_network"]))
        self.device = QComboBox()
        for label, value in (("Auto (choix d'OVMS)", ""), ("CPU", "CPU"), ("GPU", "GPU"), ("NPU", "NPU")):
            self.device.addItem(label, value)
        self.device.setCurrentIndex(max(0, self.device.findData(s["default_device"])))
        self.idle = QSpinBox()
        self.idle.setRange(0, 86400)
        self.idle.setSuffix(" s")
        self.idle.setSpecialValueText("Jamais")
        self.idle.setValue(int(s["idle_unload_seconds"]))
        self.cache = QCheckBox("Cache de compilation des modèles (rechargements plus rapides)")
        self.cache.setChecked(bool(s["use_cache"]))
        self.log_level = QComboBox()
        self.log_level.addItems(["INFO", "DEBUG", "ERROR"])
        self.log_level.setCurrentText(s["log_level"])
        self.extra = QLineEdit(s["extra_args"])
        self.extra.setPlaceholderText("ex. --rest_workers 4")
        self.hf_token = QLineEdit(s["hf_token"])
        self.hf_token.setEchoMode(QLineEdit.Password)
        self.hf_token.setPlaceholderText("facultatif — pour les modèles à accès restreint")
        self.hf_endpoint = QLineEdit(s["hf_endpoint"])
        self.hf_endpoint.setPlaceholderText("https://huggingface.co")
        self.system = QPlainTextEdit(s["system_prompt"])
        self.system.setFixedHeight(70)
        self.system.setPlaceholderText("Prompt système du chat (facultatif)")
        self.start_server = QCheckBox("Démarrer le serveur au lancement de l'application")
        self.start_server.setChecked(bool(s["start_server_on_launch"]))
        self.autostart = QCheckBox("Lancer ovms-gui à l'ouverture de session (réduit dans la zone de notification)")
        self.autostart.setChecked(config.autostart_enabled())

        form = QFormLayout()
        form.addRow("Exécutable ovms", bin_row)
        form.addRow("", self.detected)
        form.addRow("Dossier des modèles", repo_row)
        form.addRow("Port de l'API", self.port)
        form.addRow("", self.expose)
        form.addRow("Périphérique par défaut", self.device)
        form.addRow("Décharger après inactivité", self.idle)
        form.addRow("", self.cache)
        form.addRow("Niveau de journal", self.log_level)
        form.addRow("Options ovms en plus", self.extra)
        form.addRow("Jeton Hugging Face", self.hf_token)
        form.addRow("Miroir Hugging Face", self.hf_endpoint)
        form.addRow("Prompt système", self.system)
        form.addRow("", self.start_server)
        form.addRow("", self.autostart)

        self.save_btn = QPushButton("Enregistrer")
        self.save_btn.clicked.connect(self.save)
        self.note = QLabel()
        self.note.setObjectName("meta")
        foot = QHBoxLayout()
        foot.addWidget(self.note, 1)
        foot.addWidget(self.save_btn)

        inner = QWidget()
        inner.setLayout(form)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(inner)
        lay = QVBoxLayout(self)
        lay.addWidget(scroll, 1)
        lay.addLayout(foot)

        backend.install_log.connect(self.note.setText)
        backend.install_finished.connect(self.on_installed)
        self.refresh_detected()

    def refresh_detected(self) -> None:
        path = self.backend.ovms
        if path:
            version = self.backend.version()
            idle = "" if self.backend.supports("idle_unload_timeout_seconds") else \
                " — déchargement sur inactivité non pris en charge par cette version"
            self.detected.setText(f"Utilisé : {path}" + (f" — {version}" if version else "") + idle)
        else:
            self.detected.setText("ovms introuvable : indiquez son chemin ou cliquez sur « Installer OVMS… ».")

    def browse_bin(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Exécutable ovms", str(Path.home()))
        if path:
            self.ovms_bin.setText(path)

    def browse_repo(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Dossier des modèles", self.repo.text())
        if path:
            self.repo.setText(path)

    def install(self) -> None:
        if self.backend.is_managed():
            QMessageBox.information(self, "Installer OVMS", "Arrêtez d'abord le serveur.")
            return
        names = list(OVMS_PACKAGES)
        name, ok = QInputDialog.getItem(
            self, "Installer OVMS",
            "Paquet officiel à télécharger (build hebdomadaire) dans\n"
            f"{config.DATA_DIR / 'ovms'} :", names, 0, False)
        if ok:
            self.install_btn.setEnabled(False)
            self.backend.install_ovms(OVMS_PACKAGES[name])

    def on_installed(self, ok: bool) -> None:
        self.install_btn.setEnabled(True)
        if ok:
            self.ovms_bin.clear()
            self.backend.settings["ovms_bin"] = ""
            self.backend.settings.save()
            self.note.setText("OVMS installé.")
        else:
            self.note.setText("Échec de l'installation d'OVMS (curl et tar sont requis).")
        self.refresh_detected()

    def save(self) -> None:
        s = self.backend.settings
        before = dict(s.data)
        s["ovms_bin"] = self.ovms_bin.text().strip()
        s["model_repo"] = self.repo.text().strip() or config.DEFAULTS["model_repo"]
        s["rest_port"] = self.port.value()
        s["expose_network"] = self.expose.isChecked()
        s["default_device"] = self.device.currentData()
        s["idle_unload_seconds"] = self.idle.value()
        s["use_cache"] = self.cache.isChecked()
        s["log_level"] = self.log_level.currentText()
        s["extra_args"] = self.extra.text().strip()
        s["hf_token"] = self.hf_token.text().strip()
        s["hf_endpoint"] = self.hf_endpoint.text().strip()
        s["system_prompt"] = self.system.toPlainText().strip()
        s["start_server_on_launch"] = self.start_server.isChecked()
        s.save()
        config.set_autostart(self.autostart.isChecked(), launch_command())
        self.backend.reset_probe()
        self.refresh_detected()
        self.backend.models_changed.emit()

        server_keys = ("ovms_bin", "model_repo", "rest_port", "expose_network",
                       "idle_unload_seconds", "use_cache", "log_level", "extra_args")
        changed = any(before[k] != s[k] for k in server_keys)
        if changed and self.backend.is_managed():
            self.note.setText("Réglages enregistrés — redémarrage du serveur…")
            self.backend.restart()
        else:
            self.note.setText("Réglages enregistrés.")


def launch_command() -> str:
    """Commande à inscrire dans le fichier de démarrage automatique."""
    script = Path(sys.executable).parent / "ovms-gui"      # lanceur créé par pip dans le venv
    if script.is_file():
        return str(script)
    return f"{sys.executable} -m ovms_gui"
