"""Point d'entrée de stevie-ctl.exe."""
import sys

from philips_stevie.win.cli import main

if __name__ == "__main__":
    sys.exit(main())
