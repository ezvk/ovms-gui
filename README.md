# ovms-gui

Interface de bureau pour [OpenVINO Model Server](https://github.com/openvinotoolkit/model_server),
sur le modèle de l'application Ollama : une icône dans la zone de notification qui fait tourner
le serveur en arrière-plan, plus une fenêtre pour gérer les modèles et discuter.

- **Tray** : état du serveur (gris arrêté, orange démarrage, vert en marche, rouge erreur),
  démarrer/arrêter, activer ou désactiver un modèle, copier l'URL de l'API. Fermer la fenêtre
  laisse l'application dans le tray ; « Quitter » arrête aussi le serveur.
- **Modèles** : recherche sur Hugging Face (format OpenVINO ou GGUF), téléchargement avec reprise
  (`ovms --pull`), choix CPU / GPU / NPU, activation, suppression.
- **Import** : « Importer… » ajoute des modèles OpenVINO déjà présents sur le disque (un dossier
  de modèles ou un dossier qui en contient, par ex. `/var/lib/ovmodels`) sans les copier : le
  dépôt reçoit des liens vers leurs fichiers et son propre `graph.pbtxt` (`ovms --configure`,
  options par modèle), le dossier d'origine n'est jamais modifié et « Supprimer » ne retire que
  les liens.
- **Chat** : streaming sur l'API OpenAI d'OVMS (`/v3/chat/completions`), affichage de la réflexion
  et du débit en tokens/s. Le serveur est démarré automatiquement au premier message.
- **Réglages** : port, dossier des modèles, exposition réseau, déchargement après inactivité,
  jeton Hugging Face, lancement à l'ouverture de session.

## Installation

```sh
sh install.sh        # crée .venv, le lanceur ~/.local/bin/ovms-gui et l'entrée de menu
ovms-gui             # ou : ovms-gui --hidden  (directement dans le tray)
```

Seule dépendance Python : PySide6 (Qt 6). Sous NixOS, sans `install.sh` :
`nix-shell -p "python3.withPackages (ps: [ ps.pyside6 ])" --run "python -m ovms_gui"`.

### OVMS lui-même

OVMS doit voir les pilotes : si « Available devices » n'annonce que `CPU`, il ne trouve ni le
chargeur level-zero ni les ICD OpenCL (`OCL_ICD_VENDORS`), par ex. sous NixOS hors d'un service.

L'application cherche `ovms` dans le `PATH`, puis dans `~/.local/share/ovms-gui/ovms/bin`,
`~/ovms/bin`, `~/intel/ovms/bin` et `/opt/ovms/bin`. Sinon : Réglages → « Installer OVMS… »
télécharge le paquet officiel (build hebdomadaire) dans `~/.local/share/ovms-gui/ovms`, ou
indiquez le chemin de votre exécutable.

### Tray sous Hyprland / Sway

L'icône utilise le protocole StatusNotifierItem : il faut un hôte, par exemple le module `tray`
de waybar. Sans hôte, la fenêtre reste accessible en relançant `ovms-gui` (instance unique).
La case « Lancer à l'ouverture de session » écrit `~/.config/autostart/ovms-gui.desktop` ; si
votre session n'exécute pas l'autostart XDG, ajoutez plutôt :

```
exec-once = ovms-gui --hidden      # Hyprland
exec ovms-gui --hidden             # Sway
```

## Utiliser l'API depuis d'autres outils

URL de base : `http://localhost:8000/v3` (compatible OpenAI, clé quelconque). Cochez
« Accessible depuis le réseau » pour l'ouvrir au réseau local ou au tailnet : l'API n'a alors
aucune authentification, sauf à ajouter `--api_key_file <fichier>` dans « Options ovms en plus ».

## Laisser la place à une autre application (ex. geshtu)

ovms-gui sert aux expériences ; quand un outil de travail a besoin du GPU ou du port, il peut
piloter l'instance en cours sans la fermer :

```sh
ovms-gui --stop-server    # arrête OVMS, ne rend la main qu'une fois le serveur arrêté ; affiche « stopped »
ovms-gui --start-server   # le relance (lance ovms-gui dans le tray s'il ne tournait pas)
ovms-gui --status         # stopped | starting | running | external | error
```

`--stop-server` et `--status` ne lancent jamais l'application : sans instance, ils répondent
`stopped` tout de suite. Si un autre OVMS occupe déjà le port, ovms-gui l'affiche comme
« lancé hors de l'application » et ne démarre pas le sien.

## Fichiers

| Quoi | Où |
|---|---|
| Réglages | `~/.config/ovms-gui/settings.json` |
| Modèles + `config.json` d'OVMS | `~/.local/share/ovms-gui/models` |
| Cache de compilation | `~/.local/share/ovms-gui/cache` |

## Tests

`python tests/test_gui.py` déroule tout le parcours (téléchargement, chat, réglages, plantage)
contre un faux `ovms` (`tests/fake_ovms.py`), sans OpenVINO ni affichage.

## Limites connues (v0.1)

- Les discussions ne sont pas conservées d'une session à l'autre.
- Chat texte uniquement (pas d'images ni de pièces jointes) ; les modèles d'embeddings, d'image
  ou audio se téléchargent et se servent, mais ne s'utilisent que par l'API.
- Le déchargement après inactivité demande un OVMS récent ; l'option est ignorée sinon.
