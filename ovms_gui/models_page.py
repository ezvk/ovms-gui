"""Onglet Modèles : modèles locaux + recherche et téléchargement depuis Hugging Face."""

from __future__ import annotations

import json
import time
from urllib.parse import quote, urlencode

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (QAbstractItemView, QCheckBox, QComboBox, QGroupBox, QHBoxLayout,
                               QHeaderView, QLabel, QLineEdit, QListWidget, QListWidgetItem,
                               QMessageBox, QPlainTextEdit, QProgressBar, QPushButton, QSplitter,
                               QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from .backend import TASK_LABELS, Backend, human_size

DEVICES = [("Auto", ""), ("CPU", "CPU"), ("GPU", "GPU"), ("NPU", "NPU")]


class ModelsPage(QWidget):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self._search_reply: QNetworkReply | None = None
        self._files_reply: QNetworkReply | None = None
        self._models: dict = {}

        # ---- modèles locaux ---------------------------------------------------
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Modèle", "Type", "Périphérique", "Taille", "État"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 5):
            self.table.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.itemSelectionChanged.connect(self._update_buttons)

        self.toggle_btn = QPushButton("Activer")
        self.toggle_btn.clicked.connect(self.toggle_selected)
        self.device_box = QComboBox()
        for label, value in DEVICES[1:]:
            self.device_box.addItem(label, value)
        self.device_btn = QPushButton("Changer de périphérique")
        self.device_btn.clicked.connect(self.change_device)
        self.delete_btn = QPushButton("Supprimer")
        self.delete_btn.clicked.connect(self.delete_selected)
        actions = QHBoxLayout()
        actions.addWidget(self.toggle_btn)
        actions.addStretch(1)
        actions.addWidget(self.device_box)
        actions.addWidget(self.device_btn)
        actions.addStretch(1)
        actions.addWidget(self.delete_btn)

        local = QGroupBox("Modèles installés")
        lv = QVBoxLayout(local)
        lv.addWidget(self.table)
        lv.addLayout(actions)

        # ---- téléchargement ---------------------------------------------------
        self.search = QLineEdit()
        self.search.setPlaceholderText("Rechercher sur Hugging Face (ex. qwen3, phi-4, whisper)…")
        self.search.setClearButtonEnabled(True)
        self.gguf = QCheckBox("GGUF")
        self.gguf.setToolTip("Chercher des modèles GGUF au lieu de modèles au format OpenVINO")
        self.results = QListWidget()
        self.results.itemSelectionChanged.connect(self._on_result_selected)
        self._debounce = QTimer(self)
        self._debounce.setSingleShot(True)
        self._debounce.setInterval(350)
        self._debounce.timeout.connect(self.run_search)
        self.search.textChanged.connect(lambda _t: self._debounce.start())
        self.gguf.toggled.connect(lambda _c: self.run_search())

        self.source = QLineEdit()
        self.source.setPlaceholderText("organisation/modèle  (ex. OpenVINO/Qwen3-8B-int4-ov)")
        self.gguf_file = QComboBox()
        self.gguf_file.setEditable(True)
        self.gguf_file.setMinimumWidth(240)
        self.gguf_file.lineEdit().setPlaceholderText("fichier .gguf (modèles GGUF uniquement)")
        self.pull_device = QComboBox()
        for label, value in DEVICES:
            self.pull_device.addItem(label, value)
        default = backend.settings["default_device"]
        self.pull_device.setCurrentIndex(max(0, self.pull_device.findData(default)))
        self.pull_btn = QPushButton("Télécharger")
        self.pull_btn.clicked.connect(self.on_pull_clicked)
        self.progress = QProgressBar()
        self.progress.setRange(0, 0)
        self.progress.hide()
        self.progress_label = QLabel()
        self.progress_label.hide()
        self._pull_total = 0
        self._pull_sample = (0.0, 0)
        self._size_reply: QNetworkReply | None = None
        self.log = QPlainTextEdit()
        self.log.setReadOnly(True)
        self.log.setMaximumBlockCount(2000)
        self.log.setPlaceholderText("Journal du téléchargement")

        srow = QHBoxLayout()
        srow.addWidget(self.search, 1)
        srow.addWidget(self.gguf)
        prow = QHBoxLayout()
        prow.addWidget(self.source, 2)
        prow.addWidget(self.gguf_file, 1)
        prow.addWidget(QLabel("sur"))
        prow.addWidget(self.pull_device)
        prow.addWidget(self.pull_btn)

        remote = QGroupBox("Télécharger un modèle")
        rv = QVBoxLayout(remote)
        rv.addLayout(srow)
        rv.addWidget(self.results, 2)
        rv.addLayout(prow)
        brow = QHBoxLayout()
        brow.addWidget(self.progress, 1)
        brow.addWidget(self.progress_label)
        rv.addLayout(brow)
        rv.addWidget(self.log, 1)

        split = QSplitter(Qt.Vertical)
        split.addWidget(local)
        split.addWidget(remote)
        split.setStretchFactor(0, 2)
        split.setStretchFactor(1, 3)
        lay = QVBoxLayout(self)
        lay.addWidget(split)

        backend.models_changed.connect(self.refresh)
        backend.pull_log.connect(self.log.appendPlainText)
        backend.pull_finished.connect(self._on_pull_finished)
        backend.pull_progress.connect(self._on_pull_progress)
        self.refresh()
        self._searched_once = False

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self._searched_once:
            self._searched_once = True
            self.run_search()

    # ------------------------------------------------------------ modèles locaux
    def refresh(self) -> None:
        selected = self._selected_name()
        models = self.backend.local_models()
        self._models = {m.name: m for m in models}
        self.table.setRowCount(len(models))
        for row, m in enumerate(models):
            state = "Servi" if m.served else ("Activé" if m.enabled else "Désactivé")
            cells = [m.name, TASK_LABELS.get(m.task, m.task), m.device or "Auto",
                     human_size(m.size), state]
            for col, text in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(text))
            if m.name == selected:
                self.table.selectRow(row)
        self._update_buttons()

    def _selected_name(self) -> str:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        return item.text() if item and item.isSelected() else ""

    def _update_buttons(self) -> None:
        m = self._models.get(self._selected_name())
        for w in (self.toggle_btn, self.delete_btn, self.device_btn, self.device_box):
            w.setEnabled(m is not None)
        self.toggle_btn.setText("Désactiver" if m and m.enabled else "Activer")
        if m:
            i = self.device_box.findData(m.device.split(".")[0])
            if i >= 0:
                self.device_box.setCurrentIndex(i)

    def _report(self, ok: bool, out: str, title: str) -> None:
        if not ok:
            QMessageBox.warning(self, title, out or "La commande ovms a échoué.")

    def toggle_selected(self) -> None:
        m = self._models.get(self._selected_name())
        if m:
            ok, out = self.backend.disable(m.name) if m.enabled else self.backend.enable(m.name)
            self._report(ok, out, "Activation du modèle")

    def change_device(self) -> None:
        m = self._models.get(self._selected_name())
        if m:
            ok, out = self.backend.set_device(m.name, self.device_box.currentData())
            self._report(ok, out, "Changement de périphérique")

    def delete_selected(self) -> None:
        m = self._models.get(self._selected_name())
        if not m:
            return
        answer = QMessageBox.question(
            self, "Supprimer le modèle",
            f"Supprimer définitivement « {m.name} » ({human_size(m.size)}) du disque ?")
        if answer == QMessageBox.Yes:
            ok, out = self.backend.delete(m.name)
            self._report(ok, out, "Suppression du modèle")

    # ----------------------------------------------------------------- recherche
    def _hf(self) -> str:
        return (self.backend.settings["hf_endpoint"] or "https://huggingface.co").rstrip("/")

    def _hf_get(self, url: str) -> QNetworkReply:
        req = QNetworkRequest(QUrl(url))
        req.setTransferTimeout(15000)
        token = self.backend.settings["hf_token"]
        if token:
            req.setRawHeader(b"Authorization", f"Bearer {token}".encode())
        return self.backend.nam.get(req)

    def run_search(self) -> None:
        if self._search_reply is not None:
            self._search_reply.abort()
        text = self.search.text().strip()
        params = {"filter": "gguf" if self.gguf.isChecked() else "openvino",
                  "sort": "downloads", "direction": "-1", "limit": "50"}
        if text:
            params["search"] = text
        elif not self.gguf.isChecked():
            params["author"] = "OpenVINO"        # par défaut : modèles préparés par l'équipe OpenVINO
        reply = self._hf_get(f"{self._hf()}/api/models?{urlencode(params)}")
        self._search_reply = reply
        reply.finished.connect(lambda: self._on_search(reply))

    def _on_search(self, reply: QNetworkReply) -> None:
        if reply is self._search_reply:
            self._search_reply = None
        reply.deleteLater()
        if reply.error() == QNetworkReply.OperationCanceledError:
            return
        self.results.clear()
        if reply.error() != QNetworkReply.NoError:
            self.results.addItem(f"Recherche impossible : {reply.errorString()}")
            return
        try:
            models = json.loads(bytes(reply.readAll()).decode("utf-8"))
        except ValueError:
            models = []
        installed = set(self._models)
        for m in models if isinstance(models, list) else []:
            mid = m.get("id", "")
            extra = [m.get("pipeline_tag") or "", f"{m.get('downloads', 0):,} téléch.".replace(",", " ")]
            if mid in installed:
                extra.append("installé")
            item = QListWidgetItem(f"{mid}    —  {' · '.join(e for e in extra if e)}")
            item.setData(Qt.UserRole, mid)
            self.results.addItem(item)
        if not self.results.count():
            self.results.addItem("Aucun résultat.")

    def _on_result_selected(self) -> None:
        items = self.results.selectedItems()
        mid = items[0].data(Qt.UserRole) if items else None
        if not mid:
            return
        self.source.setText(mid)
        self.gguf_file.clear()
        if self.gguf.isChecked():
            if self._files_reply is not None:
                self._files_reply.abort()
            reply = self._hf_get(f"{self._hf()}/api/models/{quote(mid)}")
            self._files_reply = reply
            reply.finished.connect(lambda: self._on_files(reply))

    def _on_files(self, reply: QNetworkReply) -> None:
        if reply is self._files_reply:
            self._files_reply = None
        reply.deleteLater()
        if reply.error() != QNetworkReply.NoError:
            return
        try:
            info = json.loads(bytes(reply.readAll()).decode("utf-8"))
            files = [s["rfilename"] for s in info.get("siblings", [])
                     if s.get("rfilename", "").endswith(".gguf")]
        except (ValueError, KeyError, TypeError, AttributeError):
            return
        self.gguf_file.clear()
        self.gguf_file.addItems(files)
        preferred = next((f for f in files if "q4_k_m" in f.lower()), None)
        if preferred:
            self.gguf_file.setCurrentText(preferred)

    # ------------------------------------------------------------ téléchargement
    def on_pull_clicked(self) -> None:
        if self.backend.pulling():
            self.backend.cancel_pull()
            return
        source = self.source.text().strip().removeprefix("https://huggingface.co/").strip("/")
        if source.count("/") != 1:
            QMessageBox.information(self, "Télécharger un modèle",
                                    "Indiquez un modèle sous la forme organisation/modèle.")
            return
        if not self.backend.ovms:
            QMessageBox.warning(self, "Télécharger un modèle",
                                "Exécutable ovms introuvable : configurez-le dans Réglages.")
            return
        self.log.clear()
        self.progress.setRange(0, 0)
        self.progress.show()
        self.progress_label.setText("Connexion…")
        self.progress_label.show()
        self.pull_btn.setText("Annuler")
        gguf = self.gguf_file.currentText().strip()
        gguf = gguf if gguf.endswith(".gguf") else ""
        self._pull_total, self._pull_sample = 0, (time.monotonic(), 0)
        reply = self._hf_get(f"{self._hf()}/api/models/{quote(source)}?blobs=true")
        self._size_reply = reply
        reply.finished.connect(lambda: self._on_size(reply, gguf))
        self.backend.pull(source, device=self.pull_device.currentData(),
                          gguf_filename=gguf)

    def _on_size(self, reply: QNetworkReply, gguf: str) -> None:
        """Taille totale du dépôt Hugging Face, pour afficher un vrai pourcentage."""
        if reply is self._size_reply:
            self._size_reply = None
        reply.deleteLater()
        if reply.error() != QNetworkReply.NoError:
            return
        try:
            self._pull_total = repo_total_size(json.loads(bytes(reply.readAll()).decode("utf-8")), gguf)
        except (ValueError, AttributeError, TypeError):
            pass

    def _on_pull_progress(self, done: int) -> None:
        now = time.monotonic()
        t0, d0 = self._pull_sample
        speed = max(0.0, (done - d0) / (now - t0)) if now > t0 else 0.0
        self._pull_sample = (now, done)
        text = human_size(done)
        if self._pull_total:
            self.progress.setRange(0, 1000)
            self.progress.setValue(min(1000, done * 1000 // self._pull_total))
            text += f" / {human_size(self._pull_total)}"
        self.progress_label.setText(f"{text} · {human_size(speed)}/s")

    def _on_pull_finished(self, ok: bool, _name: str) -> None:
        self.progress.hide()
        self.progress_label.setText("Terminé." if ok else "Échec — voir le journal ci-dessous.")
        self.pull_btn.setText("Télécharger")


def repo_total_size(info: dict, gguf: str = "") -> int:
    """Somme des tailles de fichiers d'un dépôt HF (réponse de /api/models/<id>?blobs=true)."""
    total = 0
    for f in info.get("siblings", []):
        name = f.get("rfilename", "")
        if gguf and name.endswith(".gguf") and name != gguf:
            continue                      # en GGUF, une seule quantification est téléchargée
        total += int(f.get("size") or 0)
    return total
