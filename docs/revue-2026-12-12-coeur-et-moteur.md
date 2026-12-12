# Revue d'ovms-gui, partie 1 : cœur et moteur (commit 8d99c5c)

## Constats les plus importants

1. **L'actuel « Installer OVMS… » ne peut pas marcher sur utu. Il doit être supprimé, pas réparé.** `Backend.install_ovms` a plusieurs défauts :
   - il fait `rm -rf ovms` avant d'avoir vérifié quoi que ce soit ;
   - il n'y a pas de `.sha256` ;
   - `errorOccurred` n'est pas branché, donc si `curl` manque, l'installation reste « en cours » pour toujours ;
   - il lance un binaire Ubuntu sans loader Level Zero ni `PYTHONPATH` ;
   - même en cas de succès, `find_ovms()` ne le choisirait jamais, car `ovms_bin` pointe vers l'OVMS système, qui est aussi dans le `PATH`.

2. **Le choix du moteur est implicite.** Si le binaire désigné disparaît, `find_ovms()` bascule sans rien dire sur un autre `ovms`. Avec plusieurs moteurs côte à côte, c'est précisément l'état implicite à interdire.

3. **Deux parties de la demande sont de mauvaises idées :**
   - greffer la nightly d'OpenVINO dans un OVMS (ABI) ;
   - télécharger le loader ou les pilotes Level Zero depuis l'interface (ce sont des composants système, et ils sont déjà à jour).

   Ce qui est bon : installer des builds **weekly ou release complètes d'OVMS**, côte à côte, **construites par Nix avec la recette qui marche déjà dans horde**. Le témoin « Available devices » sert de garde-fou, l'activation est un geste explicite et le retour au système se fait en un clic.

4. **`_drain` coupe les lignes et les caractères UTF-8.** Aujourd'hui c'est cosmétique. Mais cela rendrait le témoin « Available devices » non fiable, donc c'est à corriger avant tout le reste.

5. **Le fil de l'interface bloque :**
   - `restart()` fige la fenêtre et le tray jusqu'à 18 s ;
   - chaque `--help`, `--configure` et `--add_to_config` passe par un `subprocess.run` synchrone ;
   - le premier `start()` lance un `ovms --help` bloquant.

6. **L'état affiché ment dans trois cas :**
   - ERROR s'efface tout seul au bout de 2 s ;
   - RUNNING repasse à STARTING dès qu'un modèle lourd retarde `/v3/models` de plus de 1,5 s ;
   - un serveur étranger sur le port 8000 est pris pour le nôtre.

---

## 1. Bugs, classés par gain / risque

### B1. ERROR disparaît au bout de 2 s quand ovms est introuvable
- **Où** : `backend.py`, `start()` et `_on_health()`.
- **Scénario** : `start()` met ERROR sans positionner `_crashed`. Au poll suivant, la condition `not (self._crashed and …)` est vraie et l'état passe à STOPPED. L'icône rouge s'éteint.
- **Correctif** : on supprime `_crashed`. ERROR reste jusqu'au prochain `start()` explicite.

```python
# _on_health, fin
if self.is_managed():
    ...                                   # voir B3
elif ok:
    self._set_state(EXTERNAL)
elif self.state != ERROR:
    self._set_state(STOPPED)
```

- **Vérifier** : régler `ovms_bin` sur un chemin inexistant, puis cliquer Démarrer. L'icône doit rester rouge.

### B2. Repli silencieux sur un autre moteur
- **Où** : `config.py`, `find_ovms()`.
- **Correctif** : un choix explicite ne retombe jamais sur la détection automatique. On supprime aussi les chemins devinés (`~/ovms`, `~/intel/ovms`, `/opt/ovms`).

```python
def find_ovms(self) -> str | None:
    chosen = self.data["ovms_bin"]
    if chosen:                                   # décision explicite : aucun repli
        p = Path(chosen).expanduser()
        return str(p) if p.is_file() and os.access(p, os.X_OK) else None
    return shutil.which("ovms")
```

- **Vérifier** : renommer le binaire choisi. On doit obtenir ERROR avec « introuvable », et jamais un lancement de l'OVMS système.
- En §4, ce code devient `engines.resolve()`.

### B3. RUNNING → STARTING sur un simple timeout de santé
- **Où** : `_on_health()`.
- **Scénario** : un LLM se compile sur le NPU et `/v3/models` dépasse 1 500 ms. L'icône passe à l'orange et `served` est vidé, donc toute l'interface croit que plus rien n'est servi.
- **Correctif** :

```python
if self.is_managed():
    if ok:
        self._misses = 0
        self._set_state(RUNNING)
    elif self.state == RUNNING and (self._misses := self._misses + 1) < 3:
        return                                   # on garde served tel quel
    else:
        self._set_state(STARTING)
```

- **Vérifier** : vider le cache, puis activer un LLM sur le NPU. L'icône ne doit plus clignoter.

### B4. `_drain` coupe les lignes
- **Où** : `_drain`, utilisé par le serveur, le pull et l'install.
- **Correctif** : un tampon par processus, vidé à la fin.

```python
def _attach_lines(self, proc: QProcess, emit) -> None:
    """Sortie de proc → emit, ligne par ligne (\\r = fin de ligne). À brancher AVANT
    les autres slots de finished pour que le reliquat soit émis avant eux."""
    buf = bytearray()
    def read() -> None:
        buf.extend(bytes(proc.readAllStandardOutput()).replace(b"\r", b"\n"))
        *lines, rest = bytes(buf).split(b"\n")
        buf[:] = rest
        for raw in lines:
            if raw.strip():
                emit(raw.decode("utf-8", "replace").rstrip())
    def flush(*_) -> None:
        read()
        if buf.strip():
            emit(bytes(buf).decode("utf-8", "replace").rstrip())
        buf.clear()
    proc.readyReadStandardOutput.connect(read)
    proc.finished.connect(flush)
```

- **Vérifier** : faire écrire au faux ovms `Available dev` puis `ices: CPU, GPU, NPU` en deux `flush`. Une seule ligne entière doit sortir.

### B5. La minuterie de `stop()` tue le serveur suivant
- **Scénario** : Arrêter, Démarrer, puis Arrêter à nouveau en moins de 15 s. La première minuterie fait un `kill()` sur le second processus.
- **Correctif** : un compteur de génération.

```python
# start() et stop() : self._gen += 1 ; gen = self._gen
QTimer.singleShot(15000, lambda: gen == self._gen and self.is_managed() and self.proc.kill())
```

### B6. `restart()` gèle l'interface jusqu'à 18 s
- **Correctif** : on redémarre depuis `_on_server_exit`. `stop(wait=True)` n'est gardé que pour « Quitter ».

```python
def restart(self) -> None:
    if not self.is_managed():
        return self.start()
    self._restart_pending = True
    self.stop()

# fin de _on_server_exit
if self._restart_pending:
    self._restart_pending = False
    QTimer.singleShot(0, self.start)
```

### B7. Serveur étranger sur le port, et reload envoyé à un serveur qu'on ne gère pas
- **Scénario 1** : un autre processus écoute déjà sur 8000. Pendant STARTING, la santé répond et l'état passe à RUNNING, alors que notre processus va mourir avec « arrêt inattendu (code 1) ».
- **Scénario 2** : `set_device()` envoie `POST /v1/config/reload` à un serveur EXTERNAL. La réponse n'est jamais libérée (fuite) et son erreur est ignorée.
- **Correctif** :

```python
def _port_taken(self) -> bool:
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", int(self.settings["rest_port"]))) == 0

# start(), avant de lancer
if self._port_taken():
    self.log_line.emit(f"[ovms-gui] Port {self.settings['rest_port']} déjà occupé "
                       "(autre serveur ?) : changez de port dans Réglages.")
    self._set_state(ERROR)
    return

# set_device : reload seulement si c'est notre serveur
if ok and self.is_managed():
    r = self.nam.post(self.request("/v1/config/reload", 60000), b"")
    r.finished.connect(lambda: (r.error() != QNetworkReply.NoError and self.log_line.emit(
        f"[ovms-gui] Rechargement refusé : {r.errorString()}"), r.deleteLater()))
```

- Je garde la garde `state == EXTERNAL` dans `start()`. Une réponse proposait de la retirer : avec le test de port, ce n'est plus utile, et le message devient explicite.
- **Vérifier sur utu** : `ss -ltnp | grep -E ':8000|ovms'`. Je ne sais pas quels ports utilisent les services système.

### B8. Le cache de `supports()` n'est pas lié au binaire et garde les échecs
- **Scénario 1** : on change de moteur sans passer par `install_ovms`. Les options sont alors testées contre l'aide de l'ancien moteur, ce qui peut faire passer `--idle_unload_timeout_seconds` à un moteur qui ne la connaît pas.
- **Scénario 2** : un `--help` en timeout est mis en cache pour toute la session.

```python
def supports(self, option: str) -> bool:
    exe = self.ovms or ""
    try:
        key = (exe, os.stat(exe).st_mtime) if exe else ("", 0)
    except OSError:
        key = (exe, 0)
    if key not in self._help:
        ok, out = self._run(["--help"], timeout=15)
        if not ok:
            return False                          # jamais d'échec en cache
        self._help[key] = out
    return option in self._help[key]
```

### B9. Guillemets invalides dans « Options ovms en plus »
- **Où** : `server_args()` et `import_local()`.
- **Scénario** : `shlex.split` lève `ValueError` dans un slot. On obtient une trace sur stderr, et l'utilisateur ne voit rien.

```python
try:
    args = self.server_args()
except ValueError as e:
    self.log_line.emit(f"[ovms-gui] Options ovms en plus invalides : {e}")
    self._set_state(ERROR)
    return
```

- Dans `import_local`, on renvoie `(False, str(e))` avant de créer quoi que ce soit.

### B10. Le jeton HF est brièvement lisible par tous
- **Où** : `config.py`, `save()`. Le `chmod` arrive après l'écriture.

```python
fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
with os.fdopen(fd, "w", encoding="utf-8") as f:
    json.dump(self.data, f, indent=2, ensure_ascii=False)
tmp.replace(SETTINGS_FILE)
```

- Dans `load()`, ajouter `if isinstance(stored, dict)`.

### B11. `set_device` sans `--task`
- **Scénario** : on change le périphérique d'un modèle d'embeddings ou de transcription. `--configure` est relancé sans `--task`. Le faux ovms retombe alors sur `HttpLLMCalculator`. **Je ne sais pas** ce que fait le vrai OVMS 2026.5 dans ce cas.
- **Correctif sans risque** : passer la tâche lue dans le graphe actuel (`parse_graph`, §3).
- **Vérifier** : copier un modèle d'embeddings, lancer `ovms --configure --model_path <copie> --target_device GPU`, puis faire un `diff` du `graph.pbtxt`.
- Ce même `diff` dira aussi si les réglages d'un graphe importé tel quel sont perdus. Si c'est le cas, il faudra pour ces graphes remplacer uniquement la valeur `device:`.

### B12. Exceptions non rattrapées, de faible probabilité
- **`dir_size`** : `os.walk(followlinks=True)` boucle sans fin si un modèle importé contient un lien vers un dossier parent. C'est sur le fil de l'interface. Correctif : retenir les `(st_dev, st_ino)` des dossiers déjà visités.
- **`local_models`** : `path.iterdir()` n'est pas protégé (course avec une suppression ou un pull).
- **`enabled_names`** : si `"config": null` dans un `config.json` écrit à la main, on obtient `AttributeError`. Correctif : `(m.get("config") or {})`.
- **`import_local`** :
  - `shutil.copyfile` est hors `try` ;
  - `dest.exists()` ne voit pas un lien cassé, il faut ajouter `or dest.is_symlink()`.

### B13. pyflakes
- Retirer `os` de `tests/fake_ovms.py`.
- `STOPPED` dans `pages.py` relève de l'autre partie.

### Faux bug probable, signalé par un membre du conseil
Une des réponses affirmait qu'`enable` et `disable` n'ont pas d'effet sans redémarrage. Or OVMS surveille `config.json` par défaut (`--file_system_poll_wait_seconds`, 1 s il me semble). **À vérifier avant toute correction** :

```sh
curl -s localhost:8000/v3/models
ovms --add_to_config …        # modèle quelconque
sleep 3
curl -s localhost:8000/v3/models
```

S'il apparaît, rien à faire. Sinon, factoriser un `_reload()` comme en B7. En revanche, **je ne sais pas** si un `graph.pbtxt` modifié seul (cas de `set_device`) est relu sans reload explicite.

---

## 2. Optimisations

| # | Quoi | Où | Verdict |
|---|---|---|---|
| O1 | `subprocess.run` sur le fil de l'interface | `enable`, `disable`, `set_device`, `import_local`, `supports`, `version`, `_on_pull_done` | **Mesurer d'abord** sur utu : `time ovms --help` et `time ovms --add_to_config …`. Au-dessus d'environ 200 ms, passer à un `run_async(args, done)` sur QProcess. Cela change l'API vue par `models_page.py` : **à coordonner avec la partie 2**. Dans tous les cas, la sonde `--help` se fait une fois, en asynchrone, au choix du moteur, pour que `start()` ne bloque plus. |
| O2 | Cadence de `poll()` | `timer` | 1 s en STARTING, 3 s en RUNNING/EXTERNAL, 10 s en STOPPED/ERROR. Un portable fenêtre cachée n'a pas besoin d'un GET toutes les 2 s. Risque nul. |
| O3 | Double `models_changed` | `delete`→`disable`, `_on_pull_done`→`enable` | Paramètre interne `emit=False`, une seule émission en fin d'opération. |
| O4 | `dir_size` chaque seconde pendant un pull | `_pull_timer` | Peu coûteux (peu de fichiers). **Ne pas toucher** sans mesure, à part la protection contre les cycles (B12). |

Le code du `run_async` :

```python
def run_async(self, args: list[str], done, timeout_ms: int = 60000) -> None:
    exe = self.ovms
    if not exe:
        return done(False, "Exécutable ovms introuvable (voir Réglages).")
    p = QProcess(self)
    p.setProcessChannelMode(QProcess.MergedChannels)
    p.setProcessEnvironment(self._env())
    t = QTimer(p); t.setSingleShot(True); t.timeout.connect(p.kill); t.start(timeout_ms)
    sent = []
    def finish(ok, out):
        if not sent:
            sent.append(1); p.deleteLater(); done(ok, out)
    p.finished.connect(lambda c, s: finish(s == QProcess.NormalExit and c == 0,
                                           bytes(p.readAll()).decode("utf-8", "replace").strip()))
    p.errorOccurred.connect(lambda e: e == QProcess.FailedToStart and finish(False, p.errorString()))
    p.start(exe, args)
```

---

## 3. Décomplexification

1. **Supprimer** `install_ovms`, `_on_install_done`, `OVMS_PACKAGES`, `OVMS_PACKAGE_BASE`, `install_log`, `install_finished` et `install_proc`. Ils sont remplacés par `engines.py` (§4). Mettre le README à jour.
2. **Supprimer `_crashed`** (cf. B1). L'état devient `self.state` plus deux drapeaux explicites : `_stopping` et `_restart_pending`. On peut aussi passer à `class State(str, Enum)`, c'est facultatif.
3. **Une seule analyse de graphe.** `parse_graph(text) -> (task, device)` remplace les trois copies de la regex et de la boucle `TASKS` (`graph_device`, `guess_task`, `local_models`).
4. **Remplacer `gpu_diagnostic`.** Il examine OpenCL (`OCL_ICD_VENDORS`), alors que la panne réelle sur utu vient de `libze_loader`. On le remplace par la vérité terrain : la ligne « Available devices » lue dans la sortie d'OVMS et mémorisée dans `self.devices`. Si un périphérique attendu manque, on avertit explicitement : « NPU absent : libze_loader introuvable ? ». Le README doit retirer le conseil `OCL_ICD_VENDORS`.
5. **Nettoyer `_env()`.**
   - L'heuristique `resolve().parent.parent / "lib"` préfixe le `lib` du store au wrapper système. C'est inoffensif mais inutile : avec des moteurs construits par Nix, tous wrappés, elle disparaît.
   - Retirer `PYTHONPATH` et `PYTHONHOME` hérités de l'interface. C'est défensif ; **je ne sais pas** si le wrapper de horde fait `--prefix` (alors c'est utile) ou `--set` (alors c'est sans effet).
6. **Le journal** : `logging.handlers.RotatingFileHandler(path, maxBytes=2_000_000, backupCount=1)` remplace la rotation manuelle, qui n'a lieu qu'au démarrage et laisse donc le fichier grossir pendant une longue session.
7. **La logique pure sans Qt** (`engines.py`, `parse_graph`, `find_model_dirs`, `dir_size`) : on la teste sans offscreen, et elle reste réutilisable si la partie 2 décide un passage à GTK 4.
8. **Pas de systemd --user.** Il casserait « Quitter arrête le serveur » (le modèle Ollama voulu) et compliquerait la bascule de moteur. On garde QProcess.

---

## 4. Mise à jour du moteur : conception

### 4.1 Ce qu'il ne faut pas faire, franchement

- **Greffer la nightly d'OpenVINO dans un OVMS : non.**
  - OVMS, GenAI, openvino_tokenizers et les greffons GPU/NPU sont compilés ensemble contre un commit précis.
  - Dans un OVMS 2026.5, une nightly 2027.0 a des SONAME différents : rien ne se charge.
  - Dans une weekly 2027.0, les SONAME peuvent coïncider, mais l'ABI C++ entre deux instantanés de développement n'est pas garantie. GenAI utilise des interfaces internes. On risque des plantages, ou pire, des résultats faux sans erreur.
  - Recompiler OVMS contre la nightly (bazel, plusieurs heures) est hors de portée d'une interface.
  - **Ici, « nightly » doit vouloir dire « weekly d'OVMS »**, la build la plus fraîche qui reste cohérente. Le canal **release** (v2026.5.1) est plus sûr et devrait être celui par défaut.
- **Mettre à jour les pilotes depuis l'interface : non.** compute-runtime 26.44 et linux-npu-driver 1.39.1 sont déjà les dernières versions. Ils sont couplés au noyau et au firmware, et appartiennent au système.
- **Télécharger le loader Level Zero 1.37 : non.**
  - C'est un aiguilleur compatible en arrière, et 1.34 fonctionne aujourd'hui avec ces pilotes. Aucun gain n'est démontré.
  - Si un moteur l'exige un jour, l'erreur sera explicite. La réponse est alors un bump dans horde, appliqué seulement à la recette des moteurs ovms-gui, sans rien télécharger côté utilisateur.
- **Basculer automatiquement de moteur : non.** Les deux régressions mesurées (Whisper NPU 5x plus lent, TranslateGemma qui ne charge plus) le montrent. « Installé » n'est pas « activé », et toute bascule est une décision explicite, réversible en un clic.
- **Toucher l'OVMS système ou les services : jamais.** Ni sudo ni écriture dans `/etc` depuis l'interface.
- **Ce qu'on ne détecte pas** : les régressions de performance, comme le cas de Whisper. Le témoin vérifie que le moteur voit les périphériques et charge les modèles, pas qu'il est aussi rapide. Il faut le dire dans l'interface.

### 4.2 Comment rendre le moteur exécutable sous NixOS

| Option | Verdict |
|---|---|
| **`nix-build` en utilisateur d'une recette exportée par horde** | **Recommandé.** C'est la recette qui marche déjà (autoPatchelf, wrapProgram avec level-zero, `/run/opengl-driver/lib`, jinja2). Le hash est vérifié par Nix et l'`--out-link` sert de racine GC. Pas de sudo à chaque mise à jour, et les services ne sont pas touchés. Si une weekly réclame une bibliothèque nouvelle, autoPatchelf échoue explicitement, au lieu de l'échec silencieux du « NPU retiré ». |
| nix-ld + `programs.nix-ld.libraries` | Repli possible. Mais ovms-gui devrait reconstruire lui-même `LD_LIBRARY_PATH` et un `PYTHONPATH` jinja2 compatible avec le Python 3.14 embarqué, et la liste des `DT_NEEDED` est à maintenir à la main. Plus de pièces mobiles. **Je ne sais pas** si les `dlopen` des greffons voient `NIX_LD_LIBRARY_PATH`. |
| buildFHSEnv / steam-run | Fonctionne probablement, mais passe par bwrap. **Je ne sais pas** si le SIGTERM est relayé proprement. À éviter sans mesure. |
| patchelf dans le dossier utilisateur | Non : il pointe vers des chemins du store sans racine GC, et casse au prochain `nix-collect-garbage`. C'est du bricolage local. |

### 4.3 Le contrat avec horde : une modification, faite une fois par ezvk

Extraire la recette de `hosts/utu/ovms.nix` vers `pkgs/ovms-bin.nix`, paramétrée par `{ version, url, sha256 }`. L'OVMS système continue de l'appeler avec sa version épinglée, donc il garde la même dérivation et les services ne bougent pas. Puis on exporte un point d'entrée :

```nix
# hosts/utu/ovms.nix (ajout)
environment.etc."ovms-gui/engine.nix".text = ''
  { version, url, sha256 }:
  (import ${pkgs.path} {
     system = "${pkgs.stdenv.hostPlatform.system}";
     # reprendre ici la config/overlays éventuellement nécessaires à la recette
   }).callPackage ${../../pkgs/ovms-bin.nix} { inherit version url sha256; }
'';
```

- `fetchurl` accepte le sha256 en hexadécimal, tel que publié par Intel.
- Le nixpkgs interpolé est celui du système : il est déjà dans le store, et ovms-gui n'a pas besoin de `NIX_PATH`.
- **Je ne sais pas** si la recette actuelle dépend d'overlays ou d'`allowUnfree`. Les overlays de horde ne s'appliquent pas automatiquement à cet `import`.
- Si `/etc/ovms-gui/engine.nix` est absent (autre machine), la fonction est désactivée avec un message clair. Aucun repli bricolé.
- **Coût disque** : l'archive (dérivation à sortie fixe) et le résultat occupent chacun le store jusqu'au GC. Compter plusieurs Go par moteur. On en garde 3 au plus.

### 4.4 Disposition et sélection

```
~/.local/share/ovms-gui/engines/<id>        -> /nix/store/…-ovms-bin-…   (out-link = racine GC)
~/.local/share/ovms-gui/engines/<id>.json   {version, build, url, sha256, devices, date}
~/.local/share/ovms-gui/cache/<id ou system>/   cache de compilation PAR moteur
```

- **`id`** = les 12 premiers caractères du sha256. Il est adressé par le contenu, ce qui règle `weekly/latest` et les doublons.
- **Réglages** :
  - `engine` : `"system"` (défaut), un `id`, ou `"custom"` (qui utilise `ovms_bin`) ;
  - `previous_engine` : mémorisé à chaque bascule, il alimente le bouton « Revenir au précédent » ;
  - un bouton permanent « Utiliser l'OVMS système ».
- **Migration** : `ovms_bin == "/run/current-system/sw/bin/ovms"` devient `engine = "system"`.
- **Aucun repli** : un moteur absent donne ERROR (cf. B2).
- **Cache séparé** : on ne réutilise jamais des blobs GPU/NPU compilés par un autre OpenVINO. **Je ne sais pas** si la clé de cache d'OpenVINO inclut déjà la version ; séparer ne coûte rien.

### 4.5 Déroulé de l'installation

Tout est asynchrone, annulable, et rien ne touche au moteur actif avant la fin.

1. GET `<build>/ovms_ubuntu26.tar.gz.sha256`, analysé par `parse_sha256`. Si l'id existe déjà : « Déjà installé ».
2. `nix-build /etc/ovms-gui/engine.nix --argstr … --out-link engines/<id>`. Nix télécharge l'archive, vérifie le hash, patche et wrappe.
3. **Témoin** : le binaire lancé sur un port libre, avec un `config.json` vide, dans un dossier temporaire.
   - On lit « Available devices » et on arrête le processus.
   - Si un périphérique requis manque, l'installation est **refusée** : on retire le lien et le json, et le GC libère la place plus tard.
   - **Périphériques requis** = ceux que voit le moteur système, sondé de la même façon une fois et affiché. Ce n'est pas codé en dur : la règle reste valable si un périphérique disparaît légitimement.
4. `--version`, puis écriture de `<id>.json`. L'état devient « installé, non activé ».
5. **Essai des modèles** : bouton explicite, recommandé avant d'activer.
   - Le candidat tourne sur un port libre avec le vrai `config.json`. Le serveur géré est arrêté pendant l'essai : les services système occupent déjà le GPU et le NPU, il ne faut pas en rajouter.
   - On obtient un tableau « charge / ne charge plus » par modèle activé. Les erreurs du journal (`LOADING_FAILED`, « undeclared parameters ») y sont citées telles quelles.
   - **Je ne sais pas** si `GET /v1/config` liste l'état des graphes mediapipe en 2026.5. En repli, on compare `served` à `enabled_names()` après stabilisation.
6. **Avertissement au retour arrière** : des `--pull` ou `--configure` faits avec un moteur plus récent peuvent produire des `graph.pbtxt` que l'ancien moteur ne comprend pas. Seul le dépôt d'ovms-gui est concerné : les sources importées ne sont jamais écrites.

**Intégrité** : le `.sha256` vient du même serveur HTTPS. Il protège contre la corruption, pas contre une compromission du serveur. Nix l'impose ensuite. Pour le canal release GitHub, **je ne sais pas** si un `.sha256` et une archive ubuntu26 sont publiés. Sans `.sha256`, le hash est fixé au premier téléchargement, et l'interface doit le dire.

### 4.6 Code critique

**`ovms_gui/engines.py`** (bibliothèque standard seule, sans Qt) :

```python
"""Moteurs OVMS côte à côte : construits par Nix, vérifiés, choisis explicitement."""
from __future__ import annotations
import json, re, shutil, socket
from dataclasses import dataclass, asdict, field
from pathlib import Path
from .config import DATA_DIR

ENGINES_DIR = DATA_DIR / "engines"
BUILDER = Path("/etc/ovms-gui/engine.nix")
BASE = "https://storage.openvinotoolkit.org/repositories/openvino_model_server/packages/weekly/"
PACKAGE = "ovms_ubuntu26.tar.gz"
SYSTEM = "system"
_BUILD = re.compile(r"latest|\d{4}\.\d+\.\d+\.[0-9a-f]{7,40}")
_DEVICES = re.compile(r"Available devices\b[^:]*:\s*(.+)", re.I)

@dataclass
class Engine:
    id: str
    build: str
    version: str = ""
    url: str = ""
    sha256: str = ""
    devices: list[str] = field(default_factory=list)

    @property
    def binary(self) -> Path:
        return ENGINES_DIR / self.id / "bin" / "ovms"

def weekly_url(build: str) -> str:
    if not _BUILD.fullmatch(build):
        raise ValueError(f"Build inconnue : {build!r} (ex. 2027.0.0.497e7953c ou latest)")
    return f"{BASE}{build}/{PACKAGE}"

def parse_sha256(text: str) -> str:
    tok = (text.split() or [""])[0].lower()          # « hash » ou « hash  fichier »
    if not re.fullmatch(r"[0-9a-f]{64}", tok):
        raise ValueError("Fichier .sha256 illisible")
    return tok

def parse_devices(line: str) -> set[str] | None:
    m = _DEVICES.search(line)
    if not m:
        return None
    return {d.split(".")[0].upper() for d in re.split(r"[,\s]+", m.group(1)) if d}

def nix_build_args(eid: str, url: str, sha256: str, build: str) -> list[str]:
    return [str(BUILDER), "--argstr", "version", build, "--argstr", "url", url,
            "--argstr", "sha256", sha256, "--out-link", str(ENGINES_DIR / eid)]

def free_port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]

def installed() -> list[Engine]:
    out = []
    for meta in sorted(ENGINES_DIR.glob("*.json")):
        try:
            e = Engine(**json.loads(meta.read_text(encoding="utf-8")))
        except (OSError, ValueError, TypeError):
            continue
        if e.binary.is_file():
            out.append(e)
    return out

def register(e: Engine) -> None:
    (ENGINES_DIR / f"{e.id}.json").write_text(json.dumps(asdict(e), indent=2), encoding="utf-8")

def remove(eid: str) -> None:
    (ENGINES_DIR / eid).unlink(missing_ok=True)       # retire la racine GC
    (ENGINES_DIR / f"{eid}.json").unlink(missing_ok=True)

def resolve(choice: str, custom: str = "") -> str | None:
    """Binaire du moteur choisi, ou None. Jamais de repli."""
    if choice == SYSTEM:
        return shutil.which("ovms")
    if choice == "custom":
        p = Path(custom).expanduser()
        return str(p) if p.is_file() else None
    b = ENGINES_DIR / choice / "bin" / "ovms"
    return str(b) if b.is_file() else None

def cache_dir(choice: str) -> Path:
    return DATA_DIR / "cache" / choice
```

**Le témoin** (Qt, dans `engine_installer.py`) :

```python
class DeviceProbe(QObject):
    """Lance un binaire ovms sur un config vide, lit « Available devices », l'arrête."""
    done = Signal(object, str)            # set[str] | None, journal (20 dernières lignes)

    def __init__(self, backend, binary: str, timeout_ms: int = 90000, parent=None):
        super().__init__(parent)
        self.tmp = Path(tempfile.mkdtemp(prefix="ovms-probe-"))
        (self.tmp / "config.json").write_text('{"model_config_list": []}')
        self.devices, self.tail = None, []
        self.p = QProcess(self)
        self.p.setProcessChannelMode(QProcess.MergedChannels)
        backend._attach_lines(self.p, self._line)        # B4 : lignes entières
        self.p.finished.connect(self._end)
        self.p.errorOccurred.connect(lambda e: e == QProcess.FailedToStart and self._end())
        QTimer.singleShot(timeout_ms, lambda: self.p.state() != QProcess.NotRunning and self.p.kill())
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

    def _end(self, *_) -> None:
        if self.tmp:
            shutil.rmtree(self.tmp, ignore_errors=True); self.tmp = None
            self.done.emit(self.devices, "\n".join(self.tail))
```

L'installateur enchaîne les étapes : `_on_sha` → `nix-build` (QProcess) → `DeviceProbe` → `--version` → `register`. En cas de refus :

```python
def _on_probe(self, devices, tail):
    if devices is None or not self.required <= devices:
        engines.remove(self.eid)
        seen = ", ".join(sorted(devices or [])) or "aucune ligne « Available devices »"
        manque = ", ".join(sorted(self.required - (devices or set())))
        return self.finished.emit(False, f"Refusé : vus = {seen} ; manquants = {manque}.\n{tail}")
    ...
```

**Format de la ligne témoin.** Je crois qu'OVMS écrit `Available devices for Open VINO: CPU, GPU, NPU`, et la regex le couvre. **À confirmer sur utu**, car c'est le point dont tout dépend.

Une réponse proposait une sonde par `ctypes` sur `libopenvino_c.so`. C'est ingénieux, mais cela ne teste pas le binaire réellement lancé, ni son wrapper. Je la classe au plus comme diagnostic complémentaire, pas comme témoin.

### 4.7 Vérification sur utu, dans cet ordre, avant d'écrire l'interface

1. **Ligne témoin** :
   ```sh
   echo '{"model_config_list":[]}' > /tmp/c.json
   ovms --rest_port 8123 --config_path /tmp/c.json --log_level INFO 2>&1 | grep -i "available devices"
   ```
   Relever le texte exact.
2. **Contrat horde**, après la modification :
   ```sh
   nix-build /etc/ovms-gui/engine.nix --argstr version 2027.0.0.497e7953c \
     --argstr url …/ovms_ubuntu26.tar.gz \
     --argstr sha256 $(curl -s ….sha256 | cut -d' ' -f1) --out-link /tmp/e
   ```
   Cela montre si autoPatchelf réclame une dépendance nouvelle en 2027.0, et si le greffon Python change de version (**je ne sais pas**).
3. `/tmp/e/bin/ovms` avec le même test que l'étape 1 : on doit lire `CPU, GPU, NPU`.
4. **Cas négatif** : même test avec un wrapper sans level-zero. On doit lire `CPU` seul, et l'installateur doit refuser.
5. **Services** : `systemctl status` des services Whisper, Kokoro, LLM, vision et embeddings. Même chemin store, pas de redémarrage.
6. **Retour arrière** : passer système → weekly → système. Les caches restent séparés, et TranslateGemma ou Whisper refonctionnent dès le retour.
7. **Tests** : dans `fake_ovms.py`, ajouter la ligne `Available devices…` et une variante `OVMS_FAKE_DEVICES=CPU`. Ajouter un faux `nix-build` dans le `PATH`. Tout reste dans `tests/test_gui.py`.

---

## 5. Ce qu'il ne faut PAS changer

- La gestion de config par `ovms --add_to_config` / `--remove_from_config`, et `--pull` / `--configure` : ce sont les mécanismes amont.
- L'import par liens, qui ne modifie jamais la source, et la suppression qui ne retire que les liens.
- La détection EXTERNAL et le serveur piloté par QProcess (pas de systemd).
- PySide6 comme seule dépendance, et le test de bout en bout avec faux ovms (on le complète).
- Les réglages XDG en JSON avec écriture atomique (on corrige seulement les droits), le port 8000 et l'emplacement du dépôt.
- L'OVMS système, sa version épinglée et les services d'utu. Aucune option « mettre à jour l'OVMS système » dans l'interface.
- Le choix du toolkit relève de la partie 2. `engines.py` et `parse_graph`, sans Qt, sont réutilisables quoi qu'il arrive.

## 6. Ce que je ne sais pas

- Le format exact de la ligne « Available devices » selon les versions.
- La liste des dépendances d'une weekly 2027.0, et si son greffon Python reste en 3.14.
- Si la recette horde dépend d'overlays ou d'`allowUnfree`.
- Si OVMS relit seul un `graph.pbtxt` modifié, et si `--configure` sans `--task` préserve la tâche.
- Les ports des services système.
- Si `GET /v1/config` donne l'état des graphes mediapipe.
- Si les releases GitHub publient un `.sha256` et une archive ubuntu26.
- S'il existe un index machine du dossier `weekly/` (sinon : bouton « latest » et champ `<version>.<commit>` validé).
- Le sens du suffixe `.lfswip` dans `delete()`. Probablement un résidu de téléchargement LFS d'`ovms --pull`. À confirmer avant de le supprimer.

## 7. Ordre de livraison

1. **Correctifs courts et sûrs** (moins de 5 min de test chacun sur utu) : B1, B2, B4, B5, B9, B10, B13, puis B3.
2. **Ensuite** : B6, B7, B8 et B12, puis O2. Mesurer O1 avant de décider l'asynchrone, en coordination avec la partie 2.
3. **Horde** : recette paramétrée et `/etc/ovms-gui/engine.nix`, validées à la main (§4.7, étapes 1 à 5).
4. **Moteur** : `engines.py`, `DeviceProbe` et l'installateur. Suppression d'`install_ovms` et de `gpu_diagnostic`.
5. **Finitions** : essai des modèles avant activation, cache par moteur, avertissement au retour arrière.
6. **B11**, après le test `diff`.

