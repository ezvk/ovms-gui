# Revue d'ovms-gui, partie 2 : interface (commit 8d99c5c)

`backend.py`, `config.py`, `fake_ovms.py` et `install.sh` ne sont pas joints. Ce qui dépend de leur contenu est signalé « à vérifier ». Rien n'a été exécuté : chaque point indique comment le vérifier sur utu.

---

## 0. Les constats les plus importants

1. **On ne peut pas « mettre à jour le moteur depuis les nightlies ».**
   - OVMS n'a pas de nightly, seulement des weekly et des releases GitHub.
   - La nightly OpenVINO est le runtime seul. On ne peut pas la glisser sous une archive OVMS, qui embarque son propre `libopenvino`, GenAI et ses greffons GPU/NPU compilés pour sa version.
   - La page Moteur doit donc proposer **releases et weekly d'OVMS**, et le dire en clair. C'est à confirmer explicitement avec ezvk.
   - Les pilotes GPU et NPU (`/run/opengl-driver/lib`) sont déjà les plus récents publiés. Ils dépendent du noyau et du firmware, et **l'interface n'y touche jamais**.
   - Seul le **chargeur** Level Zero (1.34.0 aujourd'hui, 1.37.0 en amont) peut légitimement varier par moteur, car il est propre à chaque processus.

2. **Une archive Ubuntu téléchargée et extraite ne fonctionnera pas correctement sur utu.**
   - nix-ld est actif mais sa liste de bibliothèques est vide.
   - Il n'y a ni `wrapProgram`, ni `LD_LIBRARY_PATH` vers le chargeur, ni `PYTHONPATH` pour jinja2.
   - Dans le meilleur cas, OVMS démarre et retire **en silence** le GPU et le NPU. C'est précisément la panne documentée.
   - La solution amont est Nix lui-même : construire l'archive choisie avec **la recette de horde** (`hosts/utu/ovms.nix`), rendue paramétrable (`src`, et en option la version de level-zero), par `nix build --out-link` en espace utilisateur.
   - Cela ne demande ni sudo ni changement du système. Les services d'utu restent sur l'OVMS système.
   - Tant que horde n'expose pas cette fonction, l'installation doit rester **désactivée, avec l'explication affichée**. Je ne sais pas si l'archive brute démarre même sous nix-ld vide. Test : `~/.local/share/ovms-gui/ovms/bin/ovms --version`.

3. **Le bouton « Installer OVMS… » actuel est inopérant sur utu** (`pages.py`, `SettingsPage.on_installed`).
   - Il remet `ovms_bin` à `""`. La détection automatique, qui commence par le `PATH`, reprend alors `/run/current-system/sw/bin/ovms`.
   - L'interface affiche pourtant « OVMS installé. ».
   - En cas d'échec, elle remplace le vrai motif par « curl et tar sont requis ».

4. **Rien ne détecte la perte silencieuse du GPU ou du NPU.** C'est la panne la plus coûteuse du contexte. La parade est courte et presque sans risque : lire la ligne « Available devices » du journal OVMS et la comparer à `/dev/dri/renderD*` et `/dev/accel/accel*` (code au §1, B7).

5. **Le chat corrompt son historique et se bloque dans plusieurs cas courants** (`chat.py`) :
   - une annulation avant le premier jeton laisse deux tours `user` consécutifs, que les gabarits stricts comme Gemma refusent ;
   - il reste bloqué si le serveur passe à STOPPED pendant l'attente ;
   - le modèle est lu au moment de l'envoi HTTP au lieu du clic ;
   - le débit inclut la compilation GPU/NPU ;
   - une erreur JSON s'affiche comme un `dict` Python.

6. **Toolkit : garder Qt 6 / PySide6.**
   - GTK 4 n'a plus d'icône de zone de notification, et libayatana-appindicator est en GTK 3, incompatible dans le même processus.
   - Passer à GTK 4 signifie réécrire SNI et dbusmenu à la main, le Markdown, le réseau asynchrone et le test de bout en bout.
   - Seule exception : si ezvk renonce à l'icône (serveur sous `systemd --user`, fenêtre à la demande comme geshtu). C'est une décision à prendre explicitement.

---

## 1. Bugs (classés par gain / risque)

### B1. `chat.py`, `ChatPage._finish` : question orpheline et rôles qui n'alternent plus
- **Scénario 1** : envoyer une question, cliquer « Arrêter » avant le premier jeton (typiquement pendant une compilation NPU).
  - `abort()` produit `OperationCanceledError`, que le code traite comme un succès.
  - `_text` est vide : rien n'est ajouté, mais la question reste.
  - Le message suivant envoie deux tours `user` d'affilée.
- **Scénario 2** : une erreur réseau survient après une réponse partielle. La question est gardée, la réponse partielle non. Même effet.

### B2. `chat.py`, `_on_state` : chat bloqué si le serveur passe à STOPPED
- **Scénario** : serveur arrêté, on envoie un message, ce qui lance le démarrage. Puis on clique « Arrêter le serveur » dans la barre système.
- `_on_state` ne traite que RUNNING, EXTERNAL et ERROR. La bulle reste sur « Démarrage du serveur… » et le bouton sur « Arrêter ».

### B3. `chat.py`, `_post` : le modèle est lu trop tard
- **Scénario** : pendant le démarrage, `models_changed` (réglages enregistrés, case cochée dans la barre système) appelle `refresh_models`.
- `_post` part alors avec un autre modèle, ou avec `""`.

### B4. `chat.py` : débit faux et erreur illisible
- `_t0` est pris avant le POST. Le débit inclut donc le démarrage, la compilation GPU/NPU et le préremplissage : on lit « 3 jetons/s » à froid et « 40 » à chaud pour le même modèle.
- Dans `_on_finished`, `json.loads(detail).get("error", detail)` renvoie un `dict` si l'erreur est au format OpenAI, et ce `dict` s'affiche tel quel.

**Correctif commun B1 à B4** (`chat.py`) :
```python
# on_send_clicked, après les vérifications :
        self._model = model
        ...
        else:
            self._waiting_server = True
            self.bubble.set_text("*Démarrage du serveur…*")
            if self.backend.state != STARTING:        # importer STARTING, STOPPED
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
                         else "Le serveur n'a pas pu démarrer (voir le journal).")

# _post : "model": self._model, et self._t_first = 0.0
# _on_data, dans la boucle sur choices :
                if not self._t_first and (delta.get("content") or delta.get("reasoning_content")):
                    self._t_first = time.monotonic()

# _on_finished :
        if reply.error() == QNetworkReply.OperationCanceledError:
            error = "" if self._text else "Annulé."
        elif reply.error() != QNetworkReply.NoError:
            detail = (self._buf + bytes(reply.readAll())).decode("utf-8", "replace").strip()
            try:
                err = json.loads(detail).get("error", detail)
                detail = err.get("message", str(err)) if isinstance(err, dict) else str(err)
            except (ValueError, AttributeError):
                pass
            error = reply.errorString() + (f"\n{detail}" if detail else "")

    def _finish(self, error: str = "") -> None:
        self.flush.stop()
        self.send_btn.setText("Envoyer")
        if self.bubble is None:
            return
        if self._text:                       # garder l'alternance, même partielle
            self.messages.append({"role": "assistant", "content": self._text})
        elif self.messages and self.messages[-1]["role"] == "user":
            self.messages.pop()              # la question peut être renvoyée
        self.bubble.set_text(self._text or ("" if error else "*(réponse vide)*"),
                             self._reasoning, final=True)
        if error:
            self.bubble.set_meta("Erreur : " + error)
        else:
            tokens = (self._usage or {}).get("completion_tokens")
            now = time.monotonic()
            if tokens and self._t_first and now > self._t_first:
                self.bubble.set_meta(f"{tokens} jetons · {tokens / (now - self._t_first):.1f} jetons/s"
                                     f" · 1er jeton {self._t_first - self._t0:.1f} s")
        self.bubble = None
```

**Vérification sur utu :**
- Prendre un modèle Gemma, cliquer « Arrêter » tout de suite, poser une deuxième question : pas d'erreur de gabarit.
- Serveur arrêté : envoyer un message, puis arrêter le serveur depuis la barre système. Le bouton doit revenir à « Envoyer ».
- Une question à froid puis une à chaud : le débit doit rester stable, seul « 1er jeton » change.

Le test existant de l'erreur HTTP (`len(messages) == 2`) reste vrai, à relancer.

### B5. `app.py`, `main` : `--hidden` ignoré si ovms est introuvable
- `window.show_tab(settings_page)` appelle `bring_up()`, donc `show()`.
- **Scénario** : autostart `ovms-gui --hidden` alors que `ovms_bin` est périmé. La fenêtre s'ouvre à la connexion.
```python
    if not args.hidden:
        window.show()
    if not backend.ovms:
        window.tabs.setCurrentWidget(window.settings_page)   # sans bring_up
    elif settings["start_server_on_launch"]:
        ...
```
**Vérification** : mettre un `ovms_bin` invalide dans `settings.json`, lancer `ovms-gui --hidden` : aucune fenêtre ne doit apparaître.

### B6. `app.py`, `MainWindow.closeEvent` : quitter ou cacher dépend d'un état implicite
- La décision repose sur `isSystemTrayAvailable()`, réévalué au moment de la fermeture, et non sur « l'icône existe-t-elle ».
- Sans hôte SNI, fermer la fenêtre **arrête le serveur sans le dire**.
- Si un hôte apparaît avant le prochain essai du minuteur de 5 s, on quitte aussi alors qu'aucune icône n'est affichée.
- **Correctif** : remplacer par une décision explicite.
```python
    # MainWindow.__init__ : self.tray = None   (main() fait window.tray = tray après tray.show())
    def closeEvent(self, event: QCloseEvent) -> None:
        if self.really_quit:
            event.accept()
            return
        if self.tray is not None and self.tray.isVisible():
            event.ignore()
            self.hide()
            return
        answer = QMessageBox.question(
            self, "Fermer OVMS",
            "Aucune zone de notification disponible.\n"
            "Arrêter le serveur et quitter ? (« Non » : le serveur continue ; "
            "relancez ovms-gui pour rouvrir la fenêtre.)")
        if answer == QMessageBox.Yes:
            event.accept()
            self.really_quit = True
            QApplication.instance().quit()
        else:
            event.ignore()
            self.hide()
```
**Vérification** : waybar sans module `tray`, fermer la fenêtre. La question doit s'afficher, puis contrôler avec `ss -ltnp | grep 8000`.

### B7. Perte silencieuse du GPU ou du NPU : aucun contrôle (nouveau, `backend.py` ou `pages.py`)
```python
import re
from pathlib import Path

DEVICES_RE = re.compile(r"Available devices:\s*(.*)")

def expected_devices() -> set[str]:
    exp = {"CPU"}
    if any(Path("/dev/dri").glob("renderD*")):
        exp.add("GPU")
    if any(Path("/dev/accel").glob("accel*")):
        exp.add("NPU")
    return exp

def missing_devices(line: str) -> set[str] | None:
    m = DEVICES_RE.search(line)
    if not m:
        return None
    seen = {d.split(".")[0] for d in re.findall(r"\b[A-Z]{3}(?:\.\d+)?\b", m.group(1))}
    return expected_devices() - seen
```
- Le résultat est branché sur `log_line`. Un ensemble non vide déclenche un bandeau rouge « NPU absent : chargeur level-zero introuvable ? » et une notification.
- Le format exact de la ligne est à confirmer dans le journal d'utu.

**Vérification** : lancer un ovms sans `LD_LIBRARY_PATH` (le binaire de `.ovms-wrapped`, par exemple). Le bandeau doit annoncer GPU et NPU absents.

### B8. `pages.py`, `SettingsPage.on_installed` : l'OVMS installé est ignoré (constat 3)
Correctif provisoire, en attendant que la page Moteur le remplace :
```python
    def on_installed(self, ok: bool) -> None:
        self.install_btn.setEnabled(True)
        if ok:
            installed = str(config.DATA_DIR / "ovms" / "bin" / "ovms")
            self.ovms_bin.setText(installed)
            self.backend.settings["ovms_bin"] = installed
            self.backend.settings.save()
            self.backend.reset_probe()
            self.note.setText("OVMS installé et sélectionné -- vérifiez les périphériques au démarrage.")
        elif not self.note.text().strip():
            self.note.setText("Échec de l'installation d'OVMS (voir le journal).")
        self.refresh_detected()
```
**Vérification** : la ligne « Utilisé : » doit afficher le chemin `~/.local/share/ovms-gui/…`. Avec B7, on saura immédiatement si ce binaire voit le GPU et le NPU (ce sera probablement non).

### B9. `app.py`, `main` : l'instance unique peut se dédoubler
- Si la première instance bloque son fil d'interface plus de 300 ms (appels `ovms` synchrones, voir O1), un second lancement exécute `removeServer`.
- On obtient deux interfaces, puis deux serveurs sur le même port.
- Par ailleurs, `nextPendingConnection()` peut renvoyer `None`, et `.deleteLater()` lève alors une exception.
```python
    probe.connectToServer(socket_name)
    if probe.waitForConnected(1500):
        probe.write(b"show"); probe.waitForBytesWritten(500)
        return 0
    if probe.error() == QLocalSocket.LocalSocketError.SocketTimeoutError:
        print("ovms-gui : une instance existe mais ne répond pas.", file=sys.stderr)
        return 1
    QLocalServer.removeServer(socket_name)
    ...
    def on_ipc() -> None:
        while (conn := ipc.nextPendingConnection()) is not None:
            conn.close(); conn.deleteLater()
        window.bring_up()
    ipc.newConnection.connect(on_ipc)
```

### B10. `app.py`, `main` : démarrage automatique sur un délai magique de 600 ms
- `QTimer.singleShot(600, …)` parie que la détection d'un serveur externe a fini en 600 ms. Sinon, un second OVMS est lancé sur un port occupé et finit en ERREUR.
- **Correctif** : le backend émet un signal `probe_done` explicite, qui déclenche le démarrage. À coordonner avec la partie 1, je n'ai pas vu `backend.py`.
- **À vérifier sur utu** : `ss -ltnp` pour savoir si un service système écoute déjà sur 8000.

### B11. `models_page.py` : réponses Hugging Face périmées
- **Scénario** : un téléchargement A, une annulation, puis un téléchargement B. `_size_reply` de A n'est jamais annulé. Sa réponse arrive après et fixe `_pull_total` à la taille de A : le pourcentage de B est faux.
- **Correctif** dans `_on_size` (même garde, par prudence, dans `_on_files`) :
```python
        current = reply is self._size_reply
        if current:
            self._size_reply = None
        reply.deleteLater()
        if not current or reply.error() != QNetworkReply.NoError:
            return
```
- Ajouter aussi `if self._size_reply is not None: self._size_reply.abort()` au début de `on_pull_clicked`.

### B12. `models_page.py`, `on_pull_clicked` : un nom `.gguf` résiduel peut partir avec un modèle OpenVINO
- La sélection d'un résultat vide bien la liste.
- En revanche, si on décoche « GGUF » puis qu'on **tape** la source à la main, l'ancien nom de fichier part avec la requête.
- **Correctif** :
```python
        gguf = self.gguf_file.currentText().strip() if self.gguf.isChecked() else ""
```

### B13. `models_page.py` : périphériques
- **Pas d'« Auto » dans `device_box`.** Le constructeur parcourt `DEVICES[1:]`. Pour un modèle en Auto, `findData("")` vaut -1, la liste garde le choix du modèle précédent, et « Changer » applique ce périphérique erroné.
  - Correctif : parcourir `DEVICES` en entier, si `backend.set_device(name, "")` est accepté (à vérifier). Sinon, désactiver le bouton quand l'index vaut -1.
- **Périphérique par défaut figé.** `pull_device` n'est initialisé qu'à la construction : changer « Périphérique par défaut » dans Réglages n'a pas d'effet avant le relancement.
  - Correctif : relire le réglage sur un signal `settings_changed`.

### B14. Petits bugs
- **Barre système, `Tray.set_enabled` en échec** : la case reste cochée à tort. Appeler `self.fill_models()` dans la branche d'échec.
- **`pages.py`, `launch_command`** : sous `nix-shell`, il écrit dans l'autostart un Python du magasin Nix, que le ramasse-miettes peut effacer.
  ```python
  def launch_command() -> str:
      stable = Path.home() / ".local/bin/ovms-gui"          # créé par install.sh
      if stable.is_file():
          return str(stable)
      script = Path(sys.executable).parent / "ovms-gui"
      return str(script) if script.is_file() else f"{sys.executable} -m ovms_gui"
  ```
- **Dialogues standard en anglais** (« Yes / No », « Cancel », menus contextuels). Aucun traducteur n'est chargé. `QTranslator` vient de **QtCore** :
  ```python
  from PySide6.QtCore import QLibraryInfo, QLocale, QTranslator
  tr = QTranslator(app)
  if tr.load(QLocale(QLocale.French), "qtbase", "_",
             QLibraryInfo.path(QLibraryInfo.TranslationsPath)):
      app.installTranslator(tr)
  ```
  Je ne sais pas si le PySide6 de nixpkgs fournit `qtbase_fr.qm`. Vérification :
  `ls "$(python -c 'from PySide6.QtCore import QLibraryInfo as L; print(L.path(L.TranslationsPath))')" | grep qtbase_fr`
- **pyflakes** : supprimer `STOPPED` à `pages.py:15` et `os` à `tests/fake_ovms.py:3`. Ajouter un appel `pyflakes` à la fin du test pour que cela ne revienne pas.
- **`QLabel#meta { font-size: 11px }`** : cette taille absolue ignore la mise à l'échelle. La retirer.

---

## 2. Optimisations

### O1. Appels bloquants sur le fil de l'interface
C'est le point le plus important, à confirmer dans `backend.py`.
- `enable`, `disable`, `set_device`, `delete` et `import_local` renvoient `(ok, out)` de façon synchrone. Ce sont très probablement des `ovms --add_to_config` ou `--configure`.
- `import_from` les enchaîne en boucle. Importer `/var/lib/ovmodels` fige la fenêtre pendant N lancements d'ovms, et le menu de la barre système se fige aussi.
- `version()` et `supports()` sont sans doute mémoïsés (`reset_probe` existe), mais le premier appel tombe dans `SettingsPage.__init__`, avant le premier affichage.
- **Changement** : un exécuteur unique, `QProcess` asynchrone ou `QThreadPool` qui émet `done(ok, out)`. Les boutons concernés se désactivent pendant l'exécution, une progression « Import 2/5 : … » s'affiche, l'import est annulable. La sonde de version passe en arrière-plan (« vérification… »).
- **Mesure sur utu** : `time ovms --version`, puis importer `/var/lib/ovmodels` en déplaçant la fenêtre.

### O2. Un événement, trois parcours du disque
- Chaque `models_changed` lance `ModelsPage.refresh` (avec les tailles, donc un parcours de tous les fichiers, y compris ceux liés de plusieurs Go), `ChatPage.refresh_models` et `Tray.fill_models`.
- `SettingsPage.save` l'émet même quand aucun modèle n'a changé.
- **Changement** : le backend tient un instantané unique. Les tailles sont calculées à part, en arrière-plan, et mises en cache par chemin et date de modification. Le signal transporte l'instantané. `save` n'émet que si `model_repo` ou `ovms_bin` change.

### O3. Markdown re-rendu à 16 Hz pendant le flux
- `Bubble.set_text` re-parse tout le texte toutes les 60 ms : le coût est quadratique sur une longue réflexion, et la sélection est réinitialisée à chaque fois.
- **Correctif** : texte brut pendant le flux, Markdown à la fin.
```python
    def set_text(self, text: str, reasoning: str = "", final: bool = True) -> None:
        if self.role != "user":
            self.body.setTextFormat(Qt.MarkdownText if final else Qt.PlainText)
        self.body.setText(text)
        ...
# _render : self.bubble.set_text(self._text or "…", self._reasoning, final=False)
```

### O4. Journal ligne par ligne
En niveau DEBUG, OVMS produit des milliers de lignes au démarrage. On les regroupe :
```python
        self._pending: list[str] = []
        backend.log_line.connect(self._pending.append)
        self._log_timer = QTimer(self, interval=100)
        self._log_timer.timeout.connect(self._flush_log)
        self._log_timer.start()
    def _flush_log(self) -> None:
        if self._pending:
            self.log.appendPlainText("\n".join(self._pending))
            self._pending.clear()
```

### O5. Minuteur `tick` de 300 ms
Ce n'est **pas** du code mort : il rend la main à Python pour traiter SIGINT et SIGTERM. Le supprimer casserait Ctrl+C. En revanche, il réveille le processus 3 fois par seconde au repos, sur un portable. On peut le remplacer sans perte :
```python
import socket
from PySide6.QtCore import QSocketNotifier
    rsock, wsock = socket.socketpair()
    rsock.setblocking(False); wsock.setblocking(False)
    signal.set_wakeup_fd(wsock.fileno(), warn_on_full_buffer=False)
    notifier = QSocketNotifier(rsock.fileno(), QSocketNotifier.Read, app)
    notifier.activated.connect(lambda: rsock.recv(64))   # rend la main à Python
    for sig in (signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, lambda *_: app.quit())
```
**Vérification** : `kill -TERM <pid>` et Ctrl+C doivent arrêter proprement OVMS. `strace -c -p <pid>` pendant 10 s au repos ne doit plus montrer de réveil périodique.

### O6. Divers
- Mettre `app_icon` en cache avec `functools.lru_cache`.
- Lisser le débit de téléchargement par moyenne mobile (`v = 0.8*v + 0.2*inst`, sur des pas d'au moins 0,5 s) et afficher le temps restant.
- Ne plus lancer de recherche Hugging Face simplement en ouvrant Modèles (voir la sous-vue Catalogue au §4).

---

## 3. Décomplexification

- **Doublons et couplages :**
  - `Tray.toggle_server` et `ServerPage.toggle` sont identiques : déplacer en `Backend.toggle()`.
  - La barre système appelle `window.server.copy_url` : remplacer par `settings.api_url`.
  - `DEVICES` doit être une seule constante.
  - `launch_command` va dans `config.py`, à côté de `set_autostart`.
- **États implicites à rendre explicites :**

| Aujourd'hui | Devient |
|---|---|
| `ovms_bin == ""` confond « système », « installé » et « introuvable » | `engine` = `system` \| `managed:<id>` \| `custom:<chemin>` |
| `pull_finished(bool)` confond annulation et échec (« Échec » s'affiche après « Annuler ») | statut `ok` / `annulé` / `erreur` |
| Délai de 600 ms | signal `probe_done` |
| `isSystemTrayAvailable()` à la fermeture | `window.tray` (B6) |
| `_waiting_server` dans le chat | machine d'états : `INACTIF`, `ATTENTE_SERVEUR`, `ATTENTE_MODÈLE`, `FLUX` |
| RUNNING et EXTERNAL ont la même pastille verte | pastille distincte pour « externe » |

- **Mécanismes existants à utiliser :**
  - OVMS lui-même pour l'inventaire des périphériques (la ligne « Available devices »).
  - Nix pour construire les moteurs, au lieu de `curl` et `tar`.
  - `QTranslator` pour le français.
  - `GET /v2/models/<nom>/ready` pour savoir si un modèle est chargé. Je ne sais pas si cela couvre les graphes MediaPipe en 2026.5. À tester par `curl` pendant un chargement GPU.
- **systemd --user** : ce n'est pas nécessaire pour le serveur tant qu'on garde le modèle Ollama. C'est en revanche une option plus fiable que l'autostart XDG si la session mango active `graphical-session.target` (je ne sais pas si c'est le cas).
- **Test** :
  - le passer sous `tempfile.TemporaryDirectory()` ;
  - mettre le bit exécutable dans git plutôt qu'un `chmod` à l'exécution ;
  - ajouter les cas B1 à B13.
  - La barre système n'est **jamais exercée**, car offscreen n'a pas de zone de notification. Il faut construire `Tray` directement dans le test.

---

## 4. Refonte de l'interface

### 4.1 Toolkit

| | Qt 6 (garder) | GTK 4 + libadwaita |
|---|---|---|
| Icône de zone de notification sous Wayland | `QSystemTrayIcon` (SNI + menu D-Bus) | Rien. SNI et dbusmenu à écrire à la main (plusieurs centaines de lignes) |
| Markdown du chat | Intégré | À faire (Pango maison ou WebKit) |
| Réseau, processus, instance unique | Déjà en place | Tout réécrire (Gio, libsoup), y compris `backend.py` |
| Test sans affichage | `offscreen` | Compositeur sans tête nécessaire |
| Cohérence avec geshtu, thème sombre | À régler (Fusion + palette) | Natif |
| Dépendances | PySide6 | PyGObject, gtk4, libadwaita |

**Verdict** : garder Qt et refaire la structure et le thème. Pour le thème :
- forcer `app.setStyle("Fusion")` ;
- si `app.styleHints().colorScheme()` ne suit pas le portail sous mango, ajouter un réglage explicite Thème (auto / clair / sombre) avec une palette sombre neutre.

Vérification sous la vraie session :
`python -c "from PySide6.QtWidgets import QApplication as A; a=A([]); print(a.styleHints().colorScheme())"`

Je ne sais pas quel hôte SNI tourne sur utu, ni s'il relaie `showMessage`. À vérifier avant de compter sur les notifications.

### 4.2 Structure
- **Navigation** : barre latérale (`QListWidget` et `QStackedWidget`) à la place des onglets. Cinq pages : **Discussion, Modèles, Moteur, Journal, Réglages**, avec les raccourcis Ctrl+1 à Ctrl+5.
- **Pied de la barre latérale** : état du serveur (forme + texte), URL avec bouton de copie, périphériques vus, bouton Démarrer / Arrêter.
- **Bandeau de tâches** commun à toutes les pages : téléchargement, import, installation de moteur, premier chargement. Changer de page n'interrompt jamais une tâche.
- **Notifications brèves** (« URL copiée ») : un bandeau transitoire dans la fenêtre.

### 4.3 Maquettes

**Cadre et Discussion**
```
┌─────────────────────┬───────────────────────────────────────────────────────────┐
│ OVMS                │ Modèle : [Qwen3-8B-int4-ov · GPU · prêt ▾]  [Nouvelle ⌃N] │
│ 2026.5.0 · système  ├───────────────────────────────────────────────────────────┤
│                     │                              ┌──────────────────────────┐ │
│ ▸ Discussion   ⌃1   │                              │ Explique-moi…            │ │
│   Modèles      ⌃2   │                              └──────────────────────────┘ │
│   Moteur       ⌃3   │ ┌───────────────────────────────────────────────────────┐ │
│   Journal      ⌃4   │ │ ▸ Réflexion (3,2 s) — repliable                       │ │
│   Réglages     ⌃5   │ │ Réponse en Markdown…                        [Copier]  │ │
│                     │ │ 412 jetons · 23,4 jetons/s · 1er jeton 0,8 s          │ │
│                     │ └───────────────────────────────────────────────────────┘ │
│ ● En marche  :8000  │ ◐ Compilation du modèle sur NPU (première fois)… 00:41    │
│ CPU · GPU · NPU     ├───────────────────────────────────────────────────────────┤
│ [Arrêter] [⧉ URL]   │ [Écrire un message…                         ] [Envoyer ⏎] │
│                     │  Entrée : envoyer · Maj+Entrée : ligne · Échap : arrêter  │
└─────────────────────┴───────────────────────────────────────────────────────────┘
```
Les étapes s'affichent avec un chronomètre, jamais de « … » nu : « Démarrage du serveur… 3 s », puis « Chargement / compilation sur NPU… 41 s », puis le flux. Les mêmes étapes réapparaissent après le déchargement à 300 s.

**Modèles, sous-vue Installés** (par défaut, aucune requête réseau)
```
 [ Installés (3) ] [ Catalogue Hugging Face ]                         [Importer…]
 ↓ OpenVINO/Qwen3-14B-int4-ov ▓▓▓▓▓▓▓░░░ 64 % · 5,1/8,0 Go · 42 Mo/s · 1 min 10  [Annuler]
 ┌────────────────────────────┬────────┬─────────┬────────────┬───────────────────────┐
 │ Modèle                     │ Type   │ Périph. │ Taille     │ État                  │
 │ OpenVINO/Qwen3-8B-int4-ov  │ Texte  │ GPU     │ 4,9 Go     │ ● Prêt                │
 │ whisper-large-v3           │ Parole │ NPU     │ 1,6 Go lié │ ◐ Chargement          │
 │ TranslateGemma             │ Texte  │ GPU     │ 2,1 Go lié │ ✖ Model references…   │
 └────────────────────────────┴────────┴─────────┴────────────┴───────────────────────┘
 Sélection : [☑ Activé]  Périphérique [Automatique|CPU|GPU|NPU] [Appliquer]  [Retirer]
```
La colonne État affiche l'erreur de chargement réelle de chaque modèle, tirée du journal.

**Modèles, sous-vue Catalogue**
```
 [Rechercher sur Hugging Face…                ]   (•) OpenVINO  ( ) GGUF
 ┌──────────────────────────────────────────────────────────────────────┐
 │ OpenVINO/Qwen3-8B-int4-ov     Texte · 142 300 téléchargements · Installé │
 │ OpenVINO/Phi-4-mini-int4-ov   Texte ·  89 120 téléchargements        │
 └──────────────────────────────────────────────────────────────────────┘
 Source [OpenVINO/Phi-4-mini-int4-ov]  sur [Automatique ▾]  [Télécharger]
 (en GGUF seulement : Fichier [phi-4.Q4_K_M.gguf ▾])
 ▸ Journal du téléchargement
```

**Moteur** (nouvelle page)
```
 ┌ En service ─────────────────────────────────────────────────────────────┐
 │ OVMS 2026.5.0.c60cac3f5 · OpenVINO 2026.5.0 · GenAI 2026.5.0  — système │
 │ /run/current-system/sw/bin/ovms                                         │
 │ Périphériques : [✓ CPU] [✓ GPU] [✓ NPU]   attendus : /dev/dri, /dev/accel│
 │ [Vérifier maintenant]   Cache de compilation : 1,2 Go [Vider]           │
 │ Pilotes (système, lecture seule) : level-zero 1.34.0 · GPU 26.44 · NPU 1.39.1│
 │ → mise à jour des pilotes : horde + nixos-rebuild switch                │
 └─────────────────────────────────────────────────────────────────────────┘
 ┌ Moteurs ────────────────────────────────────────────────────────────────┐
 │ ● Système (horde)      2026.5.0     CPU/GPU/NPU          (non supprimable)│
 │ ○ Release 2026.5.1     installé     CPU/GPU/NPU ✓  [Utiliser] [Retirer] │
 │ [Revenir à l'OVMS système]   (toujours actif)                           │
 └─────────────────────────────────────────────────────────────────────────┘
 ┌ Disponibles ─────────────────────────── [Actualiser]  [Coller une URL…] ┐
 │ Release  v2026.5.1            2026-12-09  [Notes]  [Installer]          │
 │ Weekly   2026.5.0.eec7daac4               [Notes]  [Installer]          │
 │ Weekly   2027.0.0.497e7953c  ⚠ nouvelle version majeure [Notes] [Installer]│
 │ ☐ Chargeur level-zero 1.37.0 (au lieu de 1.34.0)                        │
 │ ℹ OVMS publie des releases et des weekly. Les nightlies OpenVINO seules │
 │   ne peuvent pas servir de moteur OVMS.                                 │
 │ ⚠ Un autre moteur peut refuser des modèles déjà convertis (TranslateGemma)│
 │   ou être plus lent (Whisper NPU 5× en 2026.5.0). Les services d'utu    │
 │   ne changent jamais de moteur.                                         │
 └─────────────────────────────────────────────────────────────────────────┘
 Installation 2026.5.1 : ① téléchargement ② sha256 ③ construction Nix
                         ④ contrôle des périphériques ⑤ test des modèles
 ▓▓▓▓▓▓▓▓░░░░ 58 % · 312/540 Mo · 00:19                          [Annuler]
 ▾ Journal : nix build … / Available devices: CPU GPU NPU ✓
            Qwen3-8B GPU 38 s ✓ · whisper NPU ✓ (1,0× l'ancien)
```

**Déroulé d'une installation :**
1. **Liste des versions.**
   - Weekly : dossier `weekly/latest`, plus l'index HTML du dossier `weekly/` s'il existe (je ne sais pas s'il y a un index lisible).
   - Releases : API GitHub `releases`.
   - Dans les deux cas, récupérer `.sha256` et `changelog.txt`.
2. **Construction.** `nix build --impure --expr '<appel de la fonction horde avec fetchurl{url;sha256}>' --out-link ~/.local/share/ovms-gui/engines/<version>`, avec la progression lue par `--log-format internal-json`. Il faut qu'ezvk expose `ovms.nix` comme fonction : ne pas recopier la recette dans ovms-gui. Je ne sais pas si horde est un flake, ni si l'utilisateur peut construire sans être `trusted-user` (normalement oui pour un `fetchurl` à empreinte fixe).
3. **Contrôle.** Lancer une instance temporaire sur un port libre avec une configuration vide, et lire « Available devices ».
   - Je ne sais pas si deux processus peuvent ouvrir le NPU en même temps. Sinon, ce contrôle demande d'arrêter d'abord le serveur.
4. **Test des modèles (option).** Pour chaque modèle activé, charger puis demander 4 jetons, avec la durée comparée au moteur précédent.
5. **Bascule.** Uniquement sur clic, `engine = managed:<version>`. Le cache de compilation est **séparé par moteur** (`cache/<version>`). « Revenir » réécrit simplement le réglage. Les liens `--out-link` sont les racines du ramasse-miettes Nix, et « Retirer » les supprime.

Tant que l'étape 2 n'existe pas dans horde, « Installer » reste grisé avec cette explication. Le reste de la page (état, contrôle des périphériques, retour au système) est livrable tout de suite.

**Journal**
```
 ● En marche  http://127.0.0.1:8000/v3 [Copier]  [Arrêter] [Redémarrer]
 Filtre [Tous ▾] [Rechercher…]   ☑ Suivre la fin
 2026-12-12 01:10:02 [INFO] Available devices: CPU GPU NPU
 …
 [Ouvrir le fichier] [Copier] [Effacer]
```
Si l'état est EXTERNAL, un bandeau s'affiche : « Un autre serveur répond sur le port 8000 (non géré ici). [Changer de port] ».

**Réglages**, par groupes :
- **Réseau et API** : port, accès réseau, avec un avertissement si l'accès réseau est ouvert sans `--api_key_file`.
- **Modèles et performances** : dossier, périphérique par défaut, déchargement, cache.
- **Hugging Face** : jeton (avec bouton afficher / masquer), miroir.
- **Discussion** : consigne système.
- **Session** : démarrer le serveur au lancement, autostart, thème.
- **Avancé** : niveau de journal, options ovms en plus.

Les choix d'exécutable passent dans Moteur. On garde « Enregistrer », actif seulement en cas de modification. Les réglages qui touchent au serveur affichent « Redémarrage nécessaire [Redémarrer] » au lieu de redémarrer d'office, ce qui couperait une discussion en cours.

**Menu de la barre système**
```
 ● OVMS 2026.5.0 (système) — En marche     (inactif)
 ⚠ NPU absent                                (seulement si B7 le détecte)
 ↓ Qwen3-14B 64 %                            (seulement pendant une tâche)
 ─────────
 Ouvrir la discussion
 Arrêter le serveur
 Modèles ▸   (cases à cocher)
 Gérer les modèles…
 Moteur…
 ─────────
 Copier l'URL de l'API
 Journal · Réglages
 ─────────
 Quitter (arrête le serveur)
```
Clic gauche : sous Wayland, `isActiveWindow()` est souvent faux après un clic dans la barre, donc le basculement « cacher » ne se déclenche presque jamais. Un seul comportement, « afficher », est plus honnête. À tester sur mango.

### 4.4 Longues tâches : règles
1. Rien de plus long que 100 ms sur le fil de l'interface (O1).
2. Toute tâche a une progression, une annulation et un journal dépliable, et elle reste visible depuis toutes les pages.
3. Les téléchargements de modèles passent par `ovms --pull`, qui gère la reprise. Les moteurs passent par Nix.
4. Le premier chargement GPU/NPU affiche un chronomètre et une explication. Un bouton « Précharger » par modèle est possible (requête d'un jeton), mais jamais automatique.

### 4.5 Accessibilité et français
- **L'état ne passe jamais par la couleur seule** : ● en marche, ◐ démarrage, ○ arrêté, ✖ erreur, ◈ externe. Ajouter une croix à l'icône d'erreur dans `icons._pixmap`.
- `setAccessibleName` sur la pastille, les boutons à icône, la barre de progression et le journal.
- Raccourcis Échap, Ctrl+N et Ctrl+1 à 5. La réflexion se replie au clavier.
- Retirer les tailles en pixels. Vérifier le contraste de `placeholder-text` en sombre.
- Vocabulaire :
  - « Chat » devient « Discussion » ;
  - « tokens » devient « jetons » ;
  - « Prompt système » devient « Consigne système » ;
  - « téléch. » devient « téléchargements » ;
  - « Options --configure » devient « Options supplémentaires » ;
  - « Auto » devient « Automatique » ;
  - « -- » devient « — » ;
  - la colonne vide de `ImportDialog` devient « Importer ».
- Charger `qtbase_fr` (B14).

---

## 5. Classement gain / risque

| Rang | Point | Fichier, fonction | Risque |
|---|---|---|---|
| 1 | B1 à B4 (chat) | `chat.py` | nul |
| 2 | B7 contrôle des périphériques | `backend.py` ou `pages.py`, nouveau | nul |
| 3 | B5, B6, B12, B13, B14, pyflakes | `app.py`, `models_page.py`, `pages.py` | nul |
| 4 | B8 (correctif provisoire), B9, B11 | `pages.py`, `app.py`, `models_page.py` | faible |
| 5 | O3, O4, O5 | `chat.py`, `pages.py`, `app.py` | faible |
| 6 | O1, O2, B10 (asynchrone, instantané, `probe_done`) | avec la partie 1 | moyen |
| 7 | Barre latérale, bandeau de tâches, thème, français | `app.py`, pages | moyen |
| 8 | Page Moteur : état, périphériques, retour au système | nouveau `engine_page.py` | faible |
| 9 | Page Moteur : installation par Nix | horde + `engine_page.py` | élevé, dépend d'ezvk |
| 10 | Portage GTK 4 | tout | élevé, déconseillé |

---

## 6. Ce qu'il ne faut pas changer
- Qt 6 / PySide6 comme seule dépendance, et `QSystemTrayIcon`.
- `QNetworkAccessManager` asynchrone et l'anti-rebond de la recherche.
- L'instance unique par `QLocalServer` (seulement durcie, B9).
- `ovms --pull` et `--configure` comme seuls outils d'écriture dans le dépôt de modèles.
- L'import par liens avec copie de `graph.pbtxt`, qui ne modifie jamais la source.
- `settings.json` en 0600.
- Les icônes dessinées à la volée.
- `QPlainTextEdit` borné pour les journaux.
- Le test de bout en bout avec le faux ovms : l'étendre, ne pas le convertir en mocks.
- Le minuteur `tick` : le **remplacer** (O5), pas le supprimer.
- L'OVMS système, `/run/opengl-driver/lib`, les pilotes et les services d'utu.
- **Aucune mise à jour automatique du moteur** : toujours un choix explicite, testé et réversible.

## 7. Je ne sais pas : à vérifier sur utu avant d'écrire
1. Si `enable`, `disable`, `set_device` et `import_local` lancent ovms de façon synchrone (`backend.py`).
2. Comment `--model_cache_dir` est construit (un seul dossier pour tous les moteurs ?).
3. Le format exact de la ligne « Available devices » en 2026.5.
4. Si l'archive brute démarre sous nix-ld vide.
5. Si deux processus peuvent ouvrir le NPU en même temps.
6. Si le dossier `weekly/` a un index lisible.
7. Si `/v2/models/<nom>/ready` couvre les graphes LLM.
8. L'hôte SNI de mango et le relais des notifications.
9. Ce que vaut `colorScheme()` sous la vraie session.
10. Si `qtbase_fr.qm` est présent.
11. Si un service système écoute sur 8000.
12. Si mango implémente xdg-activation, condition pour que `bring_up` fonctionne au second lancement.
13. Si horde est un flake, et comment il peut exposer la recette OVMS en fonction.

