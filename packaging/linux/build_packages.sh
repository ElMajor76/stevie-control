#!/usr/bin/env bash
# Fabrique les paquets Linux dans dist/ : .rpm (Fedora), .deb (Debian, Ubuntu) et .flatpak.
# Podman est nécessaire : le .rpm et le .deb sont construits dans des conteneurs, sans rien installer ici.
set -euo pipefail
ROOT="$(cd "$(dirname "$(readlink -f "${BASH_SOURCE[0]}")")/../.." && pwd)"
VERSION="$(sed -n 's/^version = "\(.*\)"$/\1/p' "$ROOT/pyproject.toml")"
ID=io.github.philips_stevie.Control
GNOME=51
# Traductions : les .mo doivent correspondre aux .po, et tout texte doit être traduit.
python3 "$ROOT/scripts/i18n.py" compile
python3 "$ROOT/scripts/i18n.py" check

WORK="$(mktemp -d)"
trap 'rm -rf "$WORK"' EXIT
STAGE="$WORK/stage"
SHARE="$STAGE/usr/share"
APP="$SHARE/philips-stevie"
DOC="$SHARE/doc/stevie-control"

# Même disposition que les sources (src/ et assets/ côte à côte), sans l'interface Windows.
mkdir -p "$STAGE/usr/bin" "$APP/src" "$APP/assets" "$DOC" "$ROOT/dist"
(cd "$ROOT/src" && find philips_stevie \( -name '*.py' -o -name '*.mo' \) -not -path 'philips_stevie/win/*' \
  -exec cp --parents {} "$APP/src/" \;)
cp "$ROOT"/assets/auracast-symbolic.svg "$ROOT/assets/$ID.png" "$APP/assets/"
for pair in philips-stevie:app stevie-ctl:cli; do
  cat > "$STAGE/usr/bin/${pair%%:*}" <<EOF
#!/bin/sh
export PYTHONPATH="/usr/share/philips-stevie/src\${PYTHONPATH:+:\$PYTHONPATH}"
exec /usr/bin/python3 -m philips_stevie.${pair##*:} "\$@"
EOF
done
install -Dm644 "$ROOT/packaging/linux/$ID.desktop" "$SHARE/applications/$ID.desktop"
install -Dm644 "$ROOT/packaging/linux/$ID.metainfo.xml" "$SHARE/metainfo/$ID.metainfo.xml"
install -Dm644 "$ROOT/assets/$ID.png" "$SHARE/icons/hicolor/512x512/apps/$ID.png"
cp "$ROOT/LICENSE" "$ROOT/THIRD-PARTY-NOTICES.md" "$ROOT/README.md" "$DOC/"
find "$STAGE" -type d -exec chmod 755 {} +
find "$STAGE" -type f -exec chmod 644 {} +
chmod 755 "$STAGE"/usr/bin/*

cp "$ROOT/packaging/linux/stevie-control.spec" "$WORK/"
mkdir -p "$WORK/debian" "$WORK/out"
cat > "$WORK/debian/control" <<EOF
Package: stevie-control
Version: $VERSION
Section: sound
Priority: optional
Architecture: all
Maintainer: Stevie Control contributors <109105025+ElMajor76@users.noreply.github.com>
Homepage: https://github.com/ElMajor76/stevie-control
Depends: python3 (>= 3.11), python3-gi, python3-gi-cairo, gir1.2-gtk-4.0, gir1.2-adw-1 (>= 1.4), bluez, hicolor-icon-theme
Description: Unofficial app for the Philips TAV3000 turntable
 Stevie Control controls the Philips TAV3000 "The Stevie" turntable over
 Bluetooth Low Energy. It includes the stevie-ctl command line.
 .
 This is an independent project. It is not made, approved or supported by
 Philips or TP Vision.
EOF

# Flatpak : l'application n'a que du Python, l'environnement GNOME suffit sans SDK.
if command -v flatpak >/dev/null && flatpak info org.gnome.Platform//$GNOME >/dev/null 2>&1; then
  FP="$WORK/flatpak"
  flatpak build-init "$FP" "$ID" org.gnome.Platform org.gnome.Platform "$GNOME"
  cp -r "$STAGE/usr/bin" "$STAGE/usr/share" "$FP/files/"
  sed -i 's#/usr/share/philips-stevie#/app/share/philips-stevie#' "$FP"/files/bin/*
  flatpak build-finish "$FP" --command=philips-stevie --share=ipc --share=network --socket=wayland \
    --socket=fallback-x11 --device=dri --system-talk-name=org.bluez >/dev/null
  flatpak build-export --no-update-summary "$WORK/repo" "$FP" stable >/dev/null
  flatpak build-bundle --runtime-repo=https://dl.flathub.org/repo/flathub.flatpakrepo \
    "$WORK/repo" "$WORK/out/stevie-control-$VERSION-$(flatpak --default-arch).flatpak" "$ID" stable
else
  echo "Flatpak non fabriqué : il faut flatpak et org.gnome.Platform//$GNOME." >&2
fi

podman run --rm -v "$WORK:/work:z" registry.fedoraproject.org/fedora:45 bash -euc "
  dnf -q -y install rpm-build >/dev/null 2>&1
  rpmbuild -bb --define 'ver $VERSION' --define 'stage /work/stage' --define '_rpmdir /work/out' \
    --define '_build_name_fmt %%{NAME}-%%{VERSION}.%%{ARCH}.rpm' --define '_buildhost localhost' /work/stevie-control.spec >/tmp/log 2>&1 || { cat /tmp/log; exit 1; }"
podman run --rm -v "$WORK:/work:z" docker.io/library/debian:13 bash -euc "
  cp -a /work/stage /tmp/pkg && cp -a /work/debian /tmp/pkg/DEBIAN && chmod 755 /tmp/pkg/DEBIAN
  dpkg-deb --root-owner-group --build /tmp/pkg /work/out/stevie-control_${VERSION}_all.deb >/dev/null"
cp "$WORK"/out/* "$ROOT/dist/"
ls -sh "$WORK/out"
