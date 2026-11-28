"""Fenêtre principale, icône de la zone de notification et point d'entrée."""

from __future__ import annotations

import argparse
import os
import signal
import sys

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QAction, QCloseEvent, QGuiApplication
from PySide6.QtNetwork import QLocalServer, QLocalSocket
from PySide6.QtWidgets import QApplication, QMainWindow, QMenu, QSystemTrayIcon, QTabWidget

from . import APP_NAME, __version__
from .backend import ERROR, EXTERNAL, RUNNING, STARTING, STATE_LABELS, STOPPED, Backend
from .chat import ChatPage
from .config import Settings
from .icons import app_icon
from .models_page import ModelsPage
from .pages import ServerPage, SettingsPage

STYLE = """
QFrame#user { background: palette(highlight); border-radius: 10px; }
QFrame#user QLabel { color: palette(highlighted-text); }
QFrame#assistant { background: palette(alternate-base); border-radius: 10px; }
QLabel#think { color: palette(placeholder-text); font-style: italic; }
QLabel#meta { color: palette(placeholder-text); font-size: 11px; }
"""


class MainWindow(QMainWindow):
    def __init__(self, backend: Backend) -> None:
        super().__init__()
        self.backend = backend
        self.really_quit = False
        self.setWindowTitle("OVMS")
        self.resize(920, 680)
        self.tabs = QTabWidget()
        self.chat = ChatPage(backend)
        self.models = ModelsPage(backend)
        self.server = ServerPage(backend)
        self.settings_page = SettingsPage(backend)
        self.tabs.addTab(self.chat, "Chat")
        self.tabs.addTab(self.models, "Modèles")
        self.tabs.addTab(self.server, "Serveur")
        self.tabs.addTab(self.settings_page, "Réglages")
        self.setCentralWidget(self.tabs)
        backend.state_changed.connect(self.on_state)
        self.on_state(backend.state)

    def on_state(self, state: str) -> None:
        self.setWindowIcon(app_icon(state))
        self.statusBar().showMessage(f"Serveur : {STATE_LABELS[state]}")

    def show_tab(self, widget) -> None:
        self.tabs.setCurrentWidget(widget)
        self.bring_up()

    def bring_up(self) -> None:
        self.show()
        self.setWindowState(self.windowState() & ~Qt.WindowMinimized)
        self.raise_()
        self.activateWindow()

    def closeEvent(self, event: QCloseEvent) -> None:
        # Comme Ollama : fermer la fenêtre laisse l'application dans la zone de notification.
        if self.really_quit or not QSystemTrayIcon.isSystemTrayAvailable():
            event.accept()
            if not self.really_quit:
                QApplication.instance().quit()
        else:
            event.ignore()
            self.hide()


class Tray(QSystemTrayIcon):
    def __init__(self, backend: Backend, window: MainWindow) -> None:
        super().__init__(app_icon(backend.state))
        self.backend = backend
        self.window = window
        menu = QMenu()
        self.status_action = menu.addAction("")
        self.status_action.setEnabled(False)
        menu.addSeparator()
        menu.addAction("Ouvrir le chat", lambda: window.show_tab(window.chat))
        self.toggle_action = menu.addAction("Démarrer le serveur", self.toggle_server)
        self.models_menu = menu.addMenu("Modèles")
        self.models_menu.aboutToShow.connect(self.fill_models)
        menu.addAction("Gérer les modèles…", lambda: window.show_tab(window.models))
        menu.addSeparator()
        menu.addAction("Copier l'URL de l'API", window.server.copy_url)
        menu.addAction("Journal du serveur", lambda: window.show_tab(window.server))
        menu.addAction("Réglages", lambda: window.show_tab(window.settings_page))
        menu.addSeparator()
        menu.addAction("Quitter", self.quit)
        self.menu = menu
        self.setContextMenu(menu)
        self.activated.connect(self.on_activated)
        backend.state_changed.connect(self.on_state)
        backend.models_changed.connect(self.fill_models)
        backend.pull_finished.connect(self.on_pull_finished)
        self.on_state(backend.state)
        self.fill_models()

    def on_state(self, state: str) -> None:
        previous = getattr(self, "_state", None)
        self._state = state
        self.setIcon(app_icon(state))
        self.setToolTip(f"OVMS — {STATE_LABELS[state]}")
        self.status_action.setText(f"OVMS : {STATE_LABELS[state]}")
        self.toggle_action.setText("Arrêter le serveur" if state in (RUNNING, STARTING)
                                   else "Démarrer le serveur")
        self.toggle_action.setEnabled(state != EXTERNAL)
        if state == ERROR and previous != ERROR:
            self.showMessage("OVMS", "Le serveur s'est arrêté sur une erreur. Voir le journal.",
                             QSystemTrayIcon.Warning)

    def toggle_server(self) -> None:
        if self.backend.is_managed():
            self.backend.stop()
        else:
            self.backend.start()

    def fill_models(self) -> None:
        self.models_menu.clear()
        models = self.backend.local_models(with_size=False)
        if not models:
            self.models_menu.addAction("Aucun modèle installé").setEnabled(False)
        for m in models:
            action = QAction(m.name, self.models_menu)
            action.setCheckable(True)
            action.setChecked(m.enabled)
            action.triggered.connect(lambda checked, name=m.name: self.set_enabled(name, checked))
            self.models_menu.addAction(action)

    def set_enabled(self, name: str, enabled: bool) -> None:
        ok, out = self.backend.enable(name) if enabled else self.backend.disable(name)
        if not ok:
            self.showMessage("OVMS", out or "La commande ovms a échoué.", QSystemTrayIcon.Warning)

    def on_pull_finished(self, ok: bool, name: str) -> None:
        self.showMessage("OVMS", f"{name} : " + ("téléchargement terminé." if ok
                                                 else "téléchargement interrompu ou en échec."))

    def on_activated(self, reason) -> None:
        if reason in (QSystemTrayIcon.Trigger, QSystemTrayIcon.DoubleClick):
            if self.window.isVisible() and self.window.isActiveWindow():
                self.window.hide()
            else:
                self.window.bring_up()

    def quit(self) -> None:
        self.window.really_quit = True
        QApplication.instance().quit()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog=APP_NAME, description="Interface de bureau pour OpenVINO Model Server")
    parser.add_argument("--hidden", action="store_true", help="démarrer réduit dans la zone de notification")
    parser.add_argument("--version", action="version", version=f"{APP_NAME} {__version__}")
    remote = parser.add_mutually_exclusive_group()
    remote.add_argument("--stop-server", action="store_true",
                        help="arrêter le serveur OVMS de l'instance en cours (libère le GPU) et attendre l'arrêt")
    remote.add_argument("--start-server", action="store_true",
                        help="démarrer le serveur OVMS (lance l'application dans le tray si besoin)")
    remote.add_argument("--status", action="store_true", help="afficher l'état du serveur")
    args, qt_args = parser.parse_known_args(sys.argv[1:] if argv is None else argv)

    app = QApplication([APP_NAME, *qt_args])
    app.setApplicationName(APP_NAME)
    app.setApplicationDisplayName("OVMS")
    QGuiApplication.setDesktopFileName(APP_NAME)
    app.setQuitOnLastWindowClosed(False)
    app.setWindowIcon(app_icon())
    app.setStyleSheet(STYLE)

    # --- instance unique : un second lancement ré-affiche la fenêtre existante ---
    socket_name = f"{APP_NAME}-{os.getuid()}"
    command = ("stop" if args.stop_server else "start" if args.start_server
               else "status" if args.status else "show")
    probe = QLocalSocket()
    probe.connectToServer(socket_name)
    if probe.waitForConnected(300):
        probe.write(command.encode() + b"\n")
        probe.waitForBytesWritten(300)
        if command != "show":
            answer = b""
            while b"\n" not in answer and probe.waitForReadyRead(30000):
                answer += bytes(probe.readAll())
            print(answer.decode().strip() or "pas de réponse")
            return 0 if answer.strip() else 1
        return 0
    if command in ("stop", "status"):          # aucune instance : rien à arrêter
        print(STOPPED)
        return 0
    if command == "start":
        args.hidden = True
    QLocalServer.removeServer(socket_name)
    ipc = QLocalServer()
    ipc.listen(socket_name)

    settings = Settings()
    backend = Backend(settings)
    window = MainWindow(backend)

    def on_ipc() -> None:
        conn = ipc.nextPendingConnection()

        def handle() -> None:
            if not conn.canReadLine():
                return
            cmd = bytes(conn.readLine()).decode().strip()
            if cmd == "stop":
                window.chat.stop()
                backend.stop(wait=True)        # ne répond qu'une fois le GPU réellement libéré
            elif cmd == "start":
                backend.start()
            elif cmd != "status":
                window.bring_up()
            state = STOPPED if cmd == "stop" and not backend.is_managed() else backend.state
            conn.write(state.encode() + b"\n")
            conn.flush()
            conn.disconnectFromServer()
        conn.readyRead.connect(handle)
        conn.disconnected.connect(conn.deleteLater)
        handle()
    ipc.newConnection.connect(on_ipc)

    tray = None
    if QSystemTrayIcon.isSystemTrayAvailable():
        tray = Tray(backend, window)
        tray.show()
    else:
        # Pas d'hôte StatusNotifier (waybar sans module « tray », par ex.) : on réessaie plus tard.
        def retry() -> None:
            nonlocal tray
            if tray is None and QSystemTrayIcon.isSystemTrayAvailable():
                tray = Tray(backend, window)
                tray.show()
                retry_timer.stop()
        retry_timer = QTimer()
        retry_timer.setInterval(5000)
        retry_timer.timeout.connect(retry)
        retry_timer.start()

    if not args.hidden:
        window.show()
    if not backend.ovms:
        window.show_tab(window.settings_page)
    elif settings["start_server_on_launch"] or args.start_server:
        QTimer.singleShot(600, lambda: backend.state != EXTERNAL and backend.start())

    def shutdown() -> None:
        window.chat.stop()
        backend.cancel_pull()
        backend.stop(wait=True)
    app.aboutToQuit.connect(shutdown)

    # Ctrl+C / SIGTERM : sortie propre (et arrêt du serveur)
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: app.quit())
    tick = QTimer()
    tick.start(300)
    tick.timeout.connect(lambda: None)

    return app.exec()
