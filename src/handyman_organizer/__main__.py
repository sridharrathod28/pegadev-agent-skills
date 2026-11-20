"""Module entry point for `python -m handyman_organizer` (when src/ is on sys.path)."""

import sys

# Stop bytecode cache creation for subsequent module imports
sys.dont_write_bytecode = True

from .cli import main

if __name__ == "__main__":
    raise SystemExit(main())
