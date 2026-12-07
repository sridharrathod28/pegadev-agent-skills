"""Strict manifest loading, validation, and same-volume atomic persistence."""

from __future__ import annotations

import json
import os
import secrets
from pathlib import Path
from typing import Callable

from .errors import ManifestCorruptError, PathSafetyError
from .paths import ALLOWED_CATEGORIES, is_link_or_reparse_point

MANIFEST_FILENAME = "manifest.json"
MANIFEST_SCHEMA_VERSION = "1.0"
VALID_INPUT_MODES = frozenset({"file", "text-utf8"})


def _is_hex_sha256(value: object) -> bool:
    if not isinstance(value, str) or len(value) != 64:
        return False
    return all(ch in "0123456789abcdefABCDEF" for ch in value)


def validate_manifest_data(data: object, manifest_path: Path) -> dict[str, object]:
    """Validate loaded manifest structure strictly; refuse corrupted data."""
    if not isinstance(data, dict):
        raise ManifestCorruptError(
            f"Manifest '{manifest_path}' is corrupted: top-level JSON value must be an object."
        )

    schema_version = data.get("schema_version")
    if schema_version != MANIFEST_SCHEMA_VERSION:
        raise ManifestCorruptError(
            f"Manifest '{manifest_path}' has unsupported or missing schema_version "
            f"'{schema_version}' (expected '{MANIFEST_SCHEMA_VERSION}')."
        )

    artifact_root = data.get("artifact_root")
    if not isinstance(artifact_root, str) or not artifact_root.strip():
        raise ManifestCorruptError(
            f"Manifest '{manifest_path}' is corrupted: 'artifact_root' must be a non-empty string."
        )

    entries = data.get("entries")
    if not isinstance(entries, list):
        raise ManifestCorruptError(
            f"Manifest '{manifest_path}' is corrupted: 'entries' must be a list."
        )

    for idx, entry in enumerate(entries):
        if not isinstance(entry, dict):
            raise ManifestCorruptError(
                f"Manifest '{manifest_path}' entry #{idx} is corrupted: expected an object."
            )
        rel_path = entry.get("relative_path")
        category = entry.get("category")
        identity = entry.get("identity")
        created_at = entry.get("created_at_utc")
        sha256 = entry.get("sha256")
        size_bytes = entry.get("size_bytes")
        input_mode = entry.get("input_mode")

        if not isinstance(rel_path, str) or not rel_path.strip():
            raise ManifestCorruptError(
                f"Manifest '{manifest_path}' entry #{idx} has invalid 'relative_path'."
            )
        if not isinstance(category, str) or category not in ALLOWED_CATEGORIES:
            raise ManifestCorruptError(
                f"Manifest '{manifest_path}' entry #{idx} has invalid 'category': '{category}'."
            )
        if not isinstance(identity, str) or not identity.strip():
            raise ManifestCorruptError(
                f"Manifest '{manifest_path}' entry #{idx} has invalid 'identity'."
            )
        if not isinstance(created_at, str) or not created_at.strip():
            raise ManifestCorruptError(
                f"Manifest '{manifest_path}' entry #{idx} has invalid 'created_at_utc'."
            )
        if not _is_hex_sha256(sha256):
            raise ManifestCorruptError(
                f"Manifest '{manifest_path}' entry #{idx} has invalid 'sha256'."
            )
        if isinstance(size_bytes, bool) or not isinstance(size_bytes, int) or size_bytes < 0:
            raise ManifestCorruptError(
                f"Manifest '{manifest_path}' entry #{idx} has invalid 'size_bytes'."
            )
        if not isinstance(input_mode, str) or input_mode not in VALID_INPUT_MODES:
            raise ManifestCorruptError(
                f"Manifest '{manifest_path}' entry #{idx} has invalid 'input_mode': '{input_mode}'."
            )

    return data


def load_manifest(artifact_root: Path) -> dict[str, object] | None:
    """Read and validate `<artifact-root>/manifest.json` if it exists (read-only)."""
    manifest_path = artifact_root / MANIFEST_FILENAME
    if not os.path.lexists(manifest_path):
        return None

    if is_link_or_reparse_point(manifest_path):
        raise PathSafetyError(
            f"Manifest path is a symlink or junction/reparse point: {manifest_path}"
        )
    if not manifest_path.is_file():
        raise ManifestCorruptError(
            f"Manifest path exists and is not a regular file: {manifest_path}"
        )

    try:
        raw_text = manifest_path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as exc:
        raise ManifestCorruptError(
            f"Unable to read manifest '{manifest_path}' as UTF-8: {exc}"
        ) from exc

    try:
        parsed = json.loads(raw_text)
    except json.JSONDecodeError as exc:
        raise ManifestCorruptError(
            f"Manifest '{manifest_path}' contains invalid JSON: {exc}"
        ) from exc

    return validate_manifest_data(parsed, manifest_path)


def new_empty_manifest(artifact_root_rel: str) -> dict[str, object]:
    return {
        "schema_version": MANIFEST_SCHEMA_VERSION,
        "artifact_root": artifact_root_rel,
        "entries": [],
    }


def _write_all_bytes(
    fd: int,
    data: bytes,
    *,
    write_fn: Callable[[int, bytes], int] = os.write,
) -> None:
    """Write every byte to fd before returning, treating zero progress or short write as error."""
    total_written = 0
    total_len = len(data)
    while total_written < total_len:
        chunk = data[total_written:]
        written = write_fn(fd, chunk)
        if written is None or written <= 0:
            raise OSError(
                f"Zero progress writing manifest to temporary file: wrote {total_written} of {total_len} bytes."
            )
        total_written += written


def save_manifest_atomic(
    artifact_root: Path,
    manifest_data: dict[str, object],
    *,
    replace_fn: Callable[[Path, Path], None] | None = None,
    write_fn: Callable[[int, bytes], int] | None = None,
) -> Path:
    """Persist manifest via same-directory exclusive temp file + fsync + os.replace.

    Atomicity relies on same-volume local filesystem `os.replace()` semantics;
    cross-device atomicity is not claimed.
    """
    manifest_path = artifact_root / MANIFEST_FILENAME
    if os.path.lexists(manifest_path) and is_link_or_reparse_point(manifest_path):
        raise PathSafetyError(
            f"Manifest path is a symlink or junction/reparse point: {manifest_path}"
        )

    validate_manifest_data(manifest_data, manifest_path)
    serialized = (
        json.dumps(manifest_data, indent=2, ensure_ascii=False) + "\n"
    ).encode("utf-8")

    tmp_name = f".{MANIFEST_FILENAME}.tmp.{os.getpid()}.{secrets.token_hex(6)}"
    tmp_path = artifact_root / tmp_name

    writer = write_fn if write_fn is not None else os.write
    fd = os.open(tmp_path, os.O_CREAT | os.O_EXCL | os.O_WRONLY)
    try:
        try:
            _write_all_bytes(fd, serialized, write_fn=writer)
            os.fsync(fd)
        finally:
            os.close(fd)

        replacer = replace_fn if replace_fn is not None else os.replace
        replacer(tmp_path, manifest_path)
    except BaseException:
        # Remove only our incomplete temporary file; never delete the real
        # manifest or any created artifact.
        try:
            if os.path.lexists(tmp_path):
                os.unlink(tmp_path)
        except OSError:
            pass
        raise

    return manifest_path
