"""Page Moniteur : la machine (CPU, RAM, GPU, NPU), le processus OVMS et les métriques LLM d'OVMS,
en direct, avec un historique court. Dans l'esprit du moniteur de Strata."""
from __future__ import annotations

import time
from collections import deque

from PySide6.QtCore import QPointF, Qt, QTimer
from PySide6.QtGui import QColor, QPainter, QPainterPath, QPen
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtWidgets import (QAbstractItemView, QFrame, QGridLayout, QHeaderView, QLabel,
                               QSizePolicy, QTableWidget, QTableWidgetItem, QVBoxLayout, QWidget)

from . import sampler
from .backend import RUNNING, Backend, human_size

HISTORY = 120                       # points par courbe (2 min à 1 s)
VISIBLE_MS, HIDDEN_MS = 1000, 5000  # relevés : page affichée / cachée


class Sparkline(QWidget):
    """Petite courbe sans axes. Les valeurs None (inconnues) coupent la courbe."""

    def __init__(self, maximum: float | None = 100.0, color: str = "#3d8fe8") -> None:
        super().__init__()
        self.values: deque[float | None] = deque(maxlen=HISTORY)
        self.maximum = maximum
        self.color = QColor(color)
        self.setMinimumHeight(34)
        self.setSizePolicy(QSizePolicy.Expanding, QSizePolicy.Fixed)

    def push(self, value: float | None) -> None:
        self.values.append(value)
        self.update()

    def paintEvent(self, _event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.Antialiasing)
        w, h = self.width(), self.height() - 2
        known = [v for v in self.values if v is not None]
        top = self.maximum or max(known, default=1.0) or 1.0
        step = w / max(1, HISTORY - 1)
        x0 = w - step * (len(self.values) - 1)
        path, fill, started = QPainterPath(), QPainterPath(), False
        for i, v in enumerate(self.values):
            if v is None:
                started = False
                continue
            pt = QPointF(x0 + i * step, 1 + h - h * min(1.0, max(0.0, v / top)))
            if not started:
                path.moveTo(pt)
                fill.moveTo(QPointF(pt.x(), h + 1))
                fill.lineTo(pt)
                started = True
            else:
                path.lineTo(pt)
                fill.lineTo(pt)
        if known:
            area = QColor(self.color)
            area.setAlpha(45)
            last = fill.currentPosition()
            fill.lineTo(QPointF(last.x(), h + 1))
            p.fillPath(fill, area)
            p.setPen(QPen(self.color, 1.6))
            p.drawPath(path)


class Tile(QFrame):
    def __init__(self, title: str, color: str, maximum: float | None = 100.0) -> None:
        super().__init__()
        self.setObjectName("tile")
        self.title = QLabel(title)
        self.title.setObjectName("meta")
        self.value = QLabel("–")
        font = self.value.font()
        font.setPointSizeF(font.pointSizeF() * 1.6)
        self.value.setFont(font)
        self.detail = QLabel("")
        self.detail.setObjectName("meta")
        self.detail.setWordWrap(True)
        self.spark = Sparkline(maximum, color)
        lay = QVBoxLayout(self)
        lay.addWidget(self.title)
        lay.addWidget(self.value)
        lay.addWidget(self.spark)
        lay.addWidget(self.detail)
        self.setAccessibleName(title)

    def set(self, value: str, detail: str, point: float | None) -> None:
        self.value.setText(value)
        self.detail.setText(detail)
        self.spark.push(point)
        self.setToolTip(f"{self.title.text()} : {value}\n{detail}")


def pct(v: float | None) -> str:
    return "?" if v is None else f"{v:.0f} %"


def ms(v: float | None) -> str:
    if v is None:
        return "–"
    return f"{v / 1000:.2f} s" if v >= 1000 else f"{v:.0f} ms"


COLUMNS = ["Modèle", "État", "Jetons/s", "Jetons générés", "Jetons lus", "TTFT moyen",
           "TPOT moyen", "Cache KV", "En cours"]


class MonitorPage(QWidget):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.sampler = sampler.Sampler()
        self._metrics_prev: dict | None = None
        self._metrics_t: float | None = None
        self._reply: QNetworkReply | None = None
        self.graphs: list[sampler.GraphStats] = []

        self.cpu = Tile("Processeur", "#3d8fe8")
        self.mem = Tile("Mémoire", "#8e6ad8")
        self.gpu = Tile("GPU (Xe)", "#3dbf7a")
        self.npu = Tile("NPU", "#e8a33d")
        self.ovms = Tile("Serveur OVMS", "#d85a6a", maximum=None)
        self.tok = Tile("Débit de génération", "#3dbfbf", maximum=None)
        grid = QGridLayout()
        for i, t in enumerate((self.cpu, self.mem, self.gpu, self.npu, self.ovms, self.tok)):
            grid.addWidget(t, i // 3, i % 3)

        self.table = QTableWidget(0, len(COLUMNS))
        self.table.setHorizontalHeaderLabels(COLUMNS)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QAbstractItemView.NoEditTriggers)
        self.table.setSelectionBehavior(QAbstractItemView.SelectRows)
        header = self.table.horizontalHeader()
        header.setSectionResizeMode(QHeaderView.ResizeToContents)
        header.setSectionResizeMode(0, QHeaderView.Stretch)
        self.table.setAccessibleName("Métriques par modèle")
        self.note = QLabel()
        self.note.setObjectName("meta")
        self.note.setWordWrap(True)
        sources = QLabel("Sources : /proc, sysfs du GPU (xe) et du NPU (intel_vpu), fdinfo du processus "
                         "OVMS, hwmon ; /metrics d'OVMS pour les modèles. Rien ne demande de droits.")
        sources.setObjectName("meta")
        sources.setWordWrap(True)

        lay = QVBoxLayout(self)
        lay.addLayout(grid)
        lay.addWidget(QLabel("Modèles servis"))
        lay.addWidget(self.table, 1)
        lay.addWidget(self.note)
        lay.addWidget(sources)

        self.timer = QTimer(self)
        self.timer.timeout.connect(self.tick)
        self.timer.start(HIDDEN_MS)
        self.tick()

    def showEvent(self, event) -> None:
        self.timer.setInterval(VISIBLE_MS)
        super().showEvent(event)

    def hideEvent(self, event) -> None:
        self.timer.setInterval(HIDDEN_MS)
        super().hideEvent(event)

    # ------------------------------------------------------------------- relevés
    def tick(self) -> None:
        s = self.sampler.sample(self.backend.server_pid())
        self.show_snapshot(s)
        if self.backend.state == RUNNING and self.backend.metrics_on:
            self.fetch_metrics()
        elif not self.backend.metrics_on:
            self.show_graphs([], "Métriques d'OVMS désactivées (Réglages) ou non prises en charge "
                                 "par ce moteur : pas de débits par modèle.")
        else:
            self.show_graphs([], "Serveur arrêté.")

    def show_snapshot(self, s: sampler.Snapshot) -> None:
        extra = []
        if s.temp is not None:
            extra.append(f"{s.temp:.0f} °C")
        if s.battery_w is not None:
            extra.append(f"batterie {s.battery_w:.1f} W")
        self.cpu.set(pct(s.cpu), " · ".join(extra) or "toute la machine", s.cpu)

        mem_pct = 100.0 * s.mem_used / s.mem_total if s.mem_total else None
        swap = f" · swap {human_size(s.swap_used)} / {human_size(s.swap_total)}" if s.swap_total else ""
        self.mem.set(f"{human_size(s.mem_used)} / {human_size(s.mem_total)}", f"utilisée{swap}", mem_pct)

        freqs = " · ".join(f"{'calcul' if gt == 'gt0' else 'média' if gt == 'gt1' else gt} "
                           f"{act} / {mx} MHz" for gt, (act, mx) in s.gpu_freq.items())
        if s.ovms_gpu is not None:
            engines = ", ".join(f"{e} {v:.0f} %" for e, v in sorted(s.ovms_gpu_engines.items()) if v >= 1)
            detail = f"OVMS {pct(s.ovms_gpu)}{' (' + engines + ')' if engines else ''} · {freqs}"
            self.gpu.set(pct(s.ovms_gpu), detail, s.ovms_gpu)
        else:
            act = s.gpu_freq.get("gt0", (0, 0))
            load = 100.0 * act[0] / act[1] if act[1] else None
            self.gpu.set(f"{act[0]} MHz" if s.gpu_freq else "?",
                         (freqs or "GPU xe introuvable") + " · charge d'OVMS : serveur non géré ici", load)

        if s.present_npu:
            self.npu.set(pct(s.npu), f"{s.npu_freq} / {s.npu_max} MHz · mémoire {human_size(s.npu_memory)}",
                         s.npu)
        else:
            self.npu.set("absent", "pas de NPU (accel) sur cette machine", None)

        if s.ovms_rss is not None:
            parts = [f"CPU {pct(s.ovms_cpu)}"]
            if s.ovms_gpu_memory is not None:
                parts.append(f"mémoire GPU {human_size(s.ovms_gpu_memory)}")
            if s.ovms_npu_memory is not None:
                parts.append(f"mémoire NPU {human_size(s.ovms_npu_memory)}")
            total = s.ovms_rss + (s.ovms_gpu_memory or 0) + (s.ovms_npu_memory or 0)
            self.ovms.set(human_size(s.ovms_rss), "RAM · " + " · ".join(parts), float(total))
        else:
            self.ovms.set("–", "aucun serveur lancé par ovms-gui", None)

    def fetch_metrics(self) -> None:
        if self._reply is not None:
            return
        reply = self.backend.nam.get(self.backend.request("/metrics", timeout_ms=3000))
        self._reply = reply
        reply.finished.connect(lambda: self._on_metrics(reply))

    def _on_metrics(self, reply: QNetworkReply) -> None:
        self._reply = None
        reply.deleteLater()
        if reply.error() != QNetworkReply.NoError:
            return self.show_graphs([], f"/metrics illisible : {reply.errorString()}")
        now = time.monotonic()
        rows = sampler.parse_prometheus(bytes(reply.readAll()).decode("utf-8", "replace"))
        dt = now - self._metrics_t if self._metrics_t else 0.0
        graphs, self._metrics_prev = sampler.graph_stats(rows, self._metrics_prev, dt)
        self._metrics_t = now
        note = ("" if graphs else "Aucune métrique de modèle pour l'instant (elles apparaissent au "
                "premier chargement). ")
        note += ("Les débits et le cache KV ne couvrent que le continuous batching (CPU, GPU) : "
                 "les modèles sur NPU et les servables « stateful » n'en publient pas. Les jetons "
                 "sont comptés à la fin de chaque requête.")
        self.show_graphs(graphs, note)

    def show_graphs(self, graphs: list[sampler.GraphStats], note: str) -> None:
        self.graphs = graphs
        self.note.setText(note)
        rate = sum(g.gen_rate or 0.0 for g in graphs) if graphs else None
        busy = [g.name for g in graphs if (g.gen_rate or 0) > 0]
        self.tok.set("–" if rate is None else f"{rate:.1f} jetons/s",
                     ("en cours : " + ", ".join(busy)) if busy else "tous modèles, d'après /metrics",
                     rate)
        self.table.setRowCount(len(graphs))
        for r, g in enumerate(graphs):
            state = "chargé" if g.loaded else "déchargé" if g.loaded is False else "?"
            kv = "–" if g.kv_percent is None else f"{g.kv_percent:.0f} %" + (
                f" de {human_size(g.kv_bytes)}" if g.kv_bytes else "")
            cells = [g.name, state, "–" if g.gen_rate is None else f"{g.gen_rate:.1f}",
                     f"{g.generated:.0f}", f"{g.prompt:.0f}", ms(g.ttft_ms), ms(g.tpot_ms), kv,
                     "–" if g.in_flight is None else f"{g.in_flight:.0f}"]
            for c, text in enumerate(cells):
                item = QTableWidgetItem(text)
                if c:
                    item.setTextAlignment(Qt.AlignRight | Qt.AlignVCenter)
                self.table.setItem(r, c, item)
