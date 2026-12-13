"""Page Modèles : modèles installés, et catalogue Hugging Face (recherche, téléchargement)."""

from __future__ import annotations

import json
import re
import time
from pathlib import Path
from urllib.parse import quote, urlencode

from PySide6.QtCore import Qt, QTimer, QUrl
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (QAbstractItemView, QButtonGroup, QComboBox, QDialog,
                               QDialogButtonBox, QFileDialog, QHBoxLayout, QHeaderView, QLabel,
                               QLineEdit, QListWidget, QListWidgetItem, QMessageBox,
                               QPlainTextEdit, QProgressBar, QPushButton, QRadioButton, QSpinBox,
                               QTableWidget, QTableWidgetItem, QTabWidget, QToolButton,
                               QVBoxLayout, QWidget)

from . import fit, gguf_convert, gguf_header, tokenizer_convert
from .backend import (DEVICES, PULL_CANCELLED, PULL_OK, RUNNING, TASK_LABELS, Backend,
                      find_model_dirs, graph_device, graph_options, guess_task, human_size)

class ConvertDialog(QDialog):
    """Conversion durable d'un GGUF en modèle OpenVINO (voir gguf_convert.py)."""

    def __init__(self, backend: Backend, gguf: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Convertir un GGUF en modèle OpenVINO")
        self.resize(760, 460)
        self.backend, self.gguf = backend, gguf
        self.conv = gguf_convert.GgufConverter(backend)
        try:
            size = human_size(gguf.stat().st_size)
        except OSError:
            size = "?"
        head = QLabel(f"<b>{gguf.name}</b> · {size}<br>{gguf.parent}")
        head.setTextInteractionFlags(Qt.TextSelectableByMouse)
        stem = gguf.stem.replace(" ", "-")
        self.name = QLineEdit(f"gguf/{stem}-ov")
        self.reader = QComboBox()
        for label, value in gguf_convert.READERS:
            self.reader.addItem(label, value)
        self.device = device_combo(backend.settings["default_device"])
        warn = gguf_convert.memory_warning(gguf)
        note = QLabel("Conversion faite une fois, sur CPU, par l'OpenVINO GenAI du moteur en service "
                      "(propriété enable_save_ov_model) : le modèle obtenu se charge ensuite sans "
                      "reconversion. Le GGUF d'origine n'est pas modifié. Préversion côté GenAI pour le "
                      "lecteur FRONTEND : vérifiez les réponses du modèle converti."
                      + (f"<br><br>⚠ {warn}" if warn else ""))
        note.setWordWrap(True)
        note.setObjectName("meta")
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumBlockCount(2000)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.hide()
        self.start_btn = QPushButton("Convertir")
        self.start_btn.setDefault(True)
        self.start_btn.clicked.connect(self.start)
        self.close_btn = QPushButton("Fermer")
        self.close_btn.clicked.connect(self.close_or_cancel)
        form = QHBoxLayout()
        form.addWidget(QLabel("Nom"))
        form.addWidget(self.name, 2)
        form.addWidget(QLabel("Lecteur"))
        form.addWidget(self.reader, 2)
        form.addWidget(QLabel("Servi sur"))
        form.addWidget(self.device)
        foot = QHBoxLayout()
        foot.addWidget(self.bar, 1)
        foot.addStretch(0)
        foot.addWidget(self.start_btn)
        foot.addWidget(self.close_btn)
        lay = QVBoxLayout(self)
        lay.addWidget(head)
        lay.addLayout(form)
        lay.addWidget(note)
        lay.addWidget(self.log, 1)
        lay.addLayout(foot)
        self.conv.log.connect(self.log.appendPlainText)
        self.conv.finished.connect(self._finished)

    def start(self) -> None:
        self.start_btn.setEnabled(False)
        for w in (self.name, self.reader, self.device):
            w.setEnabled(False)
        self.bar.show()
        self.close_btn.setText("Annuler")
        self.conv.convert(self.gguf, self.name.text().strip(), self.reader.currentData(),
                          self.device.currentData())

    def _finished(self, ok: bool, message: str) -> None:
        self.bar.hide()
        self.log.appendPlainText(message)
        self.close_btn.setText("Fermer")
        if not ok:
            self.start_btn.setEnabled(True)
            for w in (self.name, self.reader, self.device):
                w.setEnabled(True)

    def close_or_cancel(self) -> None:
        if self.conv.running():
            self.conv.cancel()
        else:
            self.accept()

    def reject(self) -> None:                       # Échap / fermeture : jamais de conversion orpheline
        if self.conv.running():
            if QMessageBox.question(self, self.windowTitle(), "Annuler la conversion en cours ?") != QMessageBox.Yes:
                return
            self.conv.cancel()
        super().reject()


class TokenizerDialog(QDialog):
    """Conversion du tokeniseur d'un modèle installé (voir tokenizer_convert.py)."""

    def __init__(self, backend: Backend, name: str, path: Path, parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Convertir le tokeniseur")
        self.resize(720, 400)
        self.path = path
        self.conv = tokenizer_convert.TokenizerConverter(backend)
        head = QLabel(f"<b>{name}</b><br>{path}")
        head.setTextInteractionFlags(Qt.TextSelectableByMouse)
        note = QLabel("OVMS ne sert un modèle de texte qu'avec openvino_tokenizer.xml et "
                      "openvino_detokenizer.xml. Ils sont fabriqués ici, sur CPU, à partir du "
                      "tokenizer.json du modèle, par l'outil convert_tokenizer du moteur en service. "
                      "Avant de les installer, ovms-gui vérifie sur des phrases témoins qu'ils donnent "
                      "les mêmes jetons et le même texte que l'original ; sinon rien n'est installé.")
        note.setWordWrap(True)
        note.setObjectName("meta")
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumBlockCount(2000)
        self.bar = QProgressBar()
        self.bar.setRange(0, 0)
        self.bar.hide()
        self.start_btn = QPushButton("Convertir")
        self.start_btn.setDefault(True)
        self.start_btn.clicked.connect(self.start)
        self.close_btn = QPushButton("Fermer")
        self.close_btn.clicked.connect(self.close_or_cancel)
        foot = QHBoxLayout()
        foot.addWidget(self.bar, 1)
        foot.addWidget(self.start_btn)
        foot.addWidget(self.close_btn)
        lay = QVBoxLayout(self)
        lay.addWidget(head)
        lay.addWidget(note)
        lay.addWidget(self.log, 1)
        lay.addLayout(foot)
        self.conv.log.connect(self.log.appendPlainText)
        self.conv.finished.connect(self._finished)

    def start(self) -> None:
        self.start_btn.setEnabled(False)
        self.bar.show()
        self.close_btn.setText("Annuler")
        self.conv.convert(self.path)

    def _finished(self, ok: bool, message: str) -> None:
        self.bar.hide()
        self.log.appendPlainText(message)
        self.close_btn.setText("Fermer")
        self.start_btn.setEnabled(not ok)

    def close_or_cancel(self) -> None:
        if self.conv.running():
            self.conv.cancel()
        else:
            self.accept()

    def reject(self) -> None:                       # Échap / fermeture : jamais de conversion orpheline
        if self.conv.running():
            if QMessageBox.question(self, self.windowTitle(), "Annuler la conversion en cours ?") != QMessageBox.Yes:
                return
            self.conv.cancel()
        super().reject()


IMPORT_TASKS = ["text_generation", "embeddings", "rerank", "speech2text", "text2speech",
                "image_generation"]


def import_name(model_dir: Path, root: Path) -> str:
    """Nom proposé : chemin relatif au dossier choisi, au plus « organisation/modèle »."""
    rel = model_dir.relative_to(root).parts if model_dir != root else ()
    parts = list(rel[-2:]) if rel else [model_dir.parent.name, model_dir.name]
    return "/".join(p for p in parts if p)


def device_combo(selected: str = "") -> QComboBox:
    box = QComboBox()
    for label, value in DEVICES:
        box.addItem(label, value)
    box.setCurrentIndex(max(0, box.findData(selected.split(".")[0] if selected else "")))
    return box


class ImportDialog(QDialog):
    """Choix des modèles à importer d'un dossier existant (liens, pas de copie)."""

    COLS = ["Importer", "Dossier", "Nom", "Type", "Périphérique", "Options supplémentaires"]

    def __init__(self, root: Path, dirs: list[Path], installed: set[str], default_device: str,
                 parent: QWidget | None = None) -> None:
        super().__init__(parent)
        self.setWindowTitle("Importer des modèles locaux")
        self.resize(1000, 420)
        self.dirs = dirs
        self.table = QTableWidget(len(dirs), len(self.COLS))
        self.table.setHorizontalHeaderLabels(self.COLS)
        self.table.verticalHeader().hide()
        hh = self.table.horizontalHeader()
        for c in range(len(self.COLS)):
            hh.setSectionResizeMode(c, QHeaderView.ResizeToContents)
        hh.setSectionResizeMode(5, QHeaderView.Stretch)
        for row, d in enumerate(dirs):
            name = import_name(d, root)
            check = QTableWidgetItem()
            check.setFlags(Qt.ItemIsUserCheckable | Qt.ItemIsEnabled)
            check.setCheckState(Qt.Unchecked if name in installed else Qt.Checked)
            self.table.setItem(row, 0, check)
            src = QTableWidgetItem(str(d))
            src.setFlags(Qt.ItemIsEnabled)
            self.table.setItem(row, 1, src)
            self.table.setItem(row, 2, QTableWidgetItem(name))
            task = QComboBox()
            for t in IMPORT_TASKS:
                task.addItem(TASK_LABELS.get(t, t), t)
            task.setCurrentIndex(max(0, task.findData(guess_task(d))))
            self.table.setCellWidget(row, 3, task)
            self.table.setCellWidget(row, 4, device_combo(graph_device(d) or default_device))
            self.table.setItem(row, 5, QTableWidgetItem(""))

        note = QLabel("Les fichiers restent où ils sont : le dossier des modèles reçoit des liens "
                      "et son propre graph.pbtxt. Options : par ex. « --reasoning_parser qwen3 "
                      "--tool_parser hermes3 » ou « --pooling LAST ».")
        note.setWordWrap(True)
        buttons = QDialogButtonBox(QDialogButtonBox.Ok | QDialogButtonBox.Cancel)
        buttons.button(QDialogButtonBox.Ok).setText("Importer")
        buttons.accepted.connect(self.accept)
        buttons.rejected.connect(self.reject)
        lay = QVBoxLayout(self)
        lay.addWidget(QLabel(f"Modèles trouvés sous {root} :"))
        lay.addWidget(self.table)
        lay.addWidget(note)
        lay.addWidget(buttons)

    def selection(self) -> list[tuple[Path, str, str, str, str]]:
        """(source, nom, tâche, périphérique, options) des lignes cochées."""
        out = []
        for row, d in enumerate(self.dirs):
            if self.table.item(row, 0).checkState() != Qt.Checked:
                continue
            out.append((d, self.table.item(row, 2).text().strip(),
                        self.table.cellWidget(row, 3).currentData(),
                        self.table.cellWidget(row, 4).currentData(),
                        self.table.item(row, 5).text().strip()))
        return out


class PullBanner(QWidget):
    """Téléchargement en cours : visible depuis les deux onglets de la page."""

    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.title = QLabel()
        self.bar = QProgressBar()
        self.bar.setAccessibleName("Progression du téléchargement")
        self.detail = QLabel()
        self.cancel_btn = QPushButton("Annuler")
        self.cancel_btn.clicked.connect(backend.cancel_pull)
        self.log_btn = QToolButton(text="Journal", checkable=True)
        self.log = QPlainTextEdit(readOnly=True)
        self.log.setMaximumBlockCount(2000)
        self.log.setPlaceholderText("Journal du téléchargement")
        self.log.setVisible(False)
        self.log_btn.toggled.connect(self.log.setVisible)
        row = QHBoxLayout()
        row.addWidget(self.title)
        row.addWidget(self.bar, 1)
        row.addWidget(self.detail)
        row.addWidget(self.cancel_btn)
        row.addWidget(self.log_btn)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(0, 0, 0, 0)
        lay.addLayout(row)
        lay.addWidget(self.log)
        self.total = 0
        self._speed = 0.0
        self._sample = (0.0, 0)
        backend.pull_log.connect(self.log.appendPlainText)
        backend.pull_progress.connect(self.on_progress)
        self.setVisible(False)

    def started(self, source: str) -> None:
        self.total, self._speed, self._sample = 0, 0.0, (time.monotonic(), 0)
        self.log.clear()
        self.title.setText(f"↓ {source}")
        self.bar.setRange(0, 0)
        self.bar.show()
        self.cancel_btn.show()
        self.detail.setText("Connexion…")
        self.setVisible(True)

    def on_progress(self, done: int) -> None:
        now = time.monotonic()
        t0, d0 = self._sample
        if now - t0 >= 0.5:
            inst = max(0.0, (done - d0) / (now - t0))
            self._speed = inst if not self._speed else 0.8 * self._speed + 0.2 * inst
            self._sample = (now, done)
        text = human_size(done)
        if self.total:
            self.bar.setRange(0, 1000)
            self.bar.setValue(min(1000, done * 1000 // self.total))
            text += f" / {human_size(self.total)} · {min(100, done * 100 // self.total)} %"
            if self._speed > 0 and done < self.total:
                left = int((self.total - done) / self._speed)
                text += f" · reste {left // 60} min {left % 60:02d}"
        self.detail.setText(f"{text} · {human_size(self._speed)}/s")

    def finished(self, status: str) -> None:
        self.bar.hide()
        self.cancel_btn.hide()
        self.detail.setText({PULL_OK: "Terminé, modèle activé.",
                             PULL_CANCELLED: "Annulé (le téléchargement pourra être repris)."}
                            .get(status, "Échec : voir le journal."))
        if status not in (PULL_OK, PULL_CANCELLED):
            self.log_btn.setChecked(True)


class InstalledTab(QWidget):
    def __init__(self, page: "ModelsPage") -> None:
        super().__init__()
        self.page = page
        self.backend = page.backend
        self._models: dict = {}
        self.table = QTableWidget(0, 5)
        self.table.setHorizontalHeaderLabels(["Modèle", "Type", "Périphérique", "Taille", "État"])
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for c in range(1, 5):
            self.table.horizontalHeader().setSectionResizeMode(c, QHeaderView.ResizeToContents)
        self.table.verticalHeader().hide()
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        self.table.setSelectionMode(QAbstractItemView.SingleSelection)
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setAccessibleName("Modèles installés")
        self.table.itemSelectionChanged.connect(self._update_buttons)

        self.toggle_btn = QPushButton("Activer")
        self.toggle_btn.clicked.connect(self.toggle_selected)
        self.device_box = device_combo()
        self.device_box.setAccessibleName("Périphérique du modèle sélectionné")
        self.reader_box = QComboBox()
        self.reader_box.addItem("Lecteur GGUF : LEGACY (défaut)", "")
        self.reader_box.addItem("Lecteur GGUF : FRONTEND", "FRONTEND")
        self.reader_box.setToolTip("LEGACY ne connaît que llama, qwen2 et qwen3 ; FRONTEND (préversion) "
                                   "couvre bien plus d'architectures, selon la version du moteur.")
        self.reader_box.hide()
        # Cache KV des modèles de texte : 0 = dynamique (défaut d OVMS). Un cache dynamique
        # grossit pendant une longue génération et, sur un GPU intégré, prend la mémoire du
        # bureau (utu, 2026-12-13 : 6,6 Go de cache en plus d un modèle de 9,5 Go → bureau figé).
        self.cache_label = QLabel("Cache KV")
        self.cache_box = QSpinBox()
        self.cache_box.setRange(0, 256)
        self.cache_box.setSuffix(" Go")
        self.cache_box.setSpecialValueText("Dynamique")
        self.cache_box.setAccessibleName("Taille du cache KV du modèle sélectionné")
        self.cache_box.setToolTip("Taille fixe du cache de contexte, réservée au chargement. "
                                  "0 = dynamique : il grossit avec le contexte, sans plafond.")
        self.cache_hint = QLabel()
        self.cache_hint.setObjectName("meta")
        self.cache_box.valueChanged.connect(self._fit_hint)
        self.device_box.currentIndexChanged.connect(self._fit_hint)
        self.device_btn = QPushButton("Appliquer")
        self.device_btn.setToolTip("Réécrit le graphe du modèle (périphérique, cache KV)")
        self.device_btn.clicked.connect(self.change_device)
        self.delete_btn = QPushButton("Retirer…")
        self.delete_btn.clicked.connect(self.delete_selected)
        self.import_btn = QPushButton("Importer…")
        self.import_btn.setToolTip("Ajouter des modèles OpenVINO déjà présents sur le disque, sans les copier")
        self.import_btn.clicked.connect(self.import_clicked)
        actions = QHBoxLayout()
        actions.addWidget(self.toggle_btn)
        actions.addSpacing(12)
        actions.addWidget(QLabel("Périphérique"))
        actions.addWidget(self.device_box)
        actions.addWidget(self.reader_box)
        actions.addWidget(self.cache_label)
        actions.addWidget(self.cache_box)
        actions.addWidget(self.cache_hint)
        actions.addWidget(self.device_btn)
        actions.addStretch(1)
        actions.addWidget(self.delete_btn)
        actions.addWidget(self.import_btn)
        self.convert_btn = QPushButton("Convertir un GGUF…")
        self.convert_btn.setToolTip("Convertir une fois pour toutes un fichier .gguf en modèle OpenVINO")
        self.convert_btn.clicked.connect(self.convert_clicked)
        actions.addWidget(self.convert_btn)
        self.tokenizer_btn = QPushButton("Convertir le tokeniseur…")
        self.tokenizer_btn.setToolTip("Fabriquer openvino_tokenizer.xml à partir du tokenizer.json du "
                                      "modèle sélectionné, quand le dépôt ne le fournit pas")
        self.tokenizer_btn.clicked.connect(self.tokenizer_clicked)
        self.tokenizer_btn.hide()
        actions.addWidget(self.tokenizer_btn)
        lay = QVBoxLayout(self)
        lay.addWidget(self.table, 1)
        lay.addLayout(actions)

    def refresh(self) -> None:
        selected = self._selected_name()
        models = self.backend.local_models()
        self._models = {m.name: m for m in models}
        running = self.backend.state == RUNNING
        self.table.setRowCount(len(models))
        for row, m in enumerate(models):
            if m.served:
                state = "● Servi"
            elif m.enabled:
                state = "◐ Activé, pas encore servi (voir le journal)" if running else "◐ Activé"
            else:
                state = "○ Désactivé"
            if not m.gguf and tokenizer_convert.needs_tokenizer(m.path):
                state += " · ⚠ tokeniseur à convertir"
            size = human_size(m.size) + (" (lié)" if m.linked else "")
            cells = [m.name, TASK_LABELS.get(m.task, m.task), m.device or "Automatique", size, state]
            for col, text in enumerate(cells):
                self.table.setItem(row, col, QTableWidgetItem(text))
            if m.name == selected:
                self.table.selectRow(row)
        self._update_buttons()

    def _selected_name(self) -> str:
        row = self.table.currentRow()
        item = self.table.item(row, 0) if row >= 0 else None
        return item.text() if item and item.isSelected() else ""

    def _selected(self):
        return self._models.get(self._selected_name())

    def _update_buttons(self) -> None:
        m = self._selected()
        for w in (self.toggle_btn, self.delete_btn, self.device_btn, self.device_box):
            w.setEnabled(m is not None)
        self.toggle_btn.setText("Désactiver" if m and m.enabled else "Activer")
        if m:
            self.device_box.setCurrentIndex(max(0, self.device_box.findData(m.device.split(".")[0])))
        self.reader_box.setVisible(bool(m and m.gguf))
        text = bool(m and m.task == "text_generation")
        self.cache_label.setVisible(text)
        self.cache_box.setVisible(text)
        if text:
            try:
                self.cache_box.setValue(int(graph_options(m.path).get("cache_size", "0")))
            except ValueError:
                self.cache_box.setValue(0)
        self._fit_hint()
        self.tokenizer_btn.setVisible(bool(m and not m.gguf and tokenizer_convert.needs_tokenizer(m.path)))
        if m and m.gguf:
            self.reader_box.setCurrentIndex(max(0, self.reader_box.findData(m.gguf_reader)))

    def _fit_hint(self, *_args) -> None:
        """Tient-il, avec ce cache, sur ce périphérique ? Et quel cache conseiller ?"""
        m = self._selected()
        b = fit.budget(self.device_box.currentData() or "", self.backend.settings["gpu_budget_gib"])
        if not (m and m.task == "text_generation" and m.size and b):
            self.cache_hint.clear()
            self.cache_hint.hide()
            return
        cache = self.cache_box.value()
        room = fit.cache_room_gib(m.size, b.bytes)
        v = fit.verdict(m.size, b.bytes, cache)
        text = fit.LABELS[v] + (f" · conseillé ≤ {room} Go" if room else " · aucune place pour le cache")
        self.cache_hint.setText(text)
        self.cache_hint.setToolTip(
            f"Estimation à la manière d'Unsloth : modèle {human_size(m.size)} × 1,15 + 1 Gio"
            + (f" + cache {cache} Go" if cache else " (cache dynamique : non compté, sans plafond)")
            + f" ≈ {human_size(fit.need(m.size, cache))}, pour {human_size(b.bytes)} ({b.source}).")
        self.cache_hint.show()

    def _report(self, ok: bool, out: str, title: str) -> None:
        if not ok:
            QMessageBox.warning(self, title, out or "La commande ovms a échoué.")

    def toggle_selected(self) -> None:
        m = self._selected()
        if m:
            ok, out = self.backend.disable(m.name) if m.enabled else self.backend.enable(m.name)
            self._report(ok, out, "Activation du modèle")

    def change_device(self) -> None:
        m = self._selected()
        if m:
            reader = self.reader_box.currentData() if m.gguf else None
            options = None
            if m.task == "text_generation":
                options = {"cache_size": str(self.cache_box.value())}
            ok, out = self.backend.set_device(m.name, self.device_box.currentData(), reader, options)
            self._report(ok, out, "Changement de périphérique")

    def delete_selected(self) -> None:
        m = self._selected()
        if not m:
            return
        question = (f"Retirer « {m.name} » ? Seuls les liens sont supprimés : les fichiers "
                    "d'origine restent en place." if m.linked else
                    f"Supprimer définitivement « {m.name} » ({human_size(m.size)}) du disque ?")
        if QMessageBox.question(self, "Retirer le modèle", question) == QMessageBox.Yes:
            ok, out = self.backend.delete(m.name)
            self._report(ok, out, "Suppression du modèle")

    def convert_clicked(self) -> None:
        path, _ = QFileDialog.getOpenFileName(self, "Fichier GGUF à convertir",
                                              str(self.backend.settings.repo), "GGUF (*.gguf)")
        if path:
            ConvertDialog(self.backend, Path(path), self).exec()

    def tokenizer_clicked(self) -> None:
        m = self._selected()
        if m:
            TokenizerDialog(self.backend, m.name, m.path, self).exec()
            self.refresh()

    def import_clicked(self) -> None:
        start = "/var/lib/ovmodels" if Path("/var/lib/ovmodels").is_dir() else str(Path.home())
        folder = QFileDialog.getExistingDirectory(self, "Dossier contenant des modèles OpenVINO", start)
        if folder:
            self.import_from(Path(folder))

    def import_from(self, root: Path, dialog: ImportDialog | None = None) -> list[str]:
        """Propose les modèles trouvés sous root ; renvoie les erreurs (vide = tout est bon)."""
        repo = self.backend.settings.repo.resolve()
        dirs = [d for d in find_model_dirs(root.resolve()) if repo not in d.parents]
        if not dirs:
            QMessageBox.information(self, "Importer", f"Aucun modèle OpenVINO trouvé sous {root}.")
            return []
        if dialog is None:
            dialog = ImportDialog(root.resolve(), dirs, set(self._models),
                                  self.backend.settings["default_device"], self)
            if dialog.exec() != QDialog.Accepted:
                return []
        if not self.backend.ovms:            # --configure et --add_to_config
            QMessageBox.warning(self, "Importer", "Moteur introuvable : voir la page Moteur.")
            return []
        errors = []
        for src, name, task, device, options in dialog.selection():
            ok, out = self.backend.import_local(src, name, task, device, options)
            if not ok:
                errors.append(f"{name} : {out}")
        self.refresh()
        if errors:
            QMessageBox.warning(self, "Importer", "\n\n".join(errors))
        return errors


class CatalogTab(QWidget):
    def __init__(self, page: "ModelsPage") -> None:
        super().__init__()
        self.page = page
        self.backend = page.backend
        self._search_reply: QNetworkReply | None = None
        self._files_reply: QNetworkReply | None = None
        self._size_reply: QNetworkReply | None = None
        self._searched_once = False

        self.search = QLineEdit()
        self.search.setPlaceholderText("Rechercher sur Hugging Face (ex. qwen3, phi-4, whisper)…")
        self.search.setClearButtonEnabled(True)
        self.search.setAccessibleName("Recherche Hugging Face")
        self.fmt_ov = QRadioButton("OpenVINO")
        self.fmt_ov.setChecked(True)
        self.gguf = QRadioButton("GGUF")
        self.gguf.setToolTip("Modèles GGUF (génération de texte seulement)")
        fmt = QButtonGroup(self)
        fmt.addButton(self.fmt_ov)
        fmt.addButton(self.gguf)
        self.results = QListWidget()
        self.results.setAccessibleName("Résultats de la recherche")
        self.results.itemSelectionChanged.connect(self._on_result_selected)
        self._debounce = QTimer(self, singleShot=True, interval=350)
        self._debounce.timeout.connect(self.run_search)
        self.search.textChanged.connect(lambda _t: self._debounce.start())
        self.gguf.toggled.connect(self._on_format)

        self.source = QLineEdit()
        self.source.setPlaceholderText("organisation/modèle  (ex. OpenVINO/Qwen3-8B-int4-ov)")
        self.source.setAccessibleName("Modèle à télécharger")
        self.gguf_file = QComboBox()
        self.gguf_file.setEditable(True)
        self.gguf_file.setMinimumWidth(240)
        self.gguf_file.lineEdit().setPlaceholderText("fichier .gguf")
        self.gguf_file.setVisible(False)
        self.gguf_file.currentTextChanged.connect(self._size_note)
        self.gguf_file.currentIndexChanged.connect(self._check_header)
        self._header_reply: QNetworkReply | None = None
        self._header_notes: dict[tuple[str, str], str] = {}   # (dépôt, fichier) → alerte
        self.pull_device = device_combo(self.backend.settings["default_device"])
        self.pull_device.setAccessibleName("Périphérique du modèle téléchargé")
        self.pull_device.currentIndexChanged.connect(self._size_note)
        self.pull_btn = QPushButton("Télécharger")
        self.pull_btn.clicked.connect(self.on_pull_clicked)
        self.warn = QLabel()
        self.warn.setWordWrap(True)
        self.warn.hide()
        self._problem: tuple[str, str] = ("", "")       # (dépôt, ce qui manque pour OVMS)

        srow = QHBoxLayout()
        srow.addWidget(self.search, 1)
        srow.addWidget(self.fmt_ov)
        srow.addWidget(self.gguf)
        prow = QHBoxLayout()
        prow.addWidget(self.source, 2)
        prow.addWidget(self.gguf_file, 1)
        prow.addWidget(QLabel("sur"))
        prow.addWidget(self.pull_device)
        prow.addWidget(self.pull_btn)
        lay = QVBoxLayout(self)
        lay.addLayout(srow)
        lay.addWidget(self.results, 1)
        lay.addLayout(prow)
        lay.addWidget(self.warn)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if not self.backend.pulling():
            # le périphérique par défaut a pu changer dans Réglages
            self.pull_device.setCurrentIndex(max(0, self.pull_device.findData(
                self.backend.settings["default_device"])))
        if not self._searched_once:      # aucune requête réseau tant que l'onglet n'est pas ouvert
            self._searched_once = True
            self.run_search()

    def _on_format(self, gguf: bool) -> None:
        self.gguf_file.setVisible(gguf)
        self.gguf_file.clear()
        self.run_search()

    # ----------------------------------------------------------------- recherche
    def _hf(self) -> str:
        return (self.backend.settings["hf_endpoint"] or "https://huggingface.co").rstrip("/")

    def _hf_get(self, url: str, headers: dict[bytes, bytes] | None = None) -> QNetworkReply:
        req = QNetworkRequest(QUrl(url))
        req.setTransferTimeout(15000)
        for key, value in (headers or {}).items():
            req.setRawHeader(key, value)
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
        installed = {m.name for m in self.backend.local_models(with_size=False)}
        for m in models if isinstance(models, list) else []:
            mid = m.get("id", "")
            downloads = f"{m.get('downloads', 0):,}".replace(",", " ")
            extra = [m.get("pipeline_tag") or "", f"{downloads} téléchargements"]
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
        self._problem = ("", "")
        self.warn.hide()
        if self._files_reply is not None:
            self._files_reply.abort()
        reply = self._hf_get(f"{self._hf()}/api/models/{quote(mid)}?blobs=true")
        self._files_reply = reply
        reply.finished.connect(lambda: self._on_files(reply, mid))

    def _on_files(self, reply: QNetworkReply, mid: str = "") -> None:
        current = reply is self._files_reply
        if current:
            self._files_reply = None
        reply.deleteLater()
        if not current or reply.error() != QNetworkReply.NoError:
            return
        try:
            info = json.loads(bytes(reply.readAll()).decode("utf-8"))
            self.apply_info(mid, info)
        except (ValueError, KeyError, TypeError, AttributeError):
            return

    def apply_info(self, mid: str, info: dict) -> None:
        """Réponse /api/models/<id>?blobs=true : tailles, fichiers GGUF, problèmes."""
        choices, hidden = gguf_choices(info)
        gguf = self.gguf.isChecked()
        self._problem = (mid, repo_problem(info, gguf))
        self._gguf_sizes, self._gguf_hidden = {}, hidden if gguf else 0
        self._repo_size = 0 if gguf else repo_total_size(info)
        if not gguf:
            self._mark_result(mid, self._repo_size)
            return self._size_note()
        self.gguf_file.blockSignals(True)
        self.gguf_file.clear()
        b = self._budget()
        best = fit.best_quant({n: s for n, s, _p in choices}, b.bytes) if b else ""
        for name, size, parts in choices:
            self._gguf_sizes[name] = (size, parts)
            # texte affiché : fichier + taille (+ verdict) ; donnée : le nom exact pour --gguf_filename
            note = ""
            if b and size:
                note = "  ·  " + fit.LABELS[fit.verdict(size, b.bytes, fit.CATALOG_CACHE_GIB)]
                note += "  ·  conseillé" if name == best else ""
            self.gguf_file.addItem(f"{name}  —  {size_text(size, parts)}{note}", name)
        names = [n for n, _s, _p in choices]
        preferred = (names.index(best) if best else
                     next((i for i, n in enumerate(names) if "q4_k_m" in n.lower()), 0))
        if choices:
            self.gguf_file.setCurrentIndex(preferred)
        self.gguf_file.blockSignals(False)
        self._size_note()
        self._check_header()

    def _check_header(self, *_args) -> None:
        """Lit l'en-tête du GGUF choisi (quelques Mo) : types que le moteur ne lira pas ?"""
        mid, name = self._problem[0], self.gguf_selected()
        if not self.gguf.isChecked() or not mid or name not in getattr(self, "_gguf_sizes", {}):
            return
        if (mid, name) in self._header_notes:
            return self._size_note()
        if self._header_reply is not None:
            self._header_reply.abort()
        reply = self._hf_get(f"{self._hf()}/{mid}/resolve/main/{quote(name)}",
                             {b"Range": f"bytes=0-{gguf_header.HEADER_BYTES - 1}".encode()})
        self._header_reply = reply
        reply.finished.connect(lambda: self._on_header(reply, mid, name))

    def _on_header(self, reply: QNetworkReply, mid: str, name: str) -> None:
        current = reply is self._header_reply
        if current:
            self._header_reply = None
        reply.deleteLater()
        if reply.error() != QNetworkReply.NoError:
            return
        try:
            counts, complete = gguf_header.tensor_types(bytes(reply.readAll()))
        except ValueError:
            return
        self._header_notes[(mid, name)] = gguf_header.unsupported_note(counts, complete)
        if current:
            self._size_note()

    def _budget(self) -> "fit.Budget | None":
        return fit.budget(self.pull_device.currentData() or "", self.backend.settings["gpu_budget_gib"])

    def gguf_selected(self) -> str:
        """Le fichier choisi dans la liste, ou celui tapé à la main."""
        i = self.gguf_file.currentIndex()
        if i >= 0 and self.gguf_file.currentText() == self.gguf_file.itemText(i):
            return self.gguf_file.itemData(i) or ""
        return self.gguf_file.currentText().strip()

    def _mark_result(self, mid: str, size: int) -> None:
        """Ajoute la taille à la ligne du modèle dans les résultats de recherche."""
        for row in range(self.results.count()):
            item = self.results.item(row)
            if item.data(Qt.UserRole) == mid and size and "· " + human_size(size) not in item.text():
                item.setText(f"{item.text()} · {human_size(size)}")

    def _size_note(self, *_args) -> None:
        """Taille de ce qui sera téléchargé, alerte mémoire, problèmes, annexes masquées."""
        if not hasattr(self, "_gguf_sizes"):
            return
        lines = []
        if self._problem[1]:
            lines.append("⚠ " + self._problem[1])
        if self.gguf.isChecked():
            size, parts = self._gguf_sizes.get(self.gguf_selected(), (0, 0))
        else:
            size, parts = self._repo_size, 1
        if size:
            text = "À télécharger : " + size_text(size, parts)
            total = mem_total()
            if total and size > total * 0.9:
                text = (f"⚠ {text} : plus que la mémoire de cette machine ({human_size(total)}), "
                        "le modèle ne pourra pas être chargé.")
            lines.append(text)
            b = self._budget()
            if b:
                cache = fit.CATALOG_CACHE_GIB
                v = fit.verdict(size, b.bytes, cache)
                room = fit.cache_room_gib(size, b.bytes)
                lines.append(
                    f"{'⚠ ' if v != fit.FITS else ''}Mémoire : {fit.LABELS[v]} — "
                    f"≈ {human_size(fit.need(size, cache))} avec un cache de {cache} Go, "
                    f"pour {human_size(b.bytes)} ({b.source})"
                    + (f" ; cache possible jusqu'à {room} Go." if room else "."))
        if self.gguf.isChecked():
            note = self._header_notes.get((self._problem[0], self.gguf_selected()), "")
            if note:
                lines.append("⚠ " + note)
        if self._gguf_hidden:
            lines.append(f"{self._gguf_hidden} fichier(s) annexe(s) masqué(s) (mmproj, MTP, dflash) : "
                         "ce ne sont pas des modèles à servir.")
        self.warn.setText("<br>".join(lines))
        self.warn.setVisible(bool(lines))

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
            QMessageBox.warning(self, "Télécharger un modèle", "Moteur introuvable : voir la page Moteur.")
            return
        if self._problem[0] == source and self._problem[1] and QMessageBox.question(
                self, "Télécharger un modèle",
                self._problem[1] + "\n\nTélécharger quand même ?") != QMessageBox.Yes:
            return
        gguf = self.gguf_selected() if self.gguf.isChecked() else ""
        gguf = gguf if gguf.endswith(".gguf") else ""
        if self._size_reply is not None:
            self._size_reply.abort()
        self.page.banner.started(source)
        self.pull_btn.setText("Annuler")
        reply = self._hf_get(f"{self._hf()}/api/models/{quote(source)}?blobs=true")
        self._size_reply = reply
        reply.finished.connect(lambda: self._on_size(reply, gguf))
        self.backend.pull(source, device=self.pull_device.currentData(), gguf_filename=gguf)

    def _on_size(self, reply: QNetworkReply, gguf: str) -> None:
        """Taille totale du dépôt Hugging Face, pour afficher un vrai pourcentage."""
        current = reply is self._size_reply
        if current:
            self._size_reply = None
        reply.deleteLater()
        if not current or reply.error() != QNetworkReply.NoError:
            return                      # réponse d'un téléchargement précédent : ignorée
        try:
            self.page.banner.total = repo_total_size(
                json.loads(bytes(reply.readAll()).decode("utf-8")), gguf)
        except (ValueError, AttributeError, TypeError):
            pass


class ModelsPage(QWidget):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.banner = PullBanner(backend)
        self.tabs = QTabWidget()
        self.installed = InstalledTab(self)
        self.catalog = CatalogTab(self)
        self.tabs.addTab(self.installed, "Installés")
        self.tabs.addTab(self.catalog, "Catalogue Hugging Face")
        lay = QVBoxLayout(self)
        lay.addWidget(self.banner)
        lay.addWidget(self.tabs, 1)
        backend.models_changed.connect(self.refresh)
        backend.state_changed.connect(lambda _s: self.refresh())
        backend.pull_finished.connect(self._on_pull_finished)
        self.refresh()

    def refresh(self) -> None:
        self.installed.refresh()
        self.tabs.setTabText(0, f"Installés ({self.installed.table.rowCount()})")

    def _on_pull_finished(self, status: str, _name: str) -> None:
        self.banner.finished(status)
        self.catalog.pull_btn.setText("Télécharger")


def repo_problem(info: dict, gguf: bool = False) -> str:
    """Ce qui empêche OVMS de servir un dépôt HF, d'après sa liste de fichiers ("" si rien).

    ovms --pull devine la tâche depuis config.json (ou model_index.json pour l'image) : un
    dépôt qui n'en a pas est refusé (« Could not infer model task »), vu le 2026-12-12 avec
    un paquet fait pour un autre moteur (omko). Un LLM OpenVINO a aussi besoin du
    tokeniseur converti (openvino_tokenizer.xml / openvino_detokenizer.xml).
    """
    files = {s.get("rfilename", "") for s in info.get("siblings", []) if isinstance(s, dict)}
    if not files:
        return ""                                   # liste absente : on ne conclut rien
    if gguf:
        return "" if any(f.endswith(".gguf") for f in files) else "Ce dépôt ne contient aucun fichier .gguf."
    if not files & {"config.json", "model_index.json"}:
        return ("Ce dépôt n'a pas de config.json : ce n'est pas un export OpenVINO standard "
                "(optimum-intel), OVMS ne saura pas quoi en faire. Voir la fiche du modèle.")
    if (info.get("pipeline_tag") in ("text-generation", "image-text-to-text")
            and "openvino_tokenizer.xml" not in files):
        if "tokenizer.json" in files:
            return ("Pas de openvino_tokenizer.xml (tokeniseur non converti) : après le téléchargement, "
                    "utilisez « Convertir le tokeniseur… » dans Modèles installés.")
        return ("Pas de openvino_tokenizer.xml : OVMS ne pourra pas servir ce modèle de texte "
                "(tokeniseur non converti).")
    return ""


_SPLIT = re.compile(r"-(\d{5})-of-(\d{5})\.gguf$")


def size_text(size: int, parts: int = 1) -> str:
    return human_size(size) + (f" en {parts} parties" if parts > 1 else "")


def mem_total() -> int:
    """Mémoire vive de la machine, en octets (0 si inconnue)."""
    try:
        for line in Path("/proc/meminfo").read_text().splitlines():
            if line.startswith("MemTotal:"):
                return int(line.split()[1]) * 1024
    except (OSError, ValueError, IndexError):
        pass
    return 0


def gguf_auxiliary(name: str) -> bool:
    """Fichier GGUF qui n'est pas un modèle à servir : projecteur de vision (mmproj), têtes
    MTP et modèles d'appoint du décodage spéculatif (dflash), rangés à part par unsloth."""
    base = name.rsplit("/", 1)[-1].lower()
    return (base.startswith(("mmproj", "mtp-", "dflash-")) or name.lower().startswith("mtp/"))


def gguf_choices(info: dict) -> tuple[list[tuple[str, int, int]], int]:
    """Les GGUF servables d'un dépôt : [(fichier à passer à --gguf_filename, taille totale,
    nombre de parties)], plus le nombre de fichiers annexes masqués.

    Un modèle découpé (…-00001-of-00003.gguf) se désigne par sa PREMIÈRE partie seulement
    (OVMS, demos/gguf/README.md) ; sa taille est la somme des parties.
    """
    groups: dict[str, list] = {}
    hidden = 0
    for f in info.get("siblings", []):
        name = f.get("rfilename", "") if isinstance(f, dict) else ""
        if not name.endswith(".gguf"):
            continue
        if gguf_auxiliary(name):
            hidden += 1
            continue
        m = _SPLIT.search(name)
        key = name[:m.start()] if m else name
        g = groups.setdefault(key, [name, 0, 0])
        if m and m.group(1) == "00001":
            g[0] = name
        g[1] += int(f.get("size") or 0)
        g[2] += 1
    return [tuple(g) for g in groups.values()], hidden


def repo_total_size(info: dict, gguf: str = "") -> int:
    """Somme des tailles de fichiers d'un dépôt HF (réponse de /api/models/<id>?blobs=true).

    En GGUF, une seule quantification est téléchargée : toutes ses parties si elle est
    découpée, aucun autre .gguf.
    """
    m = _SPLIT.search(gguf) if gguf else None
    prefix = gguf[:m.start()] if m else None
    total = 0
    for f in info.get("siblings", []):
        name = f.get("rfilename", "")
        if gguf and name.endswith(".gguf") and name != gguf:
            n = _SPLIT.search(name)
            if prefix is None or not n or name[:n.start()] != prefix:
                continue
        total += int(f.get("size") or 0)
    return total
