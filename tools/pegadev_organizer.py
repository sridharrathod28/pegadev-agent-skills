#!/usr/bin/env python3
"""Zero-install workspace CLI entry point for the pegadev-agent-skills workspace organizer.

Run directly from the workspace root without package installation:
    py -3 tools/pegadev_organizer.py preview ...
    py -3 tools/pegadev_organizer.py write ...
"""

from __future__ import annotations

import sys
from pathlib import Path

# Stop Python bytecode-cache creation (__pycache__/*.pyc) before package imports
sys.dont_write_bytecode = True

_REPO_ROOT = Path(__file__).resolve().parent.parent
_SRC_DIR = (_REPO_ROOT / "src").resolve()
_src_str = str(_SRC_DIR)


def _is_same_path(p: str, target: Path) -> bool:
    try:
        return Path(p).resolve() == target
    except Exception:
        return False


# Ensure the workspace src directory takes precedence over tools/ and any existing sys.path entries
# (e.g. if PYTHONPATH already included src, or relative paths were present).
sys.path = [p for p in sys.path if not _is_same_path(p, _SRC_DIR)]
sys.path.insert(0, _src_str)

from pegadev_organizer.cli import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
