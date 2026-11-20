"""Filesystem path validation, Windows safety guards, and identity sanitization.

Note on concurrency:
    Ancestor link/junction and path checks run against the current local
    filesystem state before writes and inside the organizer's exclusive lock.
    They protect against static symlinks/junctions and accidental collisions,
    not against a hostile concurrent local process mutating directories
    mid-operation (TOCTOU).
"""

from __future__ import annotations

import hashlib
import os
import re
import stat
import unicodedata
from pathlib import Path

from .errors import PathSafetyError, ValidationError

ALLOWED_CATEGORIES: tuple[str, ...] = (
    "payloads",
    "scripts",
    "snapshots",
    "diagnostics",
    "tests",
)

DEFAULT_ARTIFACT_ROOT = ".handyman-artifacts"

# Protected project locations that the artifact root must not overlap.
PROTECTED_TOP_LEVEL_DIRS: frozenset[str] = frozenset(
    {
        "src",
        "tests",
        "docs",
        "prompts",
        "tools",
        ".git",
        ".venv",
        "venv",
        "node_modules",
    }
)

# Windows reserved DOS device names (case-insensitive, with or without extension).
WINDOWS_RESERVED_NAMES: frozenset[str] = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *(f"COM{i}" for i in range(1, 10)),
        *(f"LPT{i}" for i in range(1, 10)),
    }
)

# Characters forbidden in Windows path components.
WINDOWS_INVALID_CHARS: frozenset[str] = frozenset('<>:"/\\|?*')

MAX_IDENTITY_LENGTH = 512
MAX_STEM_LENGTH = 80
MAX_EXT_LENGTH = 16
# Stay safely below Windows classic MAX_PATH (260) to leave room for
# `.manifest.json.tmp.<pid>.<hex>` and `.handyman.lock`.
MAX_SAFE_FULL_PATH_LENGTH = 240

_EXT_PATTERN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,15}$")
_SAFE_STEM_REPLACE = re.compile(r"[^\w.-]+", flags=re.UNICODE)


def _has_control_chars(value: str) -> bool:
    return any(ord(ch) < 32 or ord(ch) == 127 for ch in value)


def is_windows_reserved_name(name: str) -> bool:
    """Return True if a filename/component matches a Windows reserved device name.

    On Windows:
    - Trailing spaces and dots, and any extension from the first dot onward, are
      stripped when resolving DOS device names (e.g., 'CON.txt', 'nul .txt').
    - Spaces preceding the extension/dot (e.g., 'CON .txt', 'con   .json') are also
      stripped by the Win32 subsystem.
    - Superscript digits ('¹', '²', '³') in COM/LPT names (e.g., 'COM¹', 'LPT²')
      are normalized by Windows to digits and treated as device names, causing
      file operations to fail natively.
    """
    stripped = name.rstrip(" .")
    base = stripped.split(".", 1)[0].rstrip(" .").upper()
    base = unicodedata.normalize("NFKD", base)
    return base in WINDOWS_RESERVED_NAMES


_IO_REPARSE_TAG_SYMLINK = getattr(stat, "IO_REPARSE_TAG_SYMLINK", 0xA000000C)
_IO_REPARSE_TAG_MOUNT_POINT = getattr(stat, "IO_REPARSE_TAG_MOUNT_POINT", 0xA0000003)


def is_link_or_reparse_point(path: Path) -> bool:
    """Return True if an existing path is a symlink or Windows junction/mount point."""
    try:
        st = os.lstat(path)
    except FileNotFoundError:
        return False

    if stat.S_ISLNK(st.st_mode):
        return True

    isjunction = getattr(os.path, "isjunction", None)
    if isjunction is not None:
        try:
            if isjunction(path):
                return True
        except OSError:
            return True

    reparse_tag = getattr(st, "st_reparse_tag", 0)
    if reparse_tag in (_IO_REPARSE_TAG_SYMLINK, _IO_REPARSE_TAG_MOUNT_POINT):
        return True

    return False


def validate_path_component(component: str, *, field_name: str) -> None:
    """Validate a single path component against Windows and traversal hazards."""
    if not component:
        raise PathSafetyError(f"{field_name} contains an empty path component.")
    if component in (".", ".."):
        raise PathSafetyError(
            f"{field_name} must not contain traversal segment '{component}'."
        )
    if _has_control_chars(component):
        raise PathSafetyError(
            f"{field_name} contains control characters or NUL bytes."
        )
    if ":" in component:
        raise PathSafetyError(
            f"{field_name} contains ':' which is invalid on Windows and may "
            f"reference an Alternate Data Stream (ADS): '{component}'."
        )
    if any(ch in WINDOWS_INVALID_CHARS for ch in component):
        raise PathSafetyError(
            f"{field_name} contains invalid Windows path characters: '{component}'."
        )
    if component.endswith(" ") or component.endswith("."):
        raise PathSafetyError(
            f"{field_name} component '{component}' ends with a trailing space or dot, "
            f"which is unsafe on Windows."
        )
    if is_windows_reserved_name(component):
        raise PathSafetyError(
            f"{field_name} component '{component}' matches a Windows reserved device name."
        )


def parse_relative_subpath(raw_path: str, *, field_name: str) -> list[str]:
    """Parse and strictly validate a caller-supplied relative path."""
    if not raw_path or not raw_path.strip():
        raise ValidationError(f"{field_name} must be a non-empty relative path.")
    if _has_control_chars(raw_path):
        raise PathSafetyError(f"{field_name} contains control characters or NUL bytes.")

    # Reject UNC paths, rooted paths, or Windows drive-prefixed paths.
    if raw_path.startswith(("/", "\\")):
        raise PathSafetyError(
            f"{field_name} must be relative to the workspace root, not absolute or UNC: '{raw_path}'."
        )
    if ":" in raw_path:
        raise PathSafetyError(
            f"{field_name} must not contain ':' (drive prefix or Alternate Data Stream): '{raw_path}'."
        )

    # Split on both POSIX and Windows separators so separator tricks cannot slip through.
    raw_parts = re.split(r"[/\\]", raw_path)
    # Allow a single trailing slash (e.g., ".handyman-artifacts/") by dropping only
    # one trailing empty segment, while rejecting double slashes like "a//b".
    if raw_parts and raw_parts[-1] == "":
        raw_parts = raw_parts[:-1]
    if not raw_parts:
        raise PathSafetyError(f"{field_name} resolves to an empty relative path.")

    for part in raw_parts:
        validate_path_component(part, field_name=field_name)

    return raw_parts


def resolve_workspace_root(raw_workspace_root: str | Path) -> Path:
    """Validate and resolve the allowed workspace root directory."""
    raw_str = str(raw_workspace_root)
    if not raw_str or not raw_str.strip():
        raise ValidationError("Workspace root must be a non-empty path.")
    if _has_control_chars(raw_str):
        raise PathSafetyError("Workspace root contains control characters or NUL bytes.")

    candidate = Path(raw_str)
    if not candidate.exists():
        raise PathSafetyError(f"Workspace root does not exist: {candidate}")
    if is_link_or_reparse_point(candidate):
        raise PathSafetyError(
            f"Workspace root must not be a symlink or junction: {candidate}"
        )
    if not candidate.is_dir():
        raise PathSafetyError(f"Workspace root is not a directory: {candidate}")

    # Check ancestor links/junctions inside the resolved path only below the OS root
    # by comparing candidate's own absolute path against realpath.
    abs_path = Path(os.path.abspath(candidate))
    _check_existing_ancestors_for_links(abs_path, field_name="workspace root")

    return abs_path


def _check_existing_ancestors_for_links(path: Path, *, field_name: str) -> None:
    """Walk every existing path component from drive/root down to `path`."""
    parts = path.parts
    if not parts:
        return
    current = Path(parts[0])
    for part in parts[1:]:
        current = current / part
        if not os.path.lexists(current):
            break
        if is_link_or_reparse_point(current):
            raise PathSafetyError(
                f"Refused {field_name}: ancestor or target path is a symlink or "
                f"Windows junction/reparse point: {current}"
            )


def ensure_within_root(root: Path, target: Path, *, field_name: str) -> None:
    """Verify via realpath and case-normalized commonpath that target stays within root."""
    real_root = os.path.normcase(os.path.realpath(root))
    real_target = os.path.normcase(os.path.realpath(target))
    try:
        common = os.path.commonpath([real_root, real_target])
    except ValueError as exc:
        raise PathSafetyError(
            f"{field_name} escapes workspace root onto a different drive: {target}"
        ) from exc
    if common != real_root:
        raise PathSafetyError(
            f"{field_name} escapes the allowed root '{root}': '{target}'."
        )


def validate_no_links_under_root(
    root: Path, relative_parts: list[str], *, field_name: str
) -> Path:
    """Walk every component from root down to root/relative_parts and reject links/junctions."""
    if is_link_or_reparse_point(root):
        raise PathSafetyError(
            f"Root path is a symlink or junction/reparse point: {root}"
        )

    current = root
    for part in relative_parts:
        current = current / part
        if os.path.lexists(current):
            if is_link_or_reparse_point(current):
                raise PathSafetyError(
                    f"Refused {field_name}: path component is a symlink or "
                    f"Windows junction/reparse point: {current}"
                )
            ensure_within_root(root, current, field_name=field_name)
        else:
            # Remaining components do not exist yet; ensure constructed path still stays in root.
            break

    final_path = root.joinpath(*relative_parts)
    ensure_within_root(root, final_path, field_name=field_name)
    return final_path


def resolve_artifact_root(workspace_root: Path, raw_artifact_root: str) -> tuple[Path, str]:
    """Validate and resolve `<artifact-root>` inside `workspace_root`."""
    parts = parse_relative_subpath(raw_artifact_root, field_name="artifact root")

    top_level = parts[0].casefold()
    if top_level in PROTECTED_TOP_LEVEL_DIRS:
        raise PathSafetyError(
            f"Artifact root '{raw_artifact_root}' overlaps protected project directory "
            f"'{parts[0]}'. Choose a dedicated folder such as '{DEFAULT_ARTIFACT_ROOT}'."
        )

    artifact_root = validate_no_links_under_root(
        workspace_root, parts, field_name="artifact root"
    )

    if os.path.lexists(artifact_root) and not artifact_root.is_dir():
        raise PathSafetyError(
            f"Artifact root exists and is not a directory: {artifact_root}"
        )

    rel_posix = "/".join(parts)
    return artifact_root, rel_posix


def resolve_input_file(
    workspace_root: Path, artifact_root: Path, raw_input_file: str
) -> Path:
    """Validate and resolve an input file strictly inside `workspace_root`."""
    if not raw_input_file or not raw_input_file.strip():
        raise ValidationError("Input file path must be non-empty.")
    if _has_control_chars(raw_input_file):
        raise PathSafetyError("Input file path contains control characters or NUL bytes.")

    # Reject ADS on any path segment (allowing only a single drive colon at index 1 if absolute).
    raw_candidate = Path(raw_input_file)
    if raw_candidate.is_absolute():
        # Check for UNC or ADS beyond drive letter.
        if raw_input_file.startswith("\\\\") or raw_input_file.startswith("//"):
            raise PathSafetyError(
                f"UNC input paths are not allowed: '{raw_input_file}'."
            )
        drive, tail = os.path.splitdrive(raw_input_file)
        if ":" in tail:
            raise PathSafetyError(
                f"Input file path contains ':' (Alternate Data Stream): '{raw_input_file}'."
            )
        # Validate components inside tail.
        tail_parts = [p for p in re.split(r"[/\\]", tail) if p]
        for part in tail_parts:
            validate_path_component(part, field_name="input file")
        # Convert to path relative to workspace_root after checking containment.
        ensure_within_root(workspace_root, raw_candidate, field_name="input file")
        rel_str = os.path.relpath(
            os.path.abspath(raw_candidate), os.path.abspath(workspace_root)
        )
        parts = parse_relative_subpath(rel_str, field_name="input file")
    else:
        parts = parse_relative_subpath(raw_input_file, field_name="input file")

    resolved = validate_no_links_under_root(
        workspace_root, parts, field_name="input file"
    )

    # Disallow reading an input file from inside the artifact root to avoid recursive copies.
    real_art = os.path.normcase(os.path.realpath(artifact_root))
    real_inp = os.path.normcase(os.path.realpath(resolved))
    try:
        if os.path.commonpath([real_art, real_inp]) == real_art:
            raise PathSafetyError(
                f"Input file must not reside inside artifact root '{artifact_root}': {resolved}"
            )
    except ValueError:
        pass

    if not os.path.lexists(resolved):
        raise ValidationError(f"Input file does not exist: {resolved}")
    if is_link_or_reparse_point(resolved):
        raise PathSafetyError(
            f"Input file must not be a symlink or junction/reparse point: {resolved}"
        )
    if not resolved.is_file():
        raise ValidationError(f"Input path is not a regular file: {resolved}")

    return resolved


def validate_category(category: str) -> str:
    """Require an explicit allowlisted category; never guess."""
    if not category or not category.strip():
        raise ValidationError(
            f"Category is required. Allowed categories: {', '.join(ALLOWED_CATEGORIES)}."
        )
    if category not in ALLOWED_CATEGORIES:
        raise ValidationError(
            f"Unknown category '{category}'. Categories are never inferred; "
            f"choose one of: {', '.join(ALLOWED_CATEGORIES)}."
        )
    return category


def validate_extension(raw_ext: str) -> str:
    """Validate and normalize extension (returns leading-dot form like '.json')."""
    if not raw_ext or not raw_ext.strip():
        raise ValidationError("File extension (--ext) is required.")
    if _has_control_chars(raw_ext):
        raise PathSafetyError("Extension contains control characters or NUL bytes.")
    if ":" in raw_ext:
        raise PathSafetyError(
            f"Extension must not contain ':' (Alternate Data Stream): '{raw_ext}'."
        )
    if "/" in raw_ext or "\\" in raw_ext:
        raise PathSafetyError(f"Extension must not contain path separators: '{raw_ext}'.")

    trimmed = raw_ext[1:] if raw_ext.startswith(".") else raw_ext
    if not trimmed:
        raise ValidationError("File extension cannot be empty or '.' alone.")
    if ".." in trimmed or trimmed.endswith(".") or trimmed.endswith(" "):
        raise PathSafetyError(
            f"Extension '{raw_ext}' contains invalid dots or trailing spaces."
        )
    if len(trimmed) > MAX_EXT_LENGTH or not _EXT_PATTERN.match(trimmed):
        raise ValidationError(
            f"Invalid extension '{raw_ext}'. Use 1-{MAX_EXT_LENGTH} ASCII letters, "
            f"digits, '.', '_' or '-' (starting with a letter or digit)."
        )
    if is_windows_reserved_name(trimmed):
        raise PathSafetyError(
            f"Extension '{raw_ext}' matches a Windows reserved device name."
        )
    return f".{trimmed}"


def validate_identity(identity: str) -> str:
    """Validate caller-supplied identity/label without mutating its stored value."""
    if identity is None or not identity.strip():
        raise ValidationError("Caller-supplied --identity must be non-empty.")
    if _has_control_chars(identity):
        raise ValidationError(
            "Identity must not contain ASCII control characters or NUL bytes."
        )
    if len(identity) > MAX_IDENTITY_LENGTH:
        raise ValidationError(
            f"Identity length ({len(identity)}) exceeds documented limit of "
            f"{MAX_IDENTITY_LENGTH} characters."
        )
    return identity


def short_identity_hash(identity: str) -> str:
    """Deterministic 8-hex-character suffix for suggesting disambiguated slugs."""
    return hashlib.sha256(identity.encode("utf-8")).hexdigest()[:8]


def derive_safe_stem(identity: str, *, slug_override: str | None = None) -> str:
    """Derive and strictly validate a safe filename stem.

    Preserves Unicode word characters while mapping unsafe filename characters
    and whitespace to '_'. Enforces Windows reserved-name, trailing dot/space,
    ADS, and max-length rules.
    """
    if slug_override is not None:
        raw = unicodedata.normalize("NFC", slug_override)
        if not raw or not raw.strip():
            raise ValidationError("--slug must be non-empty when provided.")
        validate_path_component(raw, field_name="slug")
        if len(raw) > MAX_STEM_LENGTH:
            raise ValidationError(
                f"Slug length ({len(raw)}) exceeds documented limit of {MAX_STEM_LENGTH} characters."
            )
        return raw

    normalized = unicodedata.normalize("NFC", identity)

    # Reject explicit trailing dots or spaces in the raw identity so Windows
    # silent truncation cannot mask an unsafe label.
    if normalized.endswith(".") or normalized.endswith(" "):
        raise PathSafetyError(
            f"Identity '{identity}' ends with a trailing dot or space, which is unsafe "
            f"on Windows filenames. Remove trailing dots/spaces or supply an explicit --slug."
        )

    if is_windows_reserved_name(normalized):
        raise PathSafetyError(
            f"Identity '{identity}' matches a Windows reserved device name. "
            f"Supply an explicit safe --slug or rename the identity."
        )

    # Replace runs of whitespace and unsafe filesystem characters with '_'.
    stem = _SAFE_STEM_REPLACE.sub("_", normalized)
    # Avoid leading/trailing underscores only if entire stem becomes empty;
    # keep internal punctuation intact while stripping leading dots that look hidden/relative.
    stem = stem.lstrip(".")
    if not stem or not stem.strip("_"):
        raise ValidationError(
            f"Identity '{identity}' has no filename-safe characters; supply an explicit --slug."
        )
    if stem.endswith(".") or stem.endswith(" "):
        raise PathSafetyError(
            f"Sanitized filename stem '{stem}' ends with a trailing dot or space. "
            f"Supply an explicit --slug."
        )
    if len(stem) > MAX_STEM_LENGTH:
        suggested = f"{stem[:MAX_STEM_LENGTH - 9].rstrip('._ ')}_{short_identity_hash(identity)}"
        raise ValidationError(
            f"Sanitized filename stem length ({len(stem)}) exceeds documented limit of "
            f"{MAX_STEM_LENGTH} characters. Supply an explicit shorter --slug "
            f"(for example: --slug {suggested}); your full identity will still be preserved in manifest metadata."
        )

    validate_path_component(stem, field_name="derived filename stem")
    return stem


def validate_final_path_length(
    artifact_root: Path, category: str, filename: str
) -> Path:
    """Ensure the full target path stays safely within the Windows path-length limit."""
    validate_path_component(filename, field_name="target filename")
    full_path = artifact_root / category / filename
    full_str = str(full_path)
    if len(full_str) > MAX_SAFE_FULL_PATH_LENGTH:
        raise PathSafetyError(
            f"Resolved path length ({len(full_str)}) exceeds safe Windows limit "
            f"({MAX_SAFE_FULL_PATH_LENGTH} characters): {full_str}"
        )
    return full_path
