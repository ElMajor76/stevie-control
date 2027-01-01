# Contributing

[Français](CONTRIBUTING.fr.md)

Contributions are accepted under the license of the project, GPL-3.0-or-later. Do not send code, images or firmware taken from the official app.

Before posting a log, a screenshot or a file, remove Bluetooth addresses and personal paths.

## Translations

The texts of the app are in `po/<language>.po`. You do not need to know how to program:

1. Open the file of your language with [Poedit](https://poedit.net/).
2. Correct or complete the texts. Read the notes for translators: they say where a text appears and when space is limited.
3. Save, then send the `.po` file.

Rules:

- Keep the words in braces unchanged, such as `{name}` or `{level}`. You may move them.
- Do not translate Stevie Control, Philips, The Stevie, Auracast™, LE Audio, BT Out, Sonic, or the key names PAIRING, POWER, SOUND, BT OUT and VOL+.
- Keep button texts short.
- Do not soften the firmware warnings.

With the GNU gettext tools installed, you can check and try your work:

```bash
python3 scripts/i18n.py check de      # missing texts and wrong variables
python3 scripts/i18n.py compile       # makes the files used by the app
STEVIE_LANG=de ./philips-stevie       # opens the app in German
```

For a new language, add it to `LANGUAGES` in `src/philips_stevie/i18n.py`, check its plural rule in `scripts/i18n.py`, then run `python3 scripts/i18n.py update <code>`.

## Code

- `protocol.py`, `config.py`, `fota.py` and `cli_core.py` are shared. `ui/` is the Linux interface (GTK 4), `win/` the Windows one (PySide6).
- Comments are in French, and texts shown to users are in English inside `_()`. Run `python3 scripts/i18n.py update` after changing a text.
- Use the same English text on Linux and Windows.

## Tests

The tests simulate Bluetooth and the update server. They never contact a turntable.

```bash
python3 -m unittest discover -s tests                                            # everything
PYTHONPATH=src python3 -m unittest tests/test_stevie.py tests/test_fota.py       # no display needed
```

The `test_win_*` tests need the Windows packages, and `test_ui_gtk` needs GTK 4 and a display.

Never test a firmware transfer on a turntable you are not ready to lose.

## Building the Windows programs

On Windows 11 with Python 3.12:

```powershell
py -3.12 -m venv .venv
.venv\Scripts\python -m pip install -r packaging\requirements-windows.txt
.venv\Scripts\python packaging\build_windows.py
.venv\Scripts\python scripts\collect_licenses.py
```

`StevieControl.exe`, `stevie-ctl.exe` and the licenses of their components are created in `dist\`. Read [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md) before distributing them.

To check Bluetooth without changing any setting: `python -m philips_stevie.win.diag`, with `PYTHONPATH=src`.

## Building the Linux packages

With Podman, `packaging/linux/build_packages.sh` creates the `.rpm` and the `.deb` in `dist/`. Each one is built in a container, so nothing is installed on your system. If Flatpak and `org.gnome.Platform//51` are installed, it also creates the `.flatpak`.

## Making a source archive

```bash
python3 scripts/make_release.py
```

It creates `dist/stevie-control-<version>-source.tar.gz` from a fixed list of files, and stops if it finds a Bluetooth address, a personal path or another sensitive text.
