# Stevie Control

**Unofficial app for the Philips TAV3000 “The Stevie” turntable, for Linux and Windows 11.**

> [!IMPORTANT]
> This is an independent project. It is not made, approved or supported by Philips or TP Vision. Use it at your own risk; it comes with no warranty.

[Français](README.fr.md)

Stevie Control does from a computer what the mobile app does from a phone, over Bluetooth Low Energy. It does not play the computer's sound: it controls the turntable.

| Windows 11 | Linux |
|:---:|:---:|
| ![Listen section on Windows: source, volume and playback](docs/screenshots/windows-listen-en.png) | ![Sound section on Linux: sound styles and 7-band equalizer](docs/screenshots/linux-sound-en.png) |
| ![Remote control on Windows, dark theme](docs/screenshots/windows-remote-en.png) | ![Sonic section on Linux, dark theme](docs/screenshots/linux-sonic-en.png) |

*Screenshots made with a simulated turntable.*

## Features

- **Listen**: source (phono, Bluetooth, Audio In, Auracast™), volume, mute, play/pause, previous, next, and quick PC equalizer preset selection (synced across Listen, Sound & EQ, and Mini mode).
- **Sound & EQ**: built-in sound styles, bass and treble, 7-band equalizer, your own presets, A/B comparison with a flat curve.
- **Sonic**: the turntable's built-in soundscapes, with timer and volume.
- **Broadcast**: Auracast™ reception and transmission, Bluetooth output (BT Out), LE Audio.
- **Remote**: the keys of the remote control.
- **Turntable**: model, versions, pairing help, built-in speakers control (custom firmware `00.00.57` or newer), and firmware update.
- **Interface**: collapsible icon-rail sidebar (`F9` on Linux), unified bottom bar with connection status and Connect / Disconnect button, blocking pairing confirmation dialog, system accent color on Windows, and a **Mini mode** with the essentials.
- **App menu** (`☰` on Linux, `⋯` on Windows): language selector and About dialog.
- **`stevie-ctl`**: the same controls from a terminal or a script.

Only the TAV3000 has been tested.

## Firmware updates: read this first

> [!WARNING]
> **Updating the firmware is a sensitive operation. An interruption or error during the transfer could permanently damage the turntable. Do not turn it off or disable Bluetooth while the update is in progress.** This app is not made or approved by Philips, and the official Philips app remains available.

- Looking for an update sends the turntable's Bluetooth address, model and firmware version to a server used by the official app (`prod.tpvdevices.com`). The app does this only when you ask for it.
- If you still install an update, do not turn off the turntable or Bluetooth until it is complete.
- To remove these functions, start the app with the environment variable `STEVIE_FIRMWARE_UPDATE=0`.

Nothing else in Stevie Control uses the Internet.

## Install on Linux

Download the package for your system from the [releases page](https://github.com/ElMajor76/stevie-control/releases), then run in the download folder:

```bash
sudo dnf install ./stevie-control-*.noarch.rpm   # Fedora 40 or later
sudo apt install ./stevie-control_*_all.deb      # Debian 13, Ubuntu 24.04 or later
```

Stevie Control then appears in your applications menu, and `stevie-ctl` works in a terminal. Tested on Fedora 45, Debian 13 and Ubuntu 24.04.

For any distribution with Flatpak, there is also a `.flatpak` file:

```bash
flatpak install --user ./stevie-control-*.flatpak
flatpak run --command=stevie-ctl io.github.philips_stevie.Control status   # the command line
```

It needs the Flathub repository to download the GNOME environment. It does not update by itself.

### Without a package

You need Python 3.11 or later, GTK 4, Libadwaita 1.4 or later, PyGObject, Pycairo and BlueZ. For example:

```bash
sudo dnf install python3-gobject gtk4 libadwaita python3-cairo bluez                       # Fedora
sudo apt install python3-gi python3-gi-cairo gir1.2-gtk-4.0 gir1.2-adw-1 bluez             # Debian, Ubuntu
```

Download the source from the [releases page](https://github.com/ElMajor76/stevie-control/releases), extract it, then run in its folder:

```bash
./philips-stevie      # the app
./stevie-ctl status   # the command line
```

To add the app to your applications menu, run this in the same folder:

```bash
mkdir -p ~/.local/share/applications ~/.local/share/icons/hicolor/512x512/apps
cp assets/io.github.philips_stevie.Control.png ~/.local/share/icons/hicolor/512x512/apps/
sed "s|^Exec=.*|Exec=\"$PWD/philips-stevie\"|" packaging/linux/io.github.philips_stevie.Control.desktop \
  > ~/.local/share/applications/io.github.philips_stevie.Control.desktop
```

## Install on Windows 11

Download `stevie-control-…-windows.zip` from the [releases page](https://github.com/ElMajor76/stevie-control/releases) and extract it. It contains `StevieControl.exe` (the app) and `stevie-ctl.exe` (the command line). There is nothing to install. The programs are not signed, so Windows may show a warning the first time.

To build them yourself, see [CONTRIBUTING.md](CONTRIBUTING.md).

## First connection

1. Turn on the turntable. It goes into standby after 15 minutes without use.
2. Disconnect it from the mobile app: it accepts one controller at a time.
3. Open Stevie Control and connect.
4. If asked, press the **Play/Pause button (▶⏸) on the turntable** to allow the computer. A confirmation dialog stays above the interface and locks controls until confirmed (or until you disconnect).

## Keyboard shortcuts

| Keys | Action |
|------|--------|
| `Ctrl+1` to `Ctrl+6` | Change section |
| `Ctrl+M` | Mini mode / full view |
| `F9` | Collapse / expand sidebar (Linux) |
| `Ctrl+R` | Refresh |
| `↑` or `+`, `↓` or `−` | Volume |
| `M` | Mute |
| `1` to `4` | Source |
| `Space` | Play / pause |

## Command line

```bash
stevie-ctl status                 # current state (add --json for scripts)
stevie-ctl vol +2                 # relative (+N / -N) or absolute (0 to 32)
stevie-ctl mute toggle            # on | off | toggle
stevie-ctl source phono           # phono | bt | audio_in | aura
stevie-ctl eq balanced            # balanced | warm | bright | powerful | clear | custom
stevie-ctl preset list            # your equalizer presets
stevie-ctl preset apply "Rock"
stevie-ctl sonic relax --timer 2 --vol 40
stevie-ctl key power              # a key of the remote control
stevie-ctl speakers status        # status | on | off (custom firmware >= 00.00.57)
stevie-ctl fw-check               # look for a firmware update (see the warning above)
```

Exit codes: `0` confirmed by the turntable, `1` error or no confirmation, `3` standby probably reached but not confirmed, `4` built-in speaker control requires custom firmware `00.00.57` or newer, `130` interrupted with Ctrl+C.

On Linux, `stevie-ctl` and the app can be used at the same time.

## Languages

The app is available in 39 languages and follows the language of your system. You can choose another one from the app menu (`☰` on Linux, `⋯` on Windows). Most translations have not been reviewed by a native speaker: corrections are welcome, see [CONTRIBUTING.md](CONTRIBUTING.md).

## Your data

| | Linux | Windows |
|---|---|---|
| Settings and presets | `~/.config/philips-stevie` | `%APPDATA%\philips-stevie` |
| Other files | `~/.local/share/philips-stevie` | `%LOCALAPPDATA%\philips-stevie` |

These files contain the turntable's Bluetooth address. Remove it before sharing them.

## Documentation

All project documentation is available in English and French:

- **Bluetooth protocol**: [docs/protocol.md](docs/protocol.md) · [Français](docs/protocol.fr.md)
- **Firmware architecture (`0.0.55`)**: [docs/firmware.md](docs/firmware.md) · [Français](docs/firmware.fr.md)
- **Custom firmwares (`V56` & `V57`) and reproducible patcher**: [docs/custom-firmware.md](docs/custom-firmware.md) · [Français](docs/custom-firmware.fr.md)
- **Contributing**: [CONTRIBUTING.md](CONTRIBUTING.md) · [Français](CONTRIBUTING.fr.md)

## License

The code is under the [GNU GPL, version 3 or later](LICENSE).

The app icon and the Auracast™ icon in `assets/` come from the official app and belong to their respective owners. **They are not covered by the GPL license of this project.** See [THIRD-PARTY-NOTICES.md](THIRD-PARTY-NOTICES.md), which also lists the components used and free replacement icons.

Philips is a trademark of Koninklijke Philips N.V. Auracast™ and Bluetooth® are trademarks of Bluetooth SIG, Inc.
