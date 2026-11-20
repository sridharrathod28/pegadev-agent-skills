"""Preview and safe explicit write orchestration for the workspace organizer."""

from __future__ import annotations

import hashlib
import os
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable

from .errors import (
    ArtifactWriteError,
    CollisionError,
    PartialWriteError,
    PathSafetyError,
    ValidationError,
)
from .lock import LOCK_FILENAME, ArtifactRootLock
from .manifest import (
    MANIFEST_FILENAME,
    load_manifest,
    new_empty_manifest,
    save_manifest_atomic,
)
from .paths import (
    DEFAULT_ARTIFACT_ROOT,
    MAX_STEM_LENGTH,
    derive_safe_stem,
    ensure_within_root,
    is_link_or_reparse_point,
    resolve_artifact_root,
    resolve_input_file,
    resolve_workspace_root,
    short_identity_hash,
    validate_category,
    validate_extension,
    validate_final_path_length,
    validate_identity,
    validate_no_links_under_root,
)


@dataclass(frozen=True)
class ArtifactRequest:
    workspace_root: str | Path
    category: str
    identity: str
    ext: str
    artifact_root: str = DEFAULT_ARTIFACT_ROOT
    slug: str | None = None
    input_file: str | None = None
    text: str | None = None


@dataclass(frozen=True)
class ResolvedPlan:
    workspace_root: Path
    artifact_root: Path
    artifact_root_rel: str
    category: str
    identity: str
    filename: str
    stem: str
    ext: str
    relative_path: str
    destination_path: Path
    manifest_path: Path
    payload_bytes: bytes
    sha256: str
    size_bytes: int
    input_mode: str
    input_encoding: str | None
    lock_present: bool


def _read_input_bytes(
    workspace_root: Path,
    artifact_root: Path,
    *,
    input_file: str | None,
    text: str | None,
) -> tuple[bytes, str, str | None]:
    """Read input payload strictly.

    - File inputs preserve exact bytes with zero decoding or newline translation.
    - Inline text inputs are explicitly encoded as UTF-8 (no BOM) and do not
      promise reproduction of an original external file's encoding or newlines.
    """
    if (input_file is None and text is None) or (
        input_file is not None and text is not None
    ):
        raise ValidationError(
            "Provide exactly one input source: either --input-file or --text."
        )

    if input_file is not None:
        resolved_input = resolve_input_file(workspace_root, artifact_root, input_file)
        try:
            with open(resolved_input, "rb") as handle:
                data = handle.read()
        except OSError as exc:
            raise ValidationError(
                f"Unable to read input file '{resolved_input}': {exc}"
            ) from exc
        if len(data) == 0:
            raise ValidationError(
                f"Input file '{resolved_input}' is empty (0 bytes); refusing empty artifact."
            )
        return data, "file", None

    assert text is not None
    if len(text) == 0:
        raise ValidationError("Inline --text input must be non-empty.")
    return text.encode("utf-8"), "text-utf8", "utf-8"


def _suggest_alternative_slug(stem: str, identity: str, ext: str) -> str:
    suffix = short_identity_hash(identity)
    max_base = max(1, MAX_STEM_LENGTH - len(suffix) - 1)
    base = stem[:max_base].rstrip("._ ")
    if not base:
        base = "artifact"
    return f"{base}-{suffix}"


def _check_collisions(
    artifact_root: Path,
    category: str,
    filename: str,
    relative_path: str,
    identity: str,
    stem: str,
    ext: str,
    manifest: dict[str, object] | None,
) -> None:
    """Detect exact and Windows case-insensitive collisions on disk and in manifest."""
    category_dir = artifact_root / category
    target_rel_cf = relative_path.casefold()
    target_name_cf = filename.casefold()

    suggested_slug = _suggest_alternative_slug(stem, identity, ext)
    suggested_rel = f"{category}/{suggested_slug}{ext}"

    # 1. Check manifest entries (case-insensitive to match Windows NTFS semantics).
    if manifest is not None:
        entries = manifest.get("entries", [])
        assert isinstance(entries, list)
        for entry in entries:
            assert isinstance(entry, dict)
            existing_rel = str(entry["relative_path"])
            if existing_rel.casefold() == target_rel_cf:
                existing_identity = str(entry["identity"])
                if existing_identity == identity:
                    reason = (
                        f"Destination collision: '{relative_path}' is already recorded "
                        f"in manifest for the same identity '{identity}'."
                    )
                else:
                    reason = (
                        f"Sanitized filename/case collision: identity '{identity}' maps "
                        f"to '{relative_path}', which collides with existing manifest "
                        f"entry '{existing_rel}' (identity: '{existing_identity}'). "
                        f"Distinct identities are never merged."
                    )
                raise CollisionError(
                    f"{reason} No overwrite is performed. Retry with an explicit "
                    f"disambiguated slug, e.g. --slug {suggested_slug} "
                    f"(destination: {suggested_rel}).",
                    details={
                        "target_relative_path": relative_path,
                        "conflicting_relative_path": existing_rel,
                        "conflicting_identity": existing_identity,
                        "suggested_slug": suggested_slug,
                        "suggested_relative_path": suggested_rel,
                    },
                )

    # 2. Check existing directory entries on disk (case-insensitive).
    if os.path.lexists(category_dir):
        if is_link_or_reparse_point(category_dir):
            raise PathSafetyError(
                f"Category directory is a symlink or junction/reparse point: {category_dir}"
            )
        if not category_dir.is_dir():
            raise PathSafetyError(
                f"Category path exists and is not a directory: {category_dir}"
            )
        for child_name in os.listdir(category_dir):
            if child_name.casefold() == target_name_cf:
                existing_rel = f"{category}/{child_name}"
                raise CollisionError(
                    f"Destination collision on disk: '{relative_path}' conflicts with "
                    f"existing file '{existing_rel}' (checked case-insensitively for "
                    f"Windows safety). No overwrite is performed. Retry with an explicit "
                    f"slug, e.g. --slug {suggested_slug} (destination: {suggested_rel}).",
                    details={
                        "target_relative_path": relative_path,
                        "conflicting_relative_path": existing_rel,
                        "suggested_slug": suggested_slug,
                        "suggested_relative_path": suggested_rel,
                    },
                )


def _validate_static_inputs(request: ArtifactRequest) -> ResolvedPlan:
    """Validate workspace, paths, metadata, ancestor links, and input bytes without reading manifest."""
    workspace_root = resolve_workspace_root(request.workspace_root)
    artifact_root, artifact_root_rel = resolve_artifact_root(
        workspace_root, request.artifact_root
    )
    category = validate_category(request.category)
    identity = validate_identity(request.identity)
    ext = validate_extension(request.ext)
    stem = derive_safe_stem(identity, slug_override=request.slug)
    filename = f"{stem}{ext}"

    # Verify full path stays within Windows safe path-length limit.
    destination_path = validate_final_path_length(artifact_root, category, filename)

    # Walk ancestor & target components under workspace_root to reject any links/junctions.
    rel_parts = artifact_root_rel.split("/") + [category, filename]
    validate_no_links_under_root(workspace_root, rel_parts, field_name="destination path")
    ensure_within_root(artifact_root, destination_path, field_name="destination path")

    payload_bytes, input_mode, input_encoding = _read_input_bytes(
        workspace_root,
        artifact_root,
        input_file=request.input_file,
        text=request.text,
    )

    lock_present = False
    if os.path.lexists(artifact_root):
        lock_present = os.path.lexists(artifact_root / LOCK_FILENAME)

    relative_path = f"{category}/{filename}"
    sha256 = hashlib.sha256(payload_bytes).hexdigest()
    return ResolvedPlan(
        workspace_root=workspace_root,
        artifact_root=artifact_root,
        artifact_root_rel=artifact_root_rel,
        category=category,
        identity=identity,
        filename=filename,
        stem=stem,
        ext=ext,
        relative_path=relative_path,
        destination_path=destination_path,
        manifest_path=artifact_root / MANIFEST_FILENAME,
        payload_bytes=payload_bytes,
        sha256=sha256,
        size_bytes=len(payload_bytes),
        input_mode=input_mode,
        input_encoding=input_encoding,
        lock_present=lock_present,
    )


def _validate_and_plan(request: ArtifactRequest) -> tuple[ResolvedPlan, dict[str, object] | None]:
    """Perform complete read-only validation of workspace, paths, metadata, manifest, and collisions."""
    plan = _validate_static_inputs(request)

    manifest: dict[str, object] | None = None
    if os.path.lexists(plan.artifact_root):
        manifest = load_manifest(plan.artifact_root)

    _check_collisions(
        artifact_root=plan.artifact_root,
        category=plan.category,
        filename=plan.filename,
        relative_path=plan.relative_path,
        identity=plan.identity,
        stem=plan.stem,
        ext=plan.ext,
        manifest=manifest,
    )
    return plan, manifest


def preview_artifact(request: ArtifactRequest) -> dict[str, object]:
    """Validate and preview an artifact placement with ZERO filesystem writes."""
    plan, _ = _validate_and_plan(request)
    return {
        "mode": "preview",
        "status": "ok",
        "wrote_files": False,
        "note": "Preview performed no filesystem writes and is not a reservation; write will revalidate everything under an exclusive lock.",
        "workspace_root": str(plan.workspace_root),
        "artifact_root": plan.artifact_root_rel,
        "category": plan.category,
        "identity": plan.identity,
        "relative_path": plan.relative_path,
        "destination_path": str(plan.destination_path),
        "manifest_path": str(plan.manifest_path),
        "size_bytes": plan.size_bytes,
        "sha256": plan.sha256,
        "input_mode": plan.input_mode,
        "input_encoding": plan.input_encoding,
        "lock_present": plan.lock_present,
    }


def write_artifact(
    request: ArtifactRequest,
    *,
    manifest_replace_fn: Callable[[Path, Path], None] | None = None,
    manifest_write_fn: Callable[[int, bytes], int] | None = None,
    artifact_open_fn: Callable[..., int] | None = None,
    artifact_write_fn: Callable[[int, bytes], int] | None = None,
    artifact_flush_fn: Callable[[int], None] | None = None,
    artifact_fsync_fn: Callable[[int], None] | None = None,
) -> dict[str, object]:
    """Validate, acquire exclusive lock, revalidate, write artifact exclusively, and update manifest."""
    # Internal test injection hook (only active when _HANDYMAN_TEST_INJECT_ERROR is set in tests)
    test_inject = os.environ.get("_HANDYMAN_TEST_INJECT_ERROR")
    if test_inject:
        if test_inject == "artifact_open" and artifact_open_fn is None:
            def _injected_open(*_args: object, **_kwargs: object) -> int:
                raise PermissionError("Simulated permission denied on artifact create")
            artifact_open_fn = _injected_open
        elif test_inject == "artifact_write" and artifact_write_fn is None:
            def _injected_write(*_args: object, **_kwargs: object) -> int:
                raise OSError("Simulated write failure during artifact write")
            artifact_write_fn = _injected_write
        elif test_inject == "artifact_flush" and artifact_flush_fn is None:
            def _injected_flush(*_args: object, **_kwargs: object) -> None:
                raise OSError("Simulated flush failure during artifact write")
            artifact_flush_fn = _injected_flush
        elif test_inject == "artifact_fsync" and artifact_fsync_fn is None:
            def _injected_fsync(*_args: object, **_kwargs: object) -> None:
                raise OSError("Simulated fsync failure during artifact write")
            artifact_fsync_fn = _injected_fsync
        elif test_inject == "manifest_replace" and manifest_replace_fn is None:
            def _injected_replace(*_args: object, **_kwargs: object) -> None:
                raise OSError("Simulated manifest atomic replace failure")
            manifest_replace_fn = _injected_replace
        elif test_inject == "manifest_write" and manifest_write_fn is None:
            def _injected_manifest_write(*_args: object, **_kwargs: object) -> int:
                raise OSError("Simulated manifest write failure")
            manifest_write_fn = _injected_manifest_write

    # Pre-flight static validation before creating <artifact-root> so invalid
    # inputs never leave behind an empty artifact root directory.
    pre_plan = _validate_static_inputs(request)

    # Create artifact root directory lazily if needed (ancestor links already verified).
    if not os.path.lexists(pre_plan.artifact_root):
        pre_plan.artifact_root.mkdir(parents=True, exist_ok=True)
    elif is_link_or_reparse_point(pre_plan.artifact_root):
        raise PathSafetyError(
            f"Artifact root is a symlink or junction/reparse point: {pre_plan.artifact_root}"
        )

    with ArtifactRootLock(pre_plan.artifact_root):
        # Revalidate everything under the exclusive lock because preview is not a reservation.
        plan, existing_manifest = _validate_and_plan(request)

        category_dir = plan.artifact_root / plan.category
        if not os.path.lexists(category_dir):
            category_dir.mkdir(parents=False, exist_ok=False)
        elif is_link_or_reparse_point(category_dir):
            raise PathSafetyError(
                f"Category directory is a symlink or junction/reparse point: {category_dir}"
            )

        # Exclusive binary creation (O_CREAT | O_EXCL): never overwrites.
        file_created = False
        fd: int | None = None
        open_flags = (
            os.O_CREAT
            | os.O_EXCL
            | os.O_WRONLY
            | getattr(os, "O_BINARY", 0)
        )
        try:
            open_op = artifact_open_fn if artifact_open_fn is not None else os.open
            fd = open_op(plan.destination_path, open_flags)
            file_created = True
        except FileExistsError as exc:
            suggested_slug = _suggest_alternative_slug(plan.stem, plan.identity, plan.ext)
            raise CollisionError(
                f"Destination file already exists at exclusive create time: '{plan.destination_path}'. "
                f"No overwrite was performed. Retry with --slug {suggested_slug}.",
                details={
                    "target_relative_path": plan.relative_path,
                    "suggested_slug": suggested_slug,
                },
            ) from exc
        except Exception as exc:
            # Error occurred before file creation; must not claim file exists.
            raise ArtifactWriteError(
                f"Failed to create artifact file at '{plan.destination_path}': {exc}",
                affected_path=str(plan.destination_path),
                file_created=False,
                content_incomplete=False,
                manifest_updated=False,
                cause=str(exc),
            ) from exc

        try:
            write_op = artifact_write_fn if artifact_write_fn is not None else os.write
            total_written = 0
            total_len = len(plan.payload_bytes)
            while total_written < total_len:
                chunk = plan.payload_bytes[total_written:]
                written = write_op(fd, chunk)
                if written is None or written <= 0:
                    raise OSError(
                        f"Zero progress writing artifact bytes: wrote {total_written} of {total_len} bytes."
                    )
                total_written += written

            if artifact_flush_fn is not None:
                artifact_flush_fn(fd)

            fsync_op = artifact_fsync_fn if artifact_fsync_fn is not None else os.fsync
            fsync_op(fd)
        except Exception as exc:
            # File WAS created, but writing, flushing, or fsyncing failed.
            # Keep partial artifact for inspection, without silent deletion.
            raise ArtifactWriteError(
                f"Artifact file creation succeeded at '{plan.destination_path}', but writing or "
                f"syncing content failed: {exc}. The file may be incomplete and was retained "
                f"for manual inspection. Manifest was not updated.",
                affected_path=str(plan.destination_path),
                file_created=True,
                content_incomplete=True,
                manifest_updated=False,
                cause=str(exc),
            ) from exc
        finally:
            if fd is not None:
                try:
                    os.close(fd)
                except OSError:
                    pass

        manifest_data = (
            existing_manifest
            if existing_manifest is not None
            else new_empty_manifest(plan.artifact_root_rel)
        )
        entries = manifest_data["entries"]
        assert isinstance(entries, list)
        created_at_utc = datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")
        new_entry = {
            "relative_path": plan.relative_path,
            "category": plan.category,
            "identity": plan.identity,
            "created_at_utc": created_at_utc,
            "sha256": plan.sha256,
            "size_bytes": plan.size_bytes,
            "input_mode": plan.input_mode,
        }
        entries.append(new_entry)

        try:
            manifest_path = save_manifest_atomic(
                plan.artifact_root,
                manifest_data,
                replace_fn=manifest_replace_fn,
                write_fn=manifest_write_fn,
            )
        except Exception as exc:
            # Never silently delete the created artifact; report exact state honestly.
            raise PartialWriteError(
                message=(
                    f"Partial failure: artifact file WAS created at '{plan.destination_path}' "
                    f"(retained for inspection, not deleted), but updating manifest '{plan.manifest_path}' "
                    f"failed: {exc}. Metadata is incomplete; inspect the artifact and manifest manually."
                ),
                created_artifact_path=str(plan.destination_path),
                manifest_path=str(plan.manifest_path),
                file_created=True,
                content_incomplete=False,
                manifest_updated=False,
                cause=str(exc),
            ) from exc

    return {
        "mode": "write",
        "status": "ok",
        "wrote_files": True,
        "workspace_root": str(plan.workspace_root),
        "artifact_root": plan.artifact_root_rel,
        "category": plan.category,
        "identity": plan.identity,
        "relative_path": plan.relative_path,
        "destination_path": str(plan.destination_path),
        "manifest_path": str(manifest_path),
        "created_at_utc": created_at_utc,
        "size_bytes": plan.size_bytes,
        "sha256": plan.sha256,
        "input_mode": plan.input_mode,
        "input_encoding": plan.input_encoding,
    }
