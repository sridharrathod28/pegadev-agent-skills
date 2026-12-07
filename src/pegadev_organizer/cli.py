"""Command-line interface for the pegadev-agent-skills workspace organizer."""

from __future__ import annotations

import argparse
import json
import sys
from typing import Sequence

from .errors import OrganizerError
from .organizer import ArtifactRequest, preview_artifact, write_artifact
from .paths import ALLOWED_CATEGORIES, DEFAULT_ARTIFACT_ROOT


def _add_common_arguments(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--workspace-root",
        default=".",
        help="Allowed workspace root directory (default: current directory).",
    )
    parser.add_argument(
        "--artifact-root",
        default=DEFAULT_ARTIFACT_ROOT,
        help=f"Relative artifact root inside workspace (default: {DEFAULT_ARTIFACT_ROOT}).",
    )
    parser.add_argument(
        "--category",
        required=True,
        help=f"Explicit artifact category ({', '.join(ALLOWED_CATEGORIES)}). Never inferred.",
    )
    parser.add_argument(
        "--identity",
        required=True,
        help="Caller-supplied full identity/label preserved verbatim in manifest metadata.",
    )
    parser.add_argument(
        "--ext",
        required=True,
        help="File extension (for example: json, txt, py).",
    )
    parser.add_argument(
        "--slug",
        default=None,
        help="Optional explicit filename stem override for collision disambiguation or shortening.",
    )
    source_group = parser.add_mutually_exclusive_group(required=True)
    source_group.add_argument(
        "--input-file",
        default=None,
        help="Path to an existing input file inside workspace root (exact bytes copied; original is untouched).",
    )
    source_group.add_argument(
        "--text",
        default=None,
        help="Inline text content (explicitly encoded as UTF-8 without BOM).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Emit machine-readable JSON output.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="pegadev_organizer",
        description=(
            "pegadev-agent-skills: local-first workspace organizer for newly generated Pega development artifacts. "
            "No overwrite, move, or delete operations."
        ),
    )
    subparsers = parser.add_subparsers(dest="command", required=True)

    preview_parser = subparsers.add_parser(
        "preview",
        help="Validate and preview destination without making any filesystem writes.",
    )
    _add_common_arguments(preview_parser)

    write_parser = subparsers.add_parser(
        "write",
        help="Revalidate under exclusive lock, write new artifact exclusively, and update manifest.",
    )
    _add_common_arguments(write_parser)

    return parser


def _format_human_ok(result: dict[str, object]) -> str:
    lines = [
        f"Mode:        {result['mode']}",
        f"Status:      {result['status']}",
        f"Destination: {result['destination_path']}",
        f"Relative:    {result['relative_path']}",
        f"Category:    {result['category']}",
        f"Identity:    {result['identity']}",
        f"Input mode:  {result['input_mode']}"
        + (f" ({result['input_encoding']})" if result.get("input_encoding") else ""),
        f"Size bytes:  {result['size_bytes']}",
        f"SHA-256:     {result['sha256']}",
        f"Manifest:    {result['manifest_path']}",
    ]
    if result.get("created_at_utc"):
        lines.append(f"Created UTC: {result['created_at_utc']}")
    if result.get("lock_present"):
        lines.append("Warning:     An exclusive lock file (.pegadev.lock) currently exists in the artifact root.")
    if result.get("note"):
        lines.append(f"Note:        {result['note']}")
    return "\n".join(lines)


def _format_human_error(err: OrganizerError) -> str:
    lines = [f"Error [{err.code}]: {err.message}"]
    if err.details:
        for key, value in err.details.items():
            lines.append(f"  {key}: {value}")
    return "\n".join(lines)


def main(argv: Sequence[str] | None = None) -> int:
    parser = build_parser()
    args = parser.parse_args(argv)

    request = ArtifactRequest(
        workspace_root=args.workspace_root,
        artifact_root=args.artifact_root,
        category=args.category,
        identity=args.identity,
        ext=args.ext,
        slug=args.slug,
        input_file=args.input_file,
        text=args.text,
    )

    try:
        if args.command == "preview":
            result = preview_artifact(request)
        elif args.command == "write":
            result = write_artifact(request)
        else:
            parser.error(f"Unknown command: {args.command}")
            return 2
    except OrganizerError as exc:
        if args.as_json:
            payload = {
                "mode": args.command,
                "status": "error",
                "error_code": exc.code,
                "message": exc.message,
                "details": exc.details,
            }
            print(json.dumps(payload, indent=2, ensure_ascii=False), file=sys.stderr)
        else:
            print(_format_human_error(exc), file=sys.stderr)
        return 1

    if args.as_json:
        print(json.dumps(result, indent=2, ensure_ascii=False))
    else:
        print(_format_human_ok(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
