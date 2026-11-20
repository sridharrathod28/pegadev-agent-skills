"""Typed error hierarchy for the workspace organizer."""

from __future__ import annotations

from dataclasses import dataclass, field


class OrganizerError(Exception):
    """Base error for all organizer validation and runtime refusals."""

    code: str = "ORGANIZER_ERROR"

    def __init__(self, message: str, *, details: dict[str, object] | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.details: dict[str, object] = details or {}


class ValidationError(OrganizerError):
    code = "VALIDATION_ERROR"


class PathSafetyError(OrganizerError):
    code = "PATH_SAFETY_ERROR"


class CollisionError(OrganizerError):
    code = "COLLISION_ERROR"


class LockHeldError(OrganizerError):
    code = "LOCK_HELD"


class ManifestCorruptError(OrganizerError):
    code = "MANIFEST_CORRUPT"


class ArtifactWriteError(OrganizerError):
    """Raised when artifact file creation, write, flush, or fsync fails."""

    code = "ARTIFACT_WRITE_FAILURE"

    def __init__(
        self,
        message: str,
        *,
        affected_path: str,
        file_created: bool,
        content_incomplete: bool,
        manifest_updated: bool = False,
        cause: str = "",
        details: dict[str, object] | None = None,
    ) -> None:
        merged_details = {
            "affected_path": affected_path,
            "file_created": file_created,
            "content_incomplete": content_incomplete,
            "manifest_updated": manifest_updated,
            "cause": cause,
            **(details or {}),
        }
        super().__init__(message, details=merged_details)
        self.affected_path = affected_path
        self.file_created = file_created
        self.content_incomplete = content_incomplete
        self.manifest_updated = manifest_updated
        self.cause = cause


@dataclass(init=False)
class PartialWriteError(OrganizerError):
    """Raised when an artifact file was created and complete, but manifest persistence failed."""

    code = "PARTIAL_WRITE_FAILURE"
    message: str
    affected_path: str
    created_artifact_path: str
    manifest_path: str
    file_created: bool
    content_incomplete: bool
    manifest_updated: bool
    cause: str

    def __init__(
        self,
        message: str,
        *,
        created_artifact_path: str,
        manifest_path: str,
        manifest_updated: bool = False,
        file_created: bool = True,
        content_incomplete: bool = False,
        cause: str = "",
        details: dict[str, object] | None = None,
    ) -> None:
        merged_details = {
            "affected_path": created_artifact_path,
            "created_artifact_path": created_artifact_path,
            "manifest_path": manifest_path,
            "file_created": file_created,
            "content_incomplete": content_incomplete,
            "manifest_updated": manifest_updated,
            "cause": cause,
            **(details or {}),
        }
        super().__init__(message, details=merged_details)
        self.message = message
        self.affected_path = created_artifact_path
        self.created_artifact_path = created_artifact_path
        self.manifest_path = manifest_path
        self.file_created = file_created
        self.content_incomplete = content_incomplete
        self.manifest_updated = manifest_updated
        self.cause = cause
