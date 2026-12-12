# Revue du conseil 2026-12-12 : vérification des objections

Chaque point du conseil a été confronté au code (commit 8d99c5c) et à utu le 2026-12-12.

## Réponses aux « je ne sais pas » (mesurées sur utu)

| Question | Réponse | Source |
|---|---|---|
| Format de la ligne témoin | `Available devices for Open VINO: CPU, GPU, NPU` (`modelmanager.cpp:238`, niveau info) | journal des services OVMS d'utu |
| Port 8000 occupé par un service ? | Non. Les services OVMS d'utu écoutent sur 8093-8101 | `ss -ltn` |
| Plusieurs processus sur GPU/NPU en même temps | Oui : plusieurs services OVMS voient CPU, GPU, NPU à 150 ms d'écart | journal |
| `ovms --help` bloquant ? | 0,018 s : négligeable | `time` |
| `config.json` relu sans reload ? | Oui, `--file_system_poll_wait_seconds`, 1 s par défaut | `ovms --help` |
| Releases GitHub : archive ubuntu26 et `.sha256` ? | Oui, les deux (v2026.5.1) | API GitHub |
| Index du dossier weekly | `https://storage.openvinotoolkit.org/filetree.json` | vérifié le 2026-12-11 |
| horde est un flake ? La recette dépend d'overlays ? | Flake. L'overlay de `ovms.nix` ne fait que publier le paquet sous un nom ; pas d'`allowUnfree` | `hosts/utu/ovms.nix` |
| `qtbase_fr.qm` présent | Oui (qttranslations 6.12.0) | nix-shell |
| Hôte SNI et notifications sur utu | noctalia fournit `org.kde.StatusNotifierWatcher` et `org.freedesktop.Notifications` | `busctl --user` |

## Retenu (confirmé dans le code)

- Partie 1 : B1 (ERROR effacé : `start()` sans `_crashed`), B2 (repli silencieux de `find_ovms`), B3, B4, B5 (`singleShot(15000)` sans génération), B6, B7 (le reload n'est pas limité au serveur géré), B8, B9, B10, B12, B13.
- Installation actuelle inopérante (`rm -rf` avant toute vérification, pas de `.sha256`, pas d'`errorOccurred`, `on_installed` remet `ovms_bin` à vide, donc l'OVMS système reste utilisé).
- Partie 2 : B1 à B4 du chat (annulation avant le premier jeton : deux tours `user`), B5 (`--hidden` ignoré), B6 (`closeEvent`), B9, B11, B12, B13, B14, O3, O4.
- Conception du moteur : weekly et releases d'OVMS, construites par Nix avec la recette de horde exposée en fonction, témoin « Available devices », bascule explicite, cache par moteur, retour au système en un clic. Pas de nightly OpenVINO greffée, pas de pilotes ni de loader téléchargés par l'interface.
- Toolkit : on garde Qt 6 / PySide6. GTK 4 n'a pas d'API d'icône de notification et l'application repose sur elle (modèle Ollama). C'est une décision de Claude, à revoir si ezvk renonce à l'icône.

## Écarté ou ramené

- « `enable`/`disable` sans effet sans redémarrage » : faux, OVMS relit `config.json` chaque seconde.
- O1 (tout passer en asynchrone) : ramené. `--help` prend 18 ms. Seul `import_from` en boucle reste à mesurer.
- B7 de la partie 2 (comparer à `/dev/dri` et `/dev/accel`) : gardé comme alerte pour le serveur en service ; l installateur, lui, compare au moteur du système (partie 1, §4.5), plus juste.
- B8 provisoire de la partie 2 (sélectionner l'OVMS téléchargé) : inutile, l'installation actuelle est supprimée.
- Case « Chargeur level-zero 1.37 » de la maquette Moteur : écartée (même raison que les pilotes).
