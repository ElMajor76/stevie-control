# Appelé par build_packages.sh, qui fournit « ver » et « stage » (arborescence déjà prête).
Name:           stevie-control
Version:        %{ver}
Release:        1
Summary:        Unofficial app for the Philips TAV3000 turntable
License:        GPL-3.0-or-later AND LicenseRef-Third-Party-Artwork
URL:            https://github.com/ElMajor76/stevie-control
BuildArch:      noarch
AutoReqProv:    no
Requires:       python3 >= 3.11
Requires:       python3-gobject
Requires:       python3-cairo
Requires:       gtk4
Requires:       libadwaita >= 1.4
Requires:       bluez
Requires:       hicolor-icon-theme

%description
Stevie Control controls the Philips TAV3000 "The Stevie" turntable over
Bluetooth Low Energy. It includes the stevie-ctl command line.
This is an independent project. It is not made, approved or supported by
Philips or TP Vision.

%install
cp -a %{stage}/. %{buildroot}/

%files
/usr/bin/philips-stevie
/usr/bin/stevie-ctl
/usr/share/philips-stevie
/usr/share/applications/io.github.philips_stevie.Control.desktop
/usr/share/metainfo/io.github.philips_stevie.Control.metainfo.xml
/usr/share/icons/hicolor/512x512/apps/io.github.philips_stevie.Control.png
%license /usr/share/doc/stevie-control/LICENSE
%doc /usr/share/doc/stevie-control/THIRD-PARTY-NOTICES.md
%doc /usr/share/doc/stevie-control/README.md
