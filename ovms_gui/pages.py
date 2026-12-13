"""Pages Journal et Réglages."""

from __future__ import annotations

from pathlib import Path

from PySide6.QtCore import QTimer, QUrl
from PySide6.QtGui import QDesktopServices, QFontDatabase, QGuiApplication
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QFileDialog, QFormLayout, QGroupBox,
                               QHBoxLayout, QLabel, QLineEdit, QPlainTextEdit, QPushButton,
                               QScrollArea, QSpinBox, QToolButton, QVBoxLayout, QWidget)

from . import config, fit, theme
from .backend import DEVICES, EXTERNAL, Backend, human_size


class LogPage(QWidget):
    """Journal du serveur. Les lignes sont regroupées toutes les 100 ms (OVMS en DEBUG en écrit
    des milliers au démarrage)."""

    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.external = QLabel("Un autre serveur répond sur ce port : il n'est pas géré ici, "
                               "et son journal n'apparaît pas. Changez de port dans Réglages "
                               "pour lancer le vôtre.")
        self.external.setObjectName("banner")
        self.external.setWordWrap(True)
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumBlockCount(5000)
        self.log.setFont(QFontDatabase.systemFont(QFontDatabase.FixedFont))
        self.log.setLineWrapMode(QPlainTextEdit.NoWrap)
        self.log.setAccessibleName("Journal du serveur")
        self.follow = QCheckBox("Suivre la fin")
        self.follow.setChecked(True)
        self.find = QLineEdit(placeholderText="Rechercher dans le journal…")
        self.find.setClearButtonEnabled(True)
        self.find.returnPressed.connect(self.find_next)
        open_btn = QPushButton("Ouvrir le fichier")
        open_btn.clicked.connect(lambda: QDesktopServices.openUrl(
            QUrl.fromLocalFile(str(config.DATA_DIR / "logs" / "ovms-gui.log"))))
        copy_btn = QPushButton("Copier")
        copy_btn.clicked.connect(lambda: QGuiApplication.clipboard().setText(self.log.toPlainText()))
        clear_btn = QPushButton("Effacer")
        clear_btn.clicked.connect(self.log.clear)

        top = QHBoxLayout()
        top.addWidget(self.find, 1)
        top.addWidget(self.follow)
        bottom = QHBoxLayout()
        bottom.addStretch(1)
        bottom.addWidget(open_btn)
        bottom.addWidget(copy_btn)
        bottom.addWidget(clear_btn)
        lay = QVBoxLayout(self)
        lay.addWidget(self.external)
        lay.addLayout(top)
        lay.addWidget(self.log, 1)
        lay.addLayout(bottom)

        self._pending: list[str] = []
        backend.log_line.connect(self._pending.append)
        self._timer = QTimer(self, interval=100)
        self._timer.timeout.connect(self._flush)
        self._timer.start()
        backend.state_changed.connect(self.on_state)
        self.on_state(backend.state)

    def _flush(self) -> None:
        if not self._pending:
            return
        bar = self.log.verticalScrollBar()
        keep = bar.value()
        self.log.appendPlainText("\n".join(self._pending))
        self._pending.clear()
        if not self.follow.isChecked():
            bar.setValue(keep)

    def find_next(self) -> None:
        text = self.find.text()
        if text and not self.log.find(text):
            cursor = self.log.textCursor()
            cursor.movePosition(cursor.MoveOperation.Start)
            self.log.setTextCursor(cursor)
            self.log.find(text)

    def on_state(self, state: str) -> None:
        self.external.setVisible(state == EXTERNAL)


class SettingsPage(QWidget):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        s = backend.settings

        # -- réseau et API
        self.port = QSpinBox()
        self.port.setRange(1024, 65535)
        self.port.setValue(int(s["rest_port"]))
        self.expose = QCheckBox("Accessible depuis le réseau (0.0.0.0) ; sinon cette machine seulement")
        self.expose.setChecked(bool(s["expose_network"]))
        self.expose_warn = QLabel("⚠ L'API sera ouverte à tout le réseau, sans clé. Ajoutez "
                                  "« --api_key_file <fichier> » aux options avancées si besoin.")
        self.expose_warn.setObjectName("meta")
        self.expose_warn.setWordWrap(True)
        self.expose.toggled.connect(self.expose_warn.setVisible)
        self.expose_warn.setVisible(self.expose.isChecked())
        net = QFormLayout()
        net.addRow("Port de l'API", self.port)
        net.addRow("", self.expose)
        net.addRow("", self.expose_warn)

        # -- modèles et performances
        self.repo = QLineEdit(s["model_repo"])
        browse_repo = QPushButton("Parcourir…")
        browse_repo.clicked.connect(self.browse_repo)
        repo_row = QHBoxLayout()
        repo_row.addWidget(self.repo, 1)
        repo_row.addWidget(browse_repo)
        self.device = QComboBox()
        for label, value in DEVICES:
            self.device.addItem(label + (" (choix d'OVMS)" if not value else ""), value)
        self.device.setCurrentIndex(max(0, self.device.findData(s["default_device"])))
        self.gpu_budget = QDoubleSpinBox()
        self.gpu_budget.setRange(0, 1024)
        self.gpu_budget.setDecimals(1)
        self.gpu_budget.setSuffix(" Gio")
        auto = fit.budget("GPU")
        self.gpu_budget.setSpecialValueText(
            f"Automatique ({human_size(auto.bytes)}, {auto.source})" if auto else "Inconnue")
        self.gpu_budget.setValue(float(s["gpu_budget_gib"]))
        self.gpu_budget.setToolTip("Mémoire que les modèles peuvent occuper sur le GPU, cache KV "
                                   "compris : sert à conseiller modèles et taille de cache. Sur un "
                                   "GPU intégré, garder de la place pour le bureau.")
        self.idle = QSpinBox()
        self.idle.setRange(0, 86400)
        self.idle.setSuffix(" s")
        self.idle.setSpecialValueText("Jamais")
        self.idle.setValue(int(s["idle_unload_seconds"]))
        self.idle_note = QLabel()
        self.idle_note.setObjectName("meta")
        self.idle_note.hide()
        self.cache = QCheckBox("Cache de compilation (rechargements plus rapides ; un cache par moteur)")
        self.cache.setChecked(bool(s["use_cache"]))
        self.metrics = QCheckBox("Métriques d'OVMS (/metrics) : débits, TTFT, cache KV dans le Moniteur")
        self.metrics.setChecked(bool(s["metrics"]))
        perf = QFormLayout()
        perf.addRow("Dossier des modèles", repo_row)
        perf.addRow("Périphérique par défaut", self.device)
        perf.addRow("Mémoire GPU pour les modèles", self.gpu_budget)
        perf.addRow("Décharger après inactivité", self.idle)
        perf.addRow("", self.idle_note)
        perf.addRow("", self.cache)
        perf.addRow("", self.metrics)

        # -- Hugging Face
        self.hf_token = QLineEdit(s["hf_token"])
        self.hf_token.setEchoMode(QLineEdit.Password)
        self.hf_token.setPlaceholderText("facultatif : pour les modèles à accès restreint")
        show = QToolButton(text="Afficher", checkable=True)
        show.toggled.connect(lambda on: self.hf_token.setEchoMode(
            QLineEdit.Normal if on else QLineEdit.Password))
        token_row = QHBoxLayout()
        token_row.addWidget(self.hf_token, 1)
        token_row.addWidget(show)
        self.hf_endpoint = QLineEdit(s["hf_endpoint"])
        self.hf_endpoint.setPlaceholderText("https://huggingface.co")
        hf = QFormLayout()
        hf.addRow("Jeton", token_row)
        hf.addRow("Miroir", self.hf_endpoint)

        # -- discussion
        self.system = QPlainTextEdit(s["system_prompt"])
        self.system.setFixedHeight(self.fontMetrics().lineSpacing() * 4 + 12)
        self.system.setPlaceholderText("Consigne système de la discussion (facultatif)")
        chat = QFormLayout()
        chat.addRow("Consigne système", self.system)

        # -- session
        self.start_server = QCheckBox("Démarrer le serveur au lancement de l'application")
        self.start_server.setChecked(bool(s["start_server_on_launch"]))
        self.autostart = QCheckBox("Lancer ovms-gui à l'ouverture de session (réduit dans la zone de notification)")
        self.autostart.setChecked(config.autostart_enabled())
        session = QVBoxLayout()
        session.addWidget(self.start_server)
        session.addWidget(self.autostart)

        # -- apparence
        self.theme = QComboBox()
        for label, value in theme.CHOICES:
            self.theme.addItem(label, value)
        self.theme.setCurrentIndex(max(0, self.theme.findData(s["theme"])))
        look = QFormLayout()
        look.addRow("Thème", self.theme)

        # -- avancé
        self.log_level = QComboBox()
        self.log_level.addItems(["INFO", "DEBUG", "ERROR"])
        self.log_level.setCurrentText(s["log_level"])
        self.extra = QLineEdit(s["extra_args"])
        self.extra.setPlaceholderText("ex. --rest_workers 4")
        adv = QFormLayout()
        adv.addRow("Niveau de journal", self.log_level)
        adv.addRow("Options ovms en plus", self.extra)

        inner = QWidget()
        col = QVBoxLayout(inner)
        for title, layout in (("Réseau et API", net), ("Modèles et performances", perf),
                              ("Hugging Face", hf), ("Discussion", chat), ("Apparence", look),
                              ("Session", session), ("Avancé", adv)):
            box = QGroupBox(title)
            box.setLayout(layout)
            col.addWidget(box)
        col.addStretch(1)
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setFrameShape(QScrollArea.NoFrame)
        scroll.setWidget(inner)

        self.note = QLabel()
        self.note.setObjectName("meta")
        self.restart_btn = QPushButton("Redémarrer le serveur")
        self.restart_btn.clicked.connect(self.restart)
        self.restart_btn.hide()
        self.save_btn = QPushButton("Enregistrer")
        self.save_btn.setEnabled(False)
        self.save_btn.clicked.connect(self.save)
        foot = QHBoxLayout()
        foot.addWidget(self.note, 1)
        foot.addWidget(self.restart_btn)
        foot.addWidget(self.save_btn)
        lay = QVBoxLayout(self)
        lay.addWidget(scroll, 1)
        lay.addLayout(foot)

        for w in (self.port, self.idle, self.gpu_budget):
            w.valueChanged.connect(self._modified)
        for w in (self.repo, self.hf_token, self.hf_endpoint, self.extra):
            w.textChanged.connect(self._modified)
        for w in (self.expose, self.cache, self.metrics, self.start_server, self.autostart):
            w.toggled.connect(self._modified)
        for w in (self.device, self.log_level, self.theme):
            w.currentIndexChanged.connect(self._modified)
        self.system.textChanged.connect(self._modified)
        backend.state_changed.connect(self._on_state)

    def _on_state(self, state: str) -> None:
        if self.note.text() == "Redémarrage du serveur…" and state != "starting" and state != "stopped":
            self.note.setText("Serveur redémarré." if state == "running" else "Échec du redémarrage : voir le journal.")
        if not self.backend.is_managed() and state != "stopped":
            self.restart_btn.hide()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        supported = not self.backend.ovms or self.backend.supports("idle_unload_timeout_seconds")
        self.idle_note.setText("" if supported else "Non pris en charge par le moteur en service.")
        self.idle_note.setVisible(not supported)

    def _modified(self, *_args) -> None:
        self.save_btn.setEnabled(True)
        self.note.setText("Modifications non enregistrées.")

    def browse_repo(self) -> None:
        path = QFileDialog.getExistingDirectory(self, "Dossier des modèles", self.repo.text())
        if path:
            self.repo.setText(path)

    def restart(self) -> None:
        self.restart_btn.hide()
        self.note.setText("Redémarrage du serveur…")
        self.backend.restart()

    def save(self) -> None:
        s = self.backend.settings
        before = dict(s.data)
        s["model_repo"] = self.repo.text().strip() or config.DEFAULTS["model_repo"]
        s["rest_port"] = self.port.value()
        s["expose_network"] = self.expose.isChecked()
        s["default_device"] = self.device.currentData()
        s["idle_unload_seconds"] = self.idle.value()
        s["gpu_budget_gib"] = self.gpu_budget.value()
        s["use_cache"] = self.cache.isChecked()
        s["metrics"] = self.metrics.isChecked()
        s["log_level"] = self.log_level.currentText()
        s["extra_args"] = self.extra.text().strip()
        s["hf_token"] = self.hf_token.text().strip()
        s["hf_endpoint"] = self.hf_endpoint.text().strip()
        s["system_prompt"] = self.system.toPlainText().strip()
        s["start_server_on_launch"] = self.start_server.isChecked()
        s["theme"] = self.theme.currentData()
        s.save()
        app_theme = getattr(QApplication.instance(), "ovms_theme", None)
        if app_theme is not None:
            app_theme.set_choice(s["theme"])
        config.set_autostart(self.autostart.isChecked(), config.launch_command())
        self.save_btn.setEnabled(False)
        if before["model_repo"] != s["model_repo"]:
            self.backend.models_changed.emit()
        changed = any(before[k] != s[k] for k in config.SERVER_KEYS)
        if changed and self.backend.is_managed():
            # Pas de redémarrage d'office : il couperait une discussion ou un chargement en cours.
            self.note.setText("Enregistré. Le serveur doit redémarrer pour appliquer ces réglages.")
            self.restart_btn.show()
        else:
            self.note.setText("Réglages enregistrés.")


def browse_executable(parent: QWidget) -> str:
    path, _ = QFileDialog.getOpenFileName(parent, "Exécutable ovms", str(Path.home()))
    return path
