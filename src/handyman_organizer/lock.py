"""Exclusive filesystem lock for artifact root writes.

Uses O_CREAT | O_EXCL so lock acquisition is atomic on local filesystems.
If a lock file already exists, acquisition fails immediately and NEVER removes
or steals the existing lock.
"""

from __future__ import annotations

import json
import os
from datetime import datetime, timezone
from pathlib import Path
from types import TracebackType

from .errors import LockHeldError, PathSafetyError
from .paths import is_link_or_reparse_point

LOCK_FILENAME = ".handyman.lock"


class ArtifactRootLock:
    """Context manager for an exclusive, non-stealing lock file."""

    def __init__(self, artifact_root: Path) -> None:
        self.artifact_root = artifact_root
        self.lock_path = artifact_root / LOCK_FILENAME
        self._acquired = False

    @property
    def acquired(self) -> bool:
        return self._acquired

    def acquire(self) -> None:
        if os.path.lexists(self.lock_path) and is_link_or_reparse_point(self.lock_path):
            raise PathSafetyError(
                f"Lock path is a symlink or junction/reparse point: {self.lock_path}"
            )

        flags = os.O_CREAT | os.O_EXCL | os.O_WRONLY
        try:
            fd = os.open(self.lock_path, flags)
        except FileExistsError as exc:
            raise LockHeldError(
                f"Write refused: exclusive lock already held at '{self.lock_path}'. "
                f"Another writer may be active, or a previous run exited abnormally. "
                f"This tool never automatically removes an existing lock; inspect and "
                f"remove it manually only after confirming no writer is running.",
                details={"lock_path": str(self.lock_path)},
            ) from exc

        self._acquired = True
        payload = json.dumps(
            {
                "pid": os.getpid(),
                "acquired_at_utc": datetime.now(timezone.utc).strftime(
                    "%Y-%m-%dT%H:%M:%SZ"
                ),
                "note": "Exclusive write lock; never auto-removed by the organizer.",
            },
            indent=2,
        ) + "\n"
        try:
            os.write(fd, payload.encode("utf-8"))
            os.fsync(fd)
        finally:
            os.close(fd)

    def release(self) -> None:
        if not self._acquired:
            return
        try:
            os.unlink(self.lock_path)
        finally:
            self._acquired = False

    def __enter__(self) -> "ArtifactRootLock":
        self.acquire()
        return self

    def __exit__(
        self,
        exc_type: type[BaseException] | None,
        exc_val: BaseException | None,
        exc_tb: TracebackType | None,
    ) -> None:
        self.release()
