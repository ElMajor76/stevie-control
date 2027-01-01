# Contribuer

[English](CONTRIBUTING.md)

Les contributions sont acceptées sous la licence du projet, GPL-3.0-or-later. Ne publiez jamais de code, d'images ni de fichiers firmware extraits de l'application officielle.

Avant de publier un journal, une capture d'écran ou un fichier, retirez les adresses Bluetooth et les chemins personnels.

## Traductions

Les textes de l'application se trouvent dans `po/<langue>.po`. Aucune connaissance en programmation n'est nécessaire :

1. Ouvrez le fichier de votre langue avec [Poedit](https://poedit.net/).
2. Corrigez ou complétez les textes. Lisez les notes destinées aux traducteurs : elles indiquent où apparaît chaque texte et quand la place est limitée.
3. Enregistrez, puis envoyez le fichier `.po`.

Règles :

- Gardez tels quels les mots entre accolades, comme `{name}` ou `{level}`. Vous pouvez changer leur place.
- Ne traduisez pas Stevie Control, Philips, The Stevie, Auracast™, LE Audio, BT Out, Sonic, ni les libellés de touches PAIRING, POWER, SOUND, BT OUT et VOL+.
- Gardez des libellés courts pour les boutons.
- N'adoucissez pas les avertissements concernant la mise à jour du firmware.

Avec les outils GNU gettext installés, vous pouvez vérifier et tester votre travail :

```bash
python3 scripts/i18n.py check de      # textes manquants et variables erronées
python3 scripts/i18n.py compile       # génère les fichiers utilisés par l'application
STEVIE_LANG=de ./philips-stevie       # ouvre l'application en allemand
```

Pour ajouter une nouvelle langue, ajoutez-la à `LANGUAGES` dans `src/philips_stevie/i18n.py`, vérifiez sa règle de pluriel dans `scripts/i18n.py`, puis lancez `python3 scripts/i18n.py update <code>`.

## Code

- `protocol.py`, `config.py`, `fota.py` et `cli_core.py` sont partagés. `ui/` contient l'interface Linux (GTK 4) et `win/` l'interface Windows (PySide6).
- Les commentaires sont en français, et les textes affichés aux utilisateurs sont en anglais dans `_()`. Lancez `python3 scripts/i18n.py update` après toute modification de texte.
- Utilisez exactement le même texte anglais sous Linux et sous Windows.

## Tests

Les tests simulent le Bluetooth et le serveur de mise à jour. Ils ne contactent jamais une platine réelle.

```bash
python3 -m unittest discover -s tests                                            # tout
PYTHONPATH=src python3 -m unittest tests/test_stevie.py tests/test_fota.py       # sans serveur graphique
```

Les tests `test_win_*` nécessitent les paquets Windows, et `test_ui_gtk` nécessite GTK 4 et un affichage.

Ne testez jamais un transfert de firmware sur une platine que vous n'êtes pas prêt à perdre.

## Compiler les programmes Windows

Sous Windows 11 avec Python 3.12 :

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r packaging\requirements-windows.txt
.venv\Scripts\python packaging\build_windows.py
.venv\Scripts\python scripts\collect_licenses.py
```

`StevieControl.exe`, `stevie-ctl.exe` et les licences de leurs composants sont créés dans `dist\`. Lisez [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) avant de les redistribuer.

Pour vérifier le Bluetooth sans modifier aucun réglage : `python -m philips_stevie.win.diag`, avec `PYTHONPATH=src`.

## Construire les paquets Linux

Avec Podman, `packaging/linux/build_packages.sh` crée le `.rpm` et le `.deb` dans `dist/`. Chaque paquet est construit dans un conteneur, sans rien installer sur votre système. Si Flatpak et `org.gnome.Platform//51` sont installés, il crée aussi le `.flatpak`.

## Créer une archive des sources

```bash
python3 scripts/make_release.py
```

Ce script crée `dist/stevie-control-<version>-source.tar.gz` à partir d'une liste blanche de fichiers et s'arrête s'il détecte une adresse Bluetooth, un chemin personnel ou un autre motif sensible.
