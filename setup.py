"""Fichiers hors du paquet Python ; tout le reste est dans pyproject.toml, qui ne connaît pas le système utilisé."""
import sys

from setuptools import setup

ID = "io.github.philips_stevie.Control"
data_files = [("share/philips-stevie/assets", ["assets/auracast-symbolic.svg", f"assets/{ID}.png"])]
if sys.platform != "win32":  # menu des applications des bureaux Linux
    data_files += [
        ("share/applications", [f"packaging/linux/{ID}.desktop"]),
        ("share/metainfo", [f"packaging/linux/{ID}.metainfo.xml"]),
        ("share/icons/hicolor/512x512/apps", [f"assets/{ID}.png"]),
    ]

setup(data_files=data_files)
