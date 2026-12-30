"""Commandes installées par pip : chacune lance l'interface du système utilisé.

Les imports restent dans les fonctions : GTK n'existe pas sous Windows, ni PySide6 ou bleak sous Linux.
"""

from __future__ import annotations

import sys


def app() -> int:
    """Commande ``philips-stevie``."""
    if sys.platform == "win32":
        from .win.app import main
    else:
        from .app import main
    return main()


def ctl() -> int:
    """Commande ``stevie-ctl``."""
    if sys.platform == "win32":
        from .win.cli import main
    else:
        from .cli import main
    return main()
