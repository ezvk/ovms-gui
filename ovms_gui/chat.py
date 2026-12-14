"""Fenêtre de chat : API OpenAI d'OVMS (/v3/chat/completions) en streaming."""

from __future__ import annotations

import json
import time

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtNetwork import QNetworkReply, QNetworkRequest
from PySide6.QtWidgets import (QApplication, QCheckBox, QComboBox, QDoubleSpinBox, QMenu, QToolButton, QFrame, QHBoxLayout,
                               QLabel, QPushButton, QScrollArea, QSizePolicy, QSpinBox, QTextEdit, QVBoxLayout, QWidget)

from .backend import ERROR, EXTERNAL, RUNNING, STARTING, STOPPED, Backend


class Bubble(QFrame):
    def __init__(self, role: str) -> None:
        super().__init__()
        self.role = role
        self.setObjectName("user" if role == "user" else "assistant")
        self.setSizePolicy(QSizePolicy.Preferred, QSizePolicy.Maximum)
        lay = QVBoxLayout(self)
        lay.setContentsMargins(12, 8, 12, 8)
        lay.setSpacing(4)
        self.think = QLabel()
        self.think.setObjectName("think")
        self.body = QLabel()
        self.meta = QLabel()
        self.meta.setObjectName("meta")
        for lab in (self.think, self.body, self.meta):     # meta porte aussi les erreurs
            lab.setWordWrap(True)
            lab.setTextInteractionFlags(Qt.TextSelectableByMouse | Qt.TextSelectableByKeyboard
                                        | Qt.LinksAccessibleByMouse)
            lab.setOpenExternalLinks(True)
            lab.setContextMenuPolicy(Qt.CustomContextMenu)
            lab.customContextMenuRequested.connect(lambda pos, l=lab: self._menu(l, pos))
        self.setContextMenuPolicy(Qt.CustomContextMenu)
        self.customContextMenuRequested.connect(lambda pos: self._menu(self, pos))
        self.copy_btn = QToolButton(text="Copier")
        self.copy_btn.setToolTip("Copier tout le message (erreur comprise)")
        self.copy_btn.setAutoRaise(True)
        self.copy_btn.clicked.connect(self.copy_all)
        self.copy_btn.setVisible(role != "user")     # question : clic droit, pas de ligne en plus
        self.body.setTextFormat(Qt.PlainText if role == "user" else Qt.MarkdownText)
        self.think.setTextFormat(Qt.PlainText)
        self.think.hide()
        self.meta.hide()
        lay.addWidget(self.think)
        lay.addWidget(self.body)
        foot = QHBoxLayout()
        foot.addWidget(self.meta, 1)
        foot.addWidget(self.copy_btn, 0, Qt.AlignRight | Qt.AlignBottom)
        lay.addLayout(foot)
        self._raw = ""

    def full_text(self) -> str:
        """Le message tel qu'il s'affiche : réflexion, réponse (texte d'origine), pied."""
        parts = [self.think.text() if self.think.isVisible() else "", self._raw,
                 self.meta.text() if self.meta.isVisible() else ""]
        return "\n\n".join(p for p in parts if p)

    def copy_all(self) -> None:
        QApplication.clipboard().setText(self.full_text())

    def _menu(self, widget: QWidget, pos) -> None:
        menu = QMenu(self)
        if isinstance(widget, QLabel) and widget.hasSelectedText():
            menu.addAction("Copier la sélection",
                           lambda: QApplication.clipboard().setText(widget.selectedText()))
        menu.addAction("Copier le message", self.copy_all)
        menu.exec(widget.mapToGlobal(pos))

    def set_text(self, text: str, reasoning: str = "", final: bool = True) -> None:
        # Texte brut pendant le flux (le Markdown est re-analysé en entier à chaque rendu),
        # Markdown une fois la réponse complète.
        if self.role != "user":
            self.body.setTextFormat(Qt.MarkdownText if final else Qt.PlainText)
        self._raw = text
        self.body.setText(text)
        self.body.setVisible(bool(text))
        self.think.setVisible(bool(reasoning))
        if reasoning:
            self.think.setText("Réflexion : " + reasoning.strip())

    def set_meta(self, text: str) -> None:
        self.meta.setText(text)
        self.meta.setVisible(bool(text))


class ChatPage(QWidget):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.messages: list[dict] = []
        self.reply: QNetworkReply | None = None
        self.bubble: Bubble | None = None
        self._buf = b""
        self._text = ""
        self._reasoning = ""
        self._usage: dict | None = None
        self._t0 = 0.0
        self._t_first = 0.0
        self._model = ""
        self._waiting_server = False
        self._dirty = False

        top = QHBoxLayout()
        self.model_box = QComboBox()
        self.model_box.setMinimumWidth(320)
        self.model_box.setAccessibleName("Modèle de la discussion")
        self.new_btn = QPushButton("Nouvelle discussion")
        self.new_btn.setShortcut(QKeySequence("Ctrl+N"))
        self.new_btn.setToolTip("Nouvelle discussion (Ctrl+N)")
        self.new_btn.clicked.connect(self.clear)
        top.addWidget(QLabel("Modèle :"))
        top.addWidget(self.model_box, 1)
        self.gen_btn = QToolButton(text="⚙ Génération")
        self.gen_btn.setCheckable(True)
        self.gen_btn.setToolTip("Température et nombre maximal de jetons par réponse")
        self.gen_btn.toggled.connect(self._toggle_gen)
        top.addWidget(self.gen_btn)
        top.addWidget(self.new_btn)

        s = backend.settings
        self.gen_panel = QWidget()
        gp = QHBoxLayout(self.gen_panel)
        gp.setContentsMargins(0, 0, 0, 0)
        self.temp_chk = QCheckBox("Température")
        self.temp_chk.setToolTip("Coché : la température ci-dessous est envoyée au serveur.\n"
                                 "Décoché : le serveur garde son défaut.")
        self.temp_spin = QDoubleSpinBox()
        self.temp_spin.setRange(0.0, 2.0)
        self.temp_spin.setSingleStep(0.05)
        self.temp_spin.setDecimals(2)
        self.temp_spin.setValue(float(s["temperature"]))
        self.temp_chk.setChecked(bool(s["temperature_set"]))
        self.temp_spin.setEnabled(self.temp_chk.isChecked())
        self.max_spin = QSpinBox()
        self.max_spin.setRange(0, 131072)
        self.max_spin.setSpecialValueText("défaut serveur")
        self.max_spin.setToolTip("Nombre maximal de jetons par réponse ; 0 = défaut du serveur.")
        self.max_spin.setValue(int(s["max_tokens"]))
        gp.addWidget(self.temp_chk)
        gp.addWidget(self.temp_spin)
        gp.addSpacing(18)
        gp.addWidget(QLabel("Jetons max :"))
        gp.addWidget(self.max_spin)
        gp.addStretch(1)
        self.gen_panel.hide()
        self.temp_chk.toggled.connect(self._on_gen_changed)
        self.temp_spin.valueChanged.connect(self._on_gen_changed)
        self.max_spin.valueChanged.connect(self._on_gen_changed)

        self.area = QScrollArea()
        self.area.setWidgetResizable(True)
        self.area.setFrameShape(QFrame.NoFrame)
        holder = QWidget()
        self.col = QVBoxLayout(holder)
        self.col.setContentsMargins(4, 4, 4, 4)
        self.col.setSpacing(10)
        self.hint = QLabel()
        self.hint.setAlignment(Qt.AlignCenter)
        self.hint.setWordWrap(True)
        self.hint.setObjectName("meta")
        self.col.addWidget(self.hint)
        self.col.addStretch(1)
        self.area.setWidget(holder)
        bar = self.area.verticalScrollBar()
        bar.rangeChanged.connect(lambda _a, b: self._stick and bar.setValue(b))
        self._stick = True
        bar.valueChanged.connect(lambda v: setattr(self, "_stick", v >= bar.maximum() - 4))

        bottom = QHBoxLayout()
        self.input = QTextEdit()
        self.input.setPlaceholderText("Écrire un message…  (Entrée : envoyer · Maj+Entrée : nouvelle ligne"
                                      " · Échap : arrêter)")
        self.input.setAccessibleName("Message")
        self.input.setFixedHeight(76)
        self.input.setAcceptRichText(False)
        self.input.installEventFilter(self)
        self.send_btn = QPushButton("Envoyer")
        self.send_btn.setDefault(True)
        self.send_btn.setFixedHeight(76)
        self.send_btn.clicked.connect(self.on_send_clicked)
        QShortcut(QKeySequence(Qt.Key_Escape), self, self.stop)
        bottom.addWidget(self.input, 1)
        bottom.addWidget(self.send_btn)

        lay = QVBoxLayout(self)
        lay.addLayout(top)
        lay.addWidget(self.gen_panel)
        lay.addWidget(self.area, 1)
        lay.addLayout(bottom)

        self.flush = QTimer(self)
        self.flush.setInterval(60)
        self.flush.timeout.connect(self._render)
        backend.models_changed.connect(self.refresh_models)
        backend.state_changed.connect(self._on_state)
        self.refresh_models()

    # ----------------------------------------------------------------- modèles
    def refresh_models(self) -> None:
        current = self.model_box.currentText()
        names = self.backend.chat_models()
        self.model_box.blockSignals(True)
        self.model_box.clear()
        self.model_box.addItems(names)
        if current in names:
            self.model_box.setCurrentText(current)
        self.model_box.blockSignals(False)
        self.hint.setText("Posez une question pour commencer." if names else
                          "Aucun modèle de texte activé.\nTéléchargez-en un dans la page « Modèles ».")
        self.hint.setVisible(not self.messages)

    # ------------------------------------------------------------- génération
    def _toggle_gen(self, on: bool) -> None:
        self.gen_panel.setVisible(on)

    def _on_gen_changed(self, *_args) -> None:
        self.temp_spin.setEnabled(self.temp_chk.isChecked())
        s = self.backend.settings
        s["temperature"] = round(self.temp_spin.value(), 2)
        s["temperature_set"] = self.temp_chk.isChecked()
        s["max_tokens"] = self.max_spin.value()
        s.save()

    # -------------------------------------------------------------------- saisie
    def eventFilter(self, obj, event) -> bool:
        if obj is self.input and event.type() == QEvent.KeyPress:
            if event.key() in (Qt.Key_Return, Qt.Key_Enter) and not (event.modifiers() & Qt.ShiftModifier):
                self.on_send_clicked()
                return True
        return super().eventFilter(obj, event)

    def _add_bubble(self, role: str) -> Bubble:
        b = Bubble(role)
        row = QHBoxLayout()
        if role == "user":
            row.addStretch(1)
            row.addWidget(b, 4)
        else:
            row.addWidget(b, 1)
        self.col.insertLayout(self.col.count() - 1, row)
        self.hint.hide()
        self._stick = True
        return b

    def clear(self) -> None:
        self.stop()
        self.messages.clear()
        while self.col.count() > 2:
            item = self.col.takeAt(1)
            lay = item.layout()
            while lay and lay.count():
                w = lay.takeAt(0).widget()
                if w:
                    w.deleteLater()
        self.hint.show()

    def on_send_clicked(self) -> None:
        if self.reply is not None or self._waiting_server:
            self.stop()
            return
        text = self.input.toPlainText().strip()
        model = self.model_box.currentText()
        if not text or not model:
            return
        self.input.clear()
        self._model = model                  # figé au clic : la liste peut changer pendant l'attente
        self.messages.append({"role": "user", "content": text})
        self._add_bubble("user").set_text(text)
        self.bubble = self._add_bubble("assistant")
        self.send_btn.setText("Arrêter")
        if self.backend.state in (RUNNING, EXTERNAL):
            self._post()
        else:
            self._waiting_server = True
            self.bubble.set_text("*Démarrage du serveur…*")
            if self.backend.state != STARTING:
                self.backend.start()

    def _on_state(self, state: str) -> None:
        if not self._waiting_server:
            return
        if state in (RUNNING, EXTERNAL):
            self._waiting_server = False
            self._post()
        elif state in (ERROR, STOPPED):
            self._waiting_server = False
            self._finish(error="Le serveur a été arrêté." if state == STOPPED
                         else "Le serveur n'a pas pu démarrer (voir la page « Journal »).")

    # ------------------------------------------------------------------ requête
    def _build_body(self, messages: list[dict]) -> dict:
        """Corps de la requête : consigne système, puis température et jetons max seulement
        s'ils sont demandés (sinon le serveur garde ses défauts)."""
        s = self.backend.settings
        msgs = list(messages)
        system = s["system_prompt"].strip()
        if system:
            msgs.insert(0, {"role": "system", "content": system})
        body = {"model": self._model, "messages": msgs, "stream": True,
                "stream_options": {"include_usage": True}}
        if s["temperature_set"]:
            body["temperature"] = float(s["temperature"])
        if int(s["max_tokens"]) > 0:
            body["max_tokens"] = int(s["max_tokens"])
        return body

    def _post(self) -> None:
        body = self._build_body(self.messages)
        req = self.backend.request("/v3/chat/completions")
        req.setHeader(QNetworkRequest.ContentTypeHeader, "application/json")
        self._buf, self._text, self._reasoning, self._usage = b"", "", "", None
        self._t0, self._t_first = time.monotonic(), 0.0
        self.bubble.set_text("*Chargement du modèle…*  (la première fois sur GPU ou NPU, il est compilé)",
                             final=True)
        self.reply = self.backend.nam.post(req, json.dumps(body).encode("utf-8"))
        self.reply.readyRead.connect(self._on_data)
        self.reply.finished.connect(self._on_finished)
        self.flush.start()

    def _on_data(self) -> None:
        self._buf += bytes(self.reply.readAll())
        while b"\n" in self._buf:
            line, self._buf = self._buf.split(b"\n", 1)
            line = line.strip()
            if not line.startswith(b"data:"):
                continue
            payload = line[5:].strip()
            if payload == b"[DONE]":
                continue
            try:
                chunk = json.loads(payload)
            except ValueError:
                continue
            if chunk.get("usage"):
                self._usage = chunk["usage"]
            for choice in chunk.get("choices") or []:
                delta = choice.get("delta") or {}
                content, reasoning = delta.get("content") or "", delta.get("reasoning_content") or ""
                if (content or reasoning) and not self._t_first:
                    self._t_first = time.monotonic()
                self._text += content
                self._reasoning += reasoning
            self._dirty = True

    def _render(self) -> None:
        if self._dirty and self.bubble:
            self._dirty = False
            self.bubble.set_text(self._text or "…", self._reasoning, final=False)

    def _on_finished(self) -> None:
        reply, self.reply = self.reply, None
        if reply is None:
            return
        error = ""
        if reply.error() == QNetworkReply.OperationCanceledError:
            error = "" if self._text else "Annulé."
        elif reply.error() != QNetworkReply.NoError:
            detail = (self._buf + bytes(reply.readAll())).decode("utf-8", "replace").strip()
            try:
                err = json.loads(detail).get("error", detail)
                detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            except (ValueError, AttributeError):
                pass
            error = f"{reply.errorString()}" + (f"\n{detail}" if detail else "")
        reply.deleteLater()
        self._finish(error)

    def _finish(self, error: str = "") -> None:
        self.flush.stop()
        self.send_btn.setText("Envoyer")
        if self.bubble is None:
            return
        # Les rôles doivent alterner (les gabarits stricts, Gemma par ex., refusent deux tours
        # « user » de suite) : une réponse partielle est gardée, une question sans réponse retirée.
        if self._text:
            self.messages.append({"role": "assistant", "content": self._text})
        elif self.messages and self.messages[-1]["role"] == "user":
            self.messages.pop()              # la question peut être renvoyée
        self.bubble.set_text(self._text or ("" if error else "*(réponse vide)*"), self._reasoning)
        if error:
            self.bubble.set_meta("Erreur : " + error)
        else:
            tokens = (self._usage or {}).get("completion_tokens")
            now = time.monotonic()
            if tokens and self._t_first and now > self._t_first:
                # débit mesuré depuis le premier jeton : le chargement ou la compilation n'y entre pas
                self.bubble.set_meta(f"{tokens} jetons · {tokens / (now - self._t_first):.1f} jetons/s"
                                     f" · premier jeton après {self._t_first - self._t0:.1f} s"
                                     .replace(".", ","))
        self.bubble = None

    def stop(self) -> None:
        if self._waiting_server:
            self._waiting_server = False
            self._finish(error="Annulé.")
        if self.reply is not None:
            self.reply.abort()
