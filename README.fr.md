# Stevie Control

**Application non officielle pour la platine Philips TAV3000 « The Stevie », sous Linux et Windows 11.**

> [!IMPORTANT]
> Ce projet est indépendant. Il n'est ni créé, ni approuvé, ni pris en charge par Philips ou TP Vision. Utilisez-le à vos risques ; il est fourni sans garantie.

[English](README.md)

Stevie Control fait depuis un ordinateur ce que l'application mobile fait depuis un téléphone, en Bluetooth Low Energy. Il ne diffuse pas le son de l'ordinateur : il commande la platine.

| Windows 11 | Linux |
|:---:|:---:|
| ![Section Écoute sous Windows : source, volume et lecture](docs/screenshots/windows-listen-fr.png) | ![Section Son sous Linux : styles sonores et égaliseur 7 bandes](docs/screenshots/linux-sound-fr.png) |
| ![Télécommande sous Windows, thème sombre](docs/screenshots/windows-remote-fr.png) | ![Section Sonic sous Linux, thème sombre](docs/screenshots/linux-sonic-fr.png) |

*Captures faites avec une platine simulée.*

## Fonctions

- **Écoute** : source (phono, Bluetooth, Audio In, Auracast™), volume, sourdine, lecture/pause, précédent, suivant, et sélection rapide des profils d'égaliseur PC (synchronisée entre Écoute, Son & EQ et mode Mini).
- **Son & EQ** : styles sonores intégrés, graves et aigus, égaliseur 7 bandes, profils personnels, comparaison A/B avec une courbe plate.
- **Sonic** : ambiances sonores intégrées à la platine, avec minuterie et volume.
- **Diffusion** : réception et émission Auracast™, sortie Bluetooth (BT Out), LE Audio.
- **Télécommande** : les touches de la télécommande.
- **Platine** : modèle, versions, aide à l'association, contrôle des enceintes intégrées (firmware personnalisé `00.00.57` ou plus récent), et mise à jour du firmware.
- **Interface** : barre latérale rétractable en rail d'icônes (`F9` sous Linux), barre basse unifiée avec statut et bouton Connecter / Déconnecter, modale d'association bloquante, couleur d'accentuation système sous Windows, et **mode Mini** avec l'essentiel.
- **Menu de l'application** (`☰` sous Linux, `⋯` sous Windows) : choix de la langue et fenêtre À propos.
- **`stevie-ctl`** : les mêmes commandes depuis un terminal ou un script.

Seule la TAV3000 a été testée.

## Mise à jour du firmware : à lire avant tout

> [!WARNING]
> **La mise à jour du firmware est une opération sensible. Une coupure ou une erreur pendant le transfert peut endommager définitivement la platine. Ne l'éteignez pas et ne coupez pas le Bluetooth pendant la mise à jour.** Cette application n'est ni conçue ni approuvée par Philips, et l'application officielle Philips reste disponible.

- La recherche d'une mise à jour envoie l'adresse Bluetooth de la platine, son modèle et sa version de firmware à un serveur utilisé par l'application officielle (`prod.tpvdevices.com`). L'application ne le fait que si vous le demandez.
- Si vous installez tout de même une mise à jour, n'éteignez ni la platine ni le Bluetooth avant la fin.
- Pour retirer ces fonctions, lancez l'application avec la variable d'environnement `STEVIE_FIRMWARE_UPDATE=0`.

Rien d'autre dans Stevie Control n'utilise Internet.

## Installation sous Linux

Téléchargez le paquet de votre système depuis la [page des versions](https://github.com/ElMajor76/stevie-control/releases), puis lancez dans le dossier de téléchargement :

```bash
sudo dnf install ./stevie-control-*.noarch.rpm   # Fedora 40 ou plus récent
sudo apt install ./stevie-control_*_all.deb      # Debian 13, Ubuntu 24.04 ou plus récent
```

Stevie Control apparaît alors dans le menu des applications, et `stevie-ctl` fonctionne dans un terminal. Essayé sur Fedora 45, Debian 13 et Ubuntu 24.04.

Pour les autres distributions avec Flatpak, il existe aussi un fichier `.flatpak` :

```bash
flatpak install --user ./stevie-control-*.flatpak
flatpak run --command=stevie-ctl io.github.philips_stevie.Control status   # la ligne de commande
```

Il a besoin du dépôt Flathub pour télécharger l'environnement GNOME. Il ne se met pas à jour tout seul.

### Sans paquet

Il faut Python 3.11 ou plus récent, GTK 4, Libadwaita 1.4 ou plus récent, PyGObject, Pycairo et BlueZ. Par exemple :

```bash
sudo dnf install python3-gobject gtk4 libadwaita python3-cairo bluez                       # Fedora
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 bluez             # Debian, Ubuntu
```

Téléchargez les sources depuis la [page des versions](https://github.com/ElMajor76/stevie-control/releases), décompressez-les, puis lancez dans leur dossier :

```bash
./philips-stevie      # l'application
./stevie-ctl status   # la ligne de commande
```

Pour ajouter l'application au menu, dans le même dossier :

```bash
mkdir -p ~/.local/share/applications ~/.local/share/icons/hicolor/512x512/apps
cp assets/io.github.philips_stevie.Control.png ~/.local/share/icons/hicolor/512x512/apps/
sed "s|^Exec=.*|Exec=\"$PWD/philips-stevie\"|" packaging/linux/io.github.philips_stevie.Control.desktop \
  > ~/.local/share/applications/io.github.philips_stevie.Control.desktop
```

## Installation sous Windows 11

Téléchargez `stevie-control-…-windows.zip` depuis la [page des versions](https://github.com/ElMajor76/stevie-control/releases) et décompressez-le. Il contient `StevieControl.exe` (l'application) et `stevie-ctl.exe` (la ligne de commande). Il n'y a rien à installer. Les programmes ne sont pas signés : Windows peut afficher un avertissement au premier lancement.

Pour les fabriquer vous-même, voir [CONTRIBUTING.md](CONTRIBUTING.md) (en anglais).

## Première connexion

1. Allumez la platine. Elle se met en veille après 15 minutes sans utilisation.
2. Déconnectez-la de l'application mobile : elle n'accepte qu'un appareil de commande à la fois.
3. Ouvrez Stevie Control et connectez-vous.
4. Si l'application le demande, appuyez sur la **touche Lecture/Pause (▶⏸) de la platine** pour autoriser l'ordinateur. Une fenêtre de confirmation reste affichée au-dessus de l'interface et verrouille les commandes jusqu'à validation (ou déconnexion).

## Raccourcis clavier

| Touches | Action |
|---------|--------|
| `Ctrl+1` à `Ctrl+6` | Changer de section |
| `Ctrl+M` | Mode Mini / vue complète |
| `F9` | Replier / déployer la barre latérale (Linux) |
| `Ctrl+R` | Actualiser |
| `↑` ou `+`, `↓` ou `−` | Volume |
| `M` | Sourdine |
| `1` à `4` | Source |
| `Espace` | Lecture / pause |

## Ligne de commande

```bash
stevie-ctl status                 # état actuel (--json pour les scripts)
stevie-ctl vol +2                 # relatif (+N / -N) ou absolu (0 à 32)
stevie-ctl mute toggle            # on | off | toggle
stevie-ctl source phono           # phono | bt | audio_in | aura
stevie-ctl eq equilibre           # equilibre | chaleureux | lumineux | puissant | clair | perso
stevie-ctl preset list            # vos profils d'égaliseur
stevie-ctl preset apply "Rock"
stevie-ctl sonic relax --timer 2 --vol 40
stevie-ctl key power              # une touche de la télécommande
stevie-ctl speakers status        # status | on | off (firmware personnalisé >= 00.00.57)
stevie-ctl fw-check               # chercher un firmware (voir l'avertissement plus haut)
```

Codes de retour : `0` confirmé par la platine, `1` erreur ou absence de confirmation, `3` mise en veille probable mais non confirmée, `4` commande des enceintes intégrées réservée au firmware personnalisé `00.00.57` ou plus récent, `130` interruption par Ctrl+C.

Sous Linux, `stevie-ctl` et l'application peuvent fonctionner en même temps.

## Langues

L'application existe en 39 langues et suit celle du système. Vous pouvez en choisir une autre dans le menu de l'application (`☰` sous Linux, `⋯` sous Windows). La plupart des traductions n'ont pas été relues par une personne dont c'est la langue : les corrections sont bienvenues, voir [CONTRIBUTING.fr.md](CONTRIBUTING.fr.md).

## Vos données

| | Linux | Windows |
|---|---|---|
| Réglages et profils | `~/.config/philips-stevie` | `%APPDATA%\philips-stevie` |
| Autres fichiers | `~/.local/share/philips-stevie` | `%LOCALAPPDATA%\philips-stevie` |

Ces fichiers contiennent l'adresse Bluetooth de la platine : retirez-la avant de les partager.

## Documentation

Toute la documentation du projet est disponible en français et en anglais :

- **Protocole Bluetooth** : [docs/protocol.fr.md](docs/protocol.fr.md) · [English](docs/protocol.md)
- **Architecture du firmware (`0.0.55`)** : [docs/firmware.fr.md](docs/firmware.fr.md) · [English](docs/firmware.md)
- **Firmwares personnalisés (`V56` et `V57`) et script patcher** : [docs/custom-firmware.fr.md](docs/custom-firmware.fr.md) · [English](docs/custom-firmware.md)
- **Contribuer** : [CONTRIBUTING.fr.md](CONTRIBUTING.fr.md) · [English](CONTRIBUTING.md)

## Licence

Le code est sous licence [GNU GPL, version 3 ou ultérieure](LICENSE).

L'icône de l'application et l'icône Auracast™ du dossier `assets/` viennent de l'application officielle et appartiennent à leurs propriétaires respectifs. **Elles ne sont pas couvertes par la licence GPL de ce projet.** Voir [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md), qui liste aussi les composants utilisés et des icônes libres de remplacement.

Philips est une marque de Koninklijke Philips N.V. Auracast™ et Bluetooth® sont des marques de Bluetooth SIG, Inc.
