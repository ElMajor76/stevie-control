# Third-party components and artwork

The code, documentation and translations of Stevie Control are licensed under the GNU GPL, version 3 or later (see [LICENSE](LICENSE)). This page lists what that license does **not** cover, and the components the app uses.

## Icons and trademarks not covered by the GPL

| File | Origin |
|------|--------|
| `assets/io.github.philips_stevie.Control.png` | Icon of the official Philips mobile app |
| `assets/auracast-symbolic.svg` | Redrawn from the Auracast™ icon of the same app; the Auracast™ logo belongs to Bluetooth SIG |

These images belong to their respective owners. They are used here so that people can recognise the app and its functions. They are **not** covered by the GPL license of this project, and this project does not claim to have been given permission to use them and cannot give that permission to anyone else. If you redistribute or modify Stevie Control, decide for yourself whether you may use them. Freely licensed replacements are in [`docs/alternative-icons/`](docs/alternative-icons/README.md).

Philips is a trademark of Koninklijke Philips N.V. Auracast™ and Bluetooth® are trademarks of Bluetooth SIG, Inc. These and other names belong to their owners and are used only to say what the app works with. Stevie Control is not made, approved or supported by any of them.

## Components included in the Windows programs

The source archive contains none of these components. `StevieControl.exe` and `stevie-ctl.exe` are built with PyInstaller, which copies them into the file. `stevie-ctl.exe` does not contain the interface components (marked UI).

Versions and licenses were read from the package metadata of the build environment. This page is a summary, not legal advice; the license supplied with each component is the reference.

| Component | Version | License | Source |
|-----------|---------|---------|--------|
| Python, with OpenSSL 3.0.16, zlib, Expat, libffi and others | 3.12.10 | PSF-2.0 and the licenses listed in its `LICENSE.txt` | https://www.python.org/downloads/source/ |
| PySide6, Shiboken6 and Qt (UI) | 6.12.1 | LGPL-3.0-only, GPL-2.0-only or GPL-3.0-only | https://download.qt.io/official_releases/QtForPython/ and https://download.qt.io/official_releases/qt/ |
| PySide6-Fluent-Widgets (UI) | 1.11.3 | GPL-3.0 | https://github.com/zhiyiYo/PyQt-Fluent-Widgets |
| PySideSix-Frameless-Window (UI) | 0.8.2 | LGPL-3.0 | https://github.com/zhiyiYo/PyQt-Frameless-Window |
| darkdetect (UI) | 0.8.0 | BSD-3-Clause | https://github.com/albertosottile/darkdetect |
| pywin32 (UI) | 312 | PSF, with other notices in the package | https://github.com/mhammond/pywin32 |
| bleak | 3.1.0 | MIT | https://github.com/hbldh/bleak |
| truststore | 0.10.5 | MIT | https://github.com/sethmlarson/truststore |
| PyWinRT (`winrt-runtime` and `winrt-Windows.*`) | 4.2.1 / 10.0.28000.3231 | MIT | https://github.com/pywinrt/pywinrt |
| typing_extensions (if included by the build) | 4.16.0 | PSF-2.0 | https://github.com/python/typing_extensions |
| PyInstaller start-up program | 6.22.3 | GPL-2.0-or-later with an exception for the programs it builds | https://github.com/pyinstaller/pyinstaller |
| Microsoft Visual C++ runtime | supplied with Python and Qt | Microsoft redistributable terms, not open source | none |

Qt also contains third-party code (image formats, FreeType, HarfBuzz and others), listed at https://doc.qt.io/qt-6/licenses-used-in-qt.html.

## Used on Linux, supplied by the distribution

Python, GTK 4, Libadwaita, PyGObject, Pycairo and BlueZ (reached through D-Bus). They are not redistributed with Stevie Control.

## Used only to build

PyInstaller, pyinstaller-hooks-contrib, Pillow, setuptools and GNU gettext.

## When you distribute the Windows programs

PySide6-Fluent-Widgets is under GPL-3.0, so the code of `StevieControl.exe` as a whole is distributed under the terms of the GPL version 3. With each published `.exe`:

1. Provide `LICENSE`, this file, and the `THIRD-PARTY-LICENSES.txt` file produced by `python scripts/collect_licenses.py` in the build environment. It contains the copyright notices and license texts that the MIT, BSD, PSF and other licenses require. It covers the whole build environment, so it also lists tools that are not in the programs, such as Pillow.
2. Offer the complete corresponding source in the same place: the Stevie Control source archive of the same version (made by `scripts/make_release.py`), which includes the build scripts, and the source of the bundled GPL and LGPL components in the versions listed above. The GPL accepts a clear link to another server, but whoever publishes the `.exe` must make sure the source stays available there; keeping copies of the archives is safer.
3. Add no restriction to the rights given by these licenses.

For the programs published on the [releases page](https://github.com/ElMajor76/stevie-control/releases), the source of Qt (qtbase, qtsvg, qtimageformats), PySide6, PySide6-Fluent-Widgets and PySideSix-Frameless-Window is in `stevie-control-…-windows-third-party-sources.tar`, next to them.

If you build with other versions, update the table.

### Points that are not settled

- **Artwork**: the images listed at the top are copied into the `.exe`. The GPL does not cover them, and we have no answer on whether combining them with GPL code in one file is acceptable to every copyright holder.
- **PySide6-Fluent-Widgets**: its package and its `LICENSE` file say GPL-3.0, but its description also says "Non-commercial usage is licensed under GPLv3" and asks commercial users to buy a license. The GPL itself has no such limit. Ask its author before any commercial use.
- **Microsoft Visual C++ runtime**: it is not open source, and PyInstaller puts it inside the `.exe`. Whether the "System Libraries" exception of the GPL covers a runtime shipped inside the program is debated.
- **OpenSSL 3** is under Apache-2.0, which the Free Software Foundation considers compatible with GPL version 3, but not with version 2.
