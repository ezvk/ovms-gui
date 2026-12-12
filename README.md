# ovms-gui

Interface de bureau pour [OpenVINO Model Server](https://github.com/openvinotoolkit/model_server),
sur le modèle de l'application Ollama : une icône dans la zone de notification qui fait tourner
le serveur en arrière-plan, plus une fenêtre pour gérer les modèles et discuter.

- **Tray** : état du serveur, par une forme autant que par une couleur (○ arrêté, ◐ démarrage,
  ● en marche, ◈ serveur externe, ✖ erreur), démarrer/arrêter, activer ou désactiver un modèle,
  copier l'URL de l'API, alerte si OVMS ne voit pas le GPU ou le NPU de la machine. Fermer la
  fenêtre laisse l'application dans le tray ; « Quitter » arrête aussi le serveur.
- **Fenêtre** : une barre latérale (Discussion, Modèles, Moteur, Journal, Réglages ; Ctrl+1 à 5)
  dont le pied montre toujours l'état du serveur, les périphériques vus et le bouton Démarrer.
- **Modèles** : onglet « Installés » (activation, périphérique, retrait) et onglet « Catalogue
  Hugging Face » (format OpenVINO ou GGUF ; aucune requête réseau tant qu'il n'est pas ouvert),
  téléchargement avec reprise (`ovms --pull`), progression, temps restant et annulation visibles
  depuis les deux onglets.
- **Import** : « Importer… » ajoute des modèles OpenVINO déjà présents sur le disque (un dossier
  de modèles ou un dossier qui en contient, par ex. `/var/lib/ovmodels`) sans les copier : le
  dépôt reçoit des liens vers leurs fichiers et son propre `graph.pbtxt` (`ovms --configure`,
  options par modèle), le dossier d'origine n'est jamais modifié et « Supprimer » ne retire que
  les liens.
- **Discussion** : streaming sur l'API OpenAI d'OVMS (`/v3/chat/completions`), affichage de la
  réflexion, du débit (mesuré depuis le premier jeton) et du délai avant le premier jeton. Le
  serveur est démarré automatiquement au premier message ; Échap arrête la réponse.
- **Moteur** : moteur en service et périphériques qu'il voit, moteurs installés côte à côte,
  versions disponibles (releases et weekly d'OVMS), installation, essai des modèles, retour au
  moteur précédent ou à celui du système en un clic. Voir plus bas.
- **Réglages** : par groupes (réseau, modèles, Hugging Face, discussion, session, avancé). Un
  réglage qui touche au serveur propose « Redémarrer le serveur » au lieu de le couper d'office.

## Installation

```sh
sh install.sh        # crée .venv, le lanceur ~/.local/bin/ovms-gui et l'entrée de menu
ovms-gui             # ou : ovms-gui --hidden  (directement dans le tray)
```

Seule dépendance Python : PySide6 (Qt 6). Sous NixOS, sans `install.sh` :
`nix-shell -p "python3.withPackages (ps: [ ps.pyside6 ])" --run "python -m ovms_gui"`.

### Le moteur (OVMS lui-même)

Le moteur est un choix explicite (page Moteur), sans repli silencieux de l'un sur l'autre :

- **OVMS du système** (par défaut) : l'`ovms` du `PATH`.
- **Un moteur installé par ovms-gui** : une release ou une build hebdomadaire d'OVMS.
- **Autre exécutable…** : un chemin choisi à la main.

Si le moteur choisi est introuvable, le serveur passe en erreur et le dit.

**Pas de « nightly ».** OVMS publie des releases et des builds hebdomadaires, pas de nightly. Les
nightlies d'OpenVINO ne contiennent que le moteur d'inférence : OVMS embarque son propre OpenVINO,
GenAI et ses greffons GPU/NPU, compilés ensemble ; on ne les remplace pas un par un.

**Installation d'un moteur (NixOS).** Une archive Ubuntu ne tourne pas telle quelle sous NixOS :
il lui faut le chargeur level-zero (sans lui, OVMS démarre et retire le GPU et le NPU en silence),
les pilotes de `/run/opengl-driver` et jinja2. ovms-gui fait donc construire l'archive par la
recette Nix du système, exportée dans `/etc/ovms-gui/engine.nix` (dépôt horde, module ovms-gui) :

1. empreinte `.sha256` publiée à côté de l'archive ;
2. `nix-build` (téléchargement, vérification de l'empreinte, correction des binaires, lanceur),
   avec un lien `~/.local/share/ovms-gui/engines/<id>` qui protège le résultat du ramasse-miettes ;
3. témoin : le nouveau moteur, lancé à vide sur un port libre, doit annoncer au moins les
   périphériques que voit celui du système (ligne « Available devices »), sinon il est refusé ;
4. enregistrement. Il n'est pas utilisé tant qu'on ne l'a pas choisi.

« Essayer les modèles » charge les modèles activés avec ce moteur, sur un port à part, et dit
lesquels ne chargent plus (un modèle converti par un OpenVINO plus ancien peut être refusé). Le
contrôle ne mesure pas la vitesse. Chaque moteur a son propre cache de compilation.

Sans `/etc/ovms-gui/engine.nix`, l'installation est désactivée et la page dit pourquoi. Les
pilotes GPU/NPU et le chargeur level-zero restent ceux du système : l'interface n'y touche pas.

### Convertir un GGUF une fois pour toutes

OVMS sert un GGUF en le reconvertissant à chaque chargement. « Convertir un GGUF… » (Modèles →
Installés) le convertit une seule fois en modèle OpenVINO, avec l OpenVINO GenAI du moteur en
service (propriété `enable_save_ov_model`, la même version que le serveur), sur CPU, dans
`~/.local/share/ovms-gui/converted/<nom>`, puis l importe. Lecteur automatique : LEGACY (llama,
qwen2, qwen3), puis FRONTEND si GenAI le suggère. Le GGUF d origine n est pas modifié.
La conversion demande beaucoup de mémoire (GGUF de 18 Go : 28 Go de RAM + 18 Go de swap
mesurés) : la fenêtre prévient si la machine en manque. Demande numpy (dépendance d ovms-gui).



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
« serveur externe » et ne démarre pas le sien.

## Fichiers

| Quoi | Où |
|---|---|
| Réglages | `~/.config/ovms-gui/settings.json` |
| Modèles + `config.json` d'OVMS | `~/.local/share/ovms-gui/models` |
| Cache de compilation | `~/.local/share/ovms-gui/cache` (moteur du système), `cache-engines/<id>` (autres) |
| Moteurs installés | `~/.local/share/ovms-gui/engines/<id>` (lien vers le magasin Nix) et `<id>.json` |
| Journal | `~/.local/share/ovms-gui/logs/ovms-gui.log` |

## Tests

`python tests/test_gui.py` déroule tout le parcours (téléchargement, discussion, import, réglages,
plantage, installation et essai d'un moteur, témoin des périphériques) contre un faux `ovms`
(`tests/fake_ovms.py`) et un faux `nix-build` (`tests/fake_nix_build.py`), sans OpenVINO, sans
réseau pour les moteurs, sans affichage.

## Limites connues (v0.1)

- Les discussions ne sont pas conservées d'une session à l'autre.
- Chat texte uniquement (pas d'images ni de pièces jointes) ; les modèles d'embeddings, d'image
  ou audio se téléchargent et se servent, mais ne s'utilisent que par l'API.
- Le déchargement après inactivité demande un OVMS récent ; l'option est ignorée sinon.
- L'installation de moteurs suppose NixOS et la recette exportée par le système.
