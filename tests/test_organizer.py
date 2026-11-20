"""Synthetic acceptance tests for the Pega_Handyman workspace organizer.

All tests run offline using synthetic fixtures inside isolated workspace-local
temporary directories that are cleaned up after the run. No network calls,
Pega connections, credentials, or external workspaces are used.
"""

from __future__ import annotations

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parent.parent
SRC_DIR = REPO_ROOT / "src"
CLI_ENTRYPOINT = REPO_ROOT / "tools" / "handyman_organizer.py"

if str(SRC_DIR) not in sys.path:
    sys.path.insert(0, str(SRC_DIR))

from handyman_organizer.errors import (  # noqa: E402
    ArtifactWriteError,
    CollisionError,
    LockHeldError,
    ManifestCorruptError,
    PartialWriteError,
    PathSafetyError,
    ValidationError,
)
from handyman_organizer.lock import LOCK_FILENAME, ArtifactRootLock  # noqa: E402
from handyman_organizer.manifest import (  # noqa: E402
    MANIFEST_FILENAME,
    load_manifest,
    save_manifest_atomic,
)
from handyman_organizer.organizer import (  # noqa: E402
    ArtifactRequest,
    preview_artifact,
    write_artifact,
)

_MODULE_TMP_BASE: Path | None = None


def setUpModule() -> None:
    global _MODULE_TMP_BASE
    _MODULE_TMP_BASE = Path(
        tempfile.mkdtemp(prefix=f".handyman-test-tmp-{os.getpid()}-", dir=REPO_ROOT)
    )


def tearDownModule() -> None:
    global _MODULE_TMP_BASE
    if _MODULE_TMP_BASE is not None and _MODULE_TMP_BASE.exists():
        shutil.rmtree(_MODULE_TMP_BASE, ignore_errors=False)
        _MODULE_TMP_BASE = None


def _snapshot_tree(root: Path) -> list[tuple[str, str, bytes | None]]:
    """Return a deterministic snapshot of all dirs/files and bytes under root."""
    items: list[tuple[str, str, bytes | None]] = []
    for current, dirs, files in os.walk(root):
        dirs.sort()
        files.sort()
        rel_dir = Path(current).relative_to(root).as_posix()
        items.append(("D", rel_dir, None))
        for name in files:
            p = Path(current) / name
            rel_file = p.relative_to(root).as_posix()
            items.append(("F", rel_file, p.read_bytes()))
    return items


class OrganizerTestBase(unittest.TestCase):
    def setUp(self) -> None:
        assert _MODULE_TMP_BASE is not None
        self.case_dir = Path(tempfile.mkdtemp(prefix="case-", dir=_MODULE_TMP_BASE))
        self.ws = self.case_dir / "workspace"
        self.ws.mkdir()
        self.outside = self.case_dir / "outside_allowed_workspace"
        self.outside.mkdir()
        self.addCleanup(self._cleanup_case_dir)

    def _cleanup_case_dir(self) -> None:
        if self.case_dir.exists():
            shutil.rmtree(self.case_dir)

    def _create_windows_junction(self, link_path: Path, target_path: Path) -> None:
        if os.name != "nt":
            self.skipTest("Windows NTFS junction test requires Windows.")
        proc = subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            capture_output=True,
            text=True,
            check=False,
        )
        if proc.returncode != 0 or not os.path.lexists(link_path):
            self.skipTest(
                f"Unable to create Windows junction in this environment: {proc.stderr.strip()}"
            )
        # Ensure junction is removed cleanly via rmdir (never deleting target contents).
        self.addCleanup(lambda p=link_path: os.rmdir(p) if os.path.lexists(p) else None)

    def _create_symlink_or_skip(
        self, link_path: Path, target_path: Path, *, target_is_directory: bool
    ) -> None:
        try:
            os.symlink(target_path, link_path, target_is_directory=target_is_directory)
        except (OSError, NotImplementedError) as exc:
            self.skipTest(
                f"Symlink creation not permitted in this environment (skipped honestly): {exc}"
            )
        self.addCleanup(
            lambda p=link_path: (
                os.rmdir(p)
                if os.name == "nt" and target_is_directory and os.path.lexists(p)
                else (os.unlink(p) if os.path.lexists(p) else None)
            )
        )

    def _run_cli(
        self, *args: str, env: dict[str, str] | None = None
    ) -> subprocess.CompletedProcess[str]:
        merged_env = os.environ.copy()
        if env:
            merged_env.update(env)
        return subprocess.run(
            [sys.executable, str(CLI_ENTRYPOINT), *args],
            cwd=REPO_ROOT,
            env=merged_env,
            capture_output=True,
            text=True,
            check=False,
        )


class TestPreviewAndWriteCore(OrganizerTestBase):
    def test_preview_nonexistent_artifact_root_makes_zero_writes(self) -> None:
        src_file = self.ws / "sample.json"
        src_file.write_bytes(b'{"synthetic": true}\r\n')
        before = _snapshot_tree(self.ws)

        result = preview_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity="Synthetic-Case-Payload/v1",
                ext="json",
                input_file="sample.json",
            )
        )

        after = _snapshot_tree(self.ws)
        self.assertEqual(before, after)
        self.assertFalse((self.ws / ".handyman-artifacts").exists())
        self.assertEqual(result["mode"], "preview")
        self.assertFalse(result["wrote_files"])
        self.assertEqual(result["relative_path"], "payloads/Synthetic-Case-Payload_v1.json")
        self.assertIn("not a reservation", str(result["note"]))

    def test_write_preserves_exact_file_bytes_and_leaves_source_untouched(self) -> None:
        # Include UTF-8 BOM, CRLF, LF, binary bytes, and non-ASCII bytes.
        raw_bytes = b"\xef\xbb\xbfLine1\r\nLine2\n\x00\x01\xffCaf\xc3\xa9\r\n"
        src_file = self.ws / "root_clutter_sample.bin"
        src_file.write_bytes(raw_bytes)

        result = write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="snapshots",
                identity="Synthetic-Before-Snapshot-01",
                ext=".bin",
                input_file="root_clutter_sample.bin",
            )
        )

        dest = Path(str(result["destination_path"]))
        self.assertTrue(dest.is_file())
        self.assertEqual(dest.read_bytes(), raw_bytes)
        self.assertEqual(result["sha256"], hashlib.sha256(raw_bytes).hexdigest())
        self.assertEqual(result["size_bytes"], len(raw_bytes))
        self.assertEqual(result["input_mode"], "file")
        self.assertIsNone(result["input_encoding"])

        # Copying an existing root file must NOT delete or modify the original.
        self.assertTrue(src_file.is_file())
        self.assertEqual(src_file.read_bytes(), raw_bytes)

        # Only the used category folder should be created.
        art_root = self.ws / ".handyman-artifacts"
        created_dirs = sorted(p.name for p in art_root.iterdir() if p.is_dir())
        self.assertEqual(created_dirs, ["snapshots"])

        # Manifest recorded accurately and lock was released.
        self.assertFalse((art_root / LOCK_FILENAME).exists())
        manifest = json.loads((art_root / MANIFEST_FILENAME).read_text(encoding="utf-8"))
        self.assertEqual(manifest["schema_version"], "1.0")
        self.assertEqual(len(manifest["entries"]), 1)
        self.assertEqual(
            manifest["entries"][0]["identity"], "Synthetic-Before-Snapshot-01"
        )
        self.assertEqual(manifest["entries"][0]["sha256"], result["sha256"])

    def test_write_inline_text_explicitly_uses_utf8_no_bom(self) -> None:
        text = "Synthetic note: Café 日本語\nLine 2"
        result = write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="diagnostics",
                identity="Diag-UTF8-Check",
                ext="txt",
                text=text,
            )
        )
        dest = Path(str(result["destination_path"]))
        written = dest.read_bytes()
        self.assertEqual(written, text.encode("utf-8"))
        self.assertFalse(written.startswith(b"\xef\xbb\xbf"))
        self.assertEqual(result["input_mode"], "text-utf8")
        self.assertEqual(result["input_encoding"], "utf-8")

    def test_preview_is_not_a_reservation_write_revalidates(self) -> None:
        req = ArtifactRequest(
            workspace_root=self.ws,
            category="scripts",
            identity="HelperScript",
            ext="py",
            text="print('synthetic')\n",
        )
        preview = preview_artifact(req)
        self.assertEqual(preview["status"], "ok")

        # Someone creates the destination file after preview and before write.
        dest = Path(str(preview["destination_path"]))
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(b"# pre-existing content\n")

        with self.assertRaises(CollisionError):
            write_artifact(req)
        self.assertEqual(dest.read_bytes(), b"# pre-existing content\n")


class TestCollisionsAndSanitization(OrganizerTestBase):
    def test_repeat_same_destination_refused_without_modifying_existing(self) -> None:
        req = ArtifactRequest(
            workspace_root=self.ws,
            category="payloads",
            identity="Same-Rule",
            ext="json",
            text='{"version": 1}',
        )
        first = write_artifact(req)
        manifest_path = Path(str(first["manifest_path"]))
        dest_path = Path(str(first["destination_path"]))
        before_file = dest_path.read_bytes()
        before_manifest = manifest_path.read_bytes()

        with self.assertRaises(CollisionError) as ctx:
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="Same-Rule",
                    ext="json",
                    text='{"version": 2}',
                )
            )

        self.assertIn("suggested_slug", ctx.exception.details)
        self.assertEqual(dest_path.read_bytes(), before_file)
        self.assertEqual(manifest_path.read_bytes(), before_manifest)

    def test_two_identities_sanitizing_to_same_filename_detected_not_merged(self) -> None:
        write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity="Order/Flow",
                ext="json",
                text='{"from": "slash"}',
            )
        )

        with self.assertRaises(CollisionError) as ctx:
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="Order:Flow",
                    ext="json",
                    text='{"from": "colon"}',
                )
            )

        suggested_slug = str(ctx.exception.details["suggested_slug"])
        second = write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity="Order:Flow",
                slug=suggested_slug,
                ext="json",
                text='{"from": "colon"}',
            )
        )
        manifest = json.loads(
            Path(str(second["manifest_path"])).read_text(encoding="utf-8")
        )
        identities = [entry["identity"] for entry in manifest["entries"]]
        self.assertEqual(identities, ["Order/Flow", "Order:Flow"])

    def test_windows_case_insensitive_collision_manifest_and_disk(self) -> None:
        write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="tests",
                identity="OrderFlow",
                ext="json",
                text='{"case": "mixed"}',
            )
        )

        # Different casing of same filename must be refused.
        with self.assertRaises(CollisionError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="tests",
                    identity="orderflow",
                    ext="json",
                    text='{"case": "lower"}',
                )
            )
        with self.assertRaises(CollisionError):
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="tests",
                    identity="ORDERFLOW",
                    ext="json",
                    text='{"case": "upper"}',
                )
            )

        # Also catch an untracked file on disk whose name differs only by case.
        untracked = self.ws / ".handyman-artifacts" / "tests" / "UntrackedCase.json"
        untracked.write_bytes(b"{}")
        with self.assertRaises(CollisionError):
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="tests",
                    identity="untrackedcase",
                    ext="json",
                    text='{"new": true}',
                )
            )

    def test_spaces_and_unicode_handled_safely_with_verbatim_identity(self) -> None:
        identity = "Café Order Flow 2026 日本語"
        result = write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity=identity,
                ext="json",
                text='{"unicode": true}',
            )
        )
        self.assertTrue(Path(str(result["destination_path"])).is_file())
        manifest = json.loads(
            Path(str(result["manifest_path"])).read_text(encoding="utf-8")
        )
        self.assertEqual(manifest["entries"][0]["identity"], identity)


class TestValidationAndWindowsPathSafety(OrganizerTestBase):
    def test_unknown_or_missing_category_and_empty_inputs_rejected(self) -> None:
        with self.assertRaises(ValidationError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="Rule-Obj-Activity",
                    identity="Synthetic",
                    ext="json",
                    text="{}",
                )
            )
        with self.assertRaises(ValidationError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="",
                    identity="Synthetic",
                    ext="json",
                    text="{}",
                )
            )
        with self.assertRaises(ValidationError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="Synthetic",
                    ext="json",
                    text="",
                )
            )
        empty_file = self.ws / "empty.json"
        empty_file.write_bytes(b"")
        with self.assertRaises(ValidationError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="Synthetic",
                    ext="json",
                    input_file="empty.json",
                )
            )

    def test_traversal_absolute_unc_and_protected_overlap_rejected(self) -> None:
        bad_roots = [
            "../escape",
            "a/../../escape",
            r"a\..\..\escape",
            "/absolute/root",
            r"C:\Temp\escape",
            r"\\server\share\artifacts",
            "src",
            "SRC/sub",
            "tests",
            "docs",
            "prompts",
            "tools",
        ]
        for bad_root in bad_roots:
            with self.subTest(artifact_root=bad_root):
                with self.assertRaises(PathSafetyError):
                    preview_artifact(
                        ArtifactRequest(
                            workspace_root=self.ws,
                            artifact_root=bad_root,
                            category="payloads",
                            identity="SafeName",
                            ext="json",
                            text="{}",
                        )
                    )

        # Input file escaping workspace or residing inside artifact root must fail.
        outside_file = self.outside / "secret.txt"
        outside_file.write_bytes(b"outside")
        for bad_input in [
            "../outside_allowed_workspace/secret.txt",
            str(outside_file),
            r"\\server\share\file.txt",
        ]:
            with self.subTest(input_file=bad_input):
                with self.assertRaises(PathSafetyError):
                    preview_artifact(
                        ArtifactRequest(
                            workspace_root=self.ws,
                            category="payloads",
                            identity="SafeName",
                            ext="txt",
                            input_file=bad_input,
                        )
                    )

        # Recursive copy from inside artifact root is refused.
        inside_art = self.ws / ".handyman-artifacts" / "payloads" / "existing.json"
        inside_art.parent.mkdir(parents=True)
        inside_art.write_bytes(b"{}")
        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="AnotherName",
                    ext="json",
                    input_file=".handyman-artifacts/payloads/existing.json",
                )
            )

    def test_windows_reserved_names_rejected(self) -> None:
        # Standard DOS device names, trailing space before dot, and superscript numbers
        reserved_cases = [
            "CON",
            "con",
            "NUL",
            "PRN",
            "AUX",
            "COM1",
            "LPT9",
            "CON.payload",
            "CON .txt",
            "CON   .txt",
            "con .json",
            "COM¹",
            "com¹",
            "COM¹ .txt",
            "COM²",
            "COM³",
            "LPT¹",
            "LPT²",
            "LPT³",
            "nul .txt",
            "PRN .txt",
            "AUX .txt",
        ]
        for reserved in reserved_cases:
            with self.subTest(identity=reserved):
                with self.assertRaises(PathSafetyError):
                    preview_artifact(
                        ArtifactRequest(
                            workspace_root=self.ws,
                            category="payloads",
                            identity=reserved,
                            ext="json",
                            text="{}",
                        )
                    )
        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    artifact_root="NUL",
                    category="payloads",
                    identity="Safe",
                    ext="json",
                    text="{}",
                )
            )

    def test_windows_native_behavior_matches_validator(self) -> None:
        """Demonstrate that actual Windows OS rejects creating files with these device names."""
        if os.name != "nt":
            self.skipTest("Native Windows behavior check is specific to Windows OS.")

        native_cases = ["COM¹", "COM²", "COM³", "LPT¹", "LPT²", "LPT³", "COM¹ .txt"]
        for name in native_cases:
            target = self.ws / name
            with self.subTest(native_file=name):
                # On Windows, opening a device name with 'xb' fails with FileNotFoundError (Errno 2)
                with self.assertRaises(OSError):
                    with open(target, "xb") as handle:
                        handle.write(b"data")

    def test_windows_alternate_data_streams_rejected(self) -> None:
        sample = self.ws / "sample.txt"
        sample.write_bytes(b"synthetic")

        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    artifact_root=".handyman-artifacts:hidden",
                    category="payloads",
                    identity="Safe",
                    ext="txt",
                    text="hi",
                )
            )
        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="Safe",
                    ext="txt:ads",
                    text="hi",
                )
            )
        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="Safe",
                    slug="file:stream",
                    ext="txt",
                    text="hi",
                )
            )
        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="Safe",
                    ext="txt",
                    input_file="sample.txt:ads",
                )
            )

    def test_windows_trailing_dots_and_spaces_rejected(self) -> None:
        for bad_identity in ["TrailingDot.", "TrailingDots...", "TrailingSpace ", "Mixed. "]:
            with self.subTest(identity=bad_identity):
                with self.assertRaises(PathSafetyError):
                    preview_artifact(
                        ArtifactRequest(
                            workspace_root=self.ws,
                            category="payloads",
                            identity=bad_identity,
                            ext="json",
                            text="{}",
                        )
                    )
        for bad_root in ["artifacts.", "artifacts ", "dir./sub"]:
            with self.subTest(artifact_root=bad_root):
                with self.assertRaises(PathSafetyError):
                    preview_artifact(
                        ArtifactRequest(
                            workspace_root=self.ws,
                            artifact_root=bad_root,
                            category="payloads",
                            identity="Safe",
                            ext="json",
                            text="{}",
                        )
                    )

    def test_stem_length_and_full_path_length_limits_enforced(self) -> None:
        long_identity = "A" * 100
        with self.assertRaises(ValidationError) as ctx:
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity=long_identity,
                    ext="json",
                    text="{}",
                )
            )
        self.assertIn("--slug", str(ctx.exception))

        # Full path exceeding MAX_SAFE_FULL_PATH_LENGTH (240) must be rejected.
        deep_root = "/".join(["segment1234567890"] * 12)
        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    artifact_root=deep_root,
                    category="payloads",
                    identity="LongEnoughFilenameStem",
                    ext="json",
                    text="{}",
                )
            )


class TestLinksAndJunctions(OrganizerTestBase):
    def test_windows_junction_final_and_ancestor_in_artifact_root_rejected(self) -> None:
        junc_dir = self.ws / "junc_escape"
        self._create_windows_junction(junc_dir, self.outside)

        # Final artifact root is a junction.
        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    artifact_root="junc_escape",
                    category="payloads",
                    identity="Safe",
                    ext="json",
                    text="{}",
                )
            )

        # Ancestor directory of artifact root is a junction.
        with self.assertRaises(PathSafetyError):
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    artifact_root="junc_escape/nested_artifacts",
                    category="payloads",
                    identity="Safe",
                    ext="json",
                    text="{}",
                )
            )
        self.assertEqual(list(self.outside.iterdir()), [])

    def test_windows_junction_in_category_and_input_ancestor_rejected(self) -> None:
        # Category folder as junction pointing outside workspace.
        art_root = self.ws / ".handyman-artifacts"
        art_root.mkdir()
        cat_junc = art_root / "payloads"
        self._create_windows_junction(cat_junc, self.outside)

        with self.assertRaises(PathSafetyError):
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="EscapeAttempt",
                    ext="json",
                    text="{}",
                )
            )
        self.assertEqual(list(self.outside.iterdir()), [])

        # Input file located through an ancestor junction pointing outside workspace.
        (self.outside / "outside_input.json").write_bytes(b'{"outside": true}')
        input_junc = self.ws / "inputs_junc"
        self._create_windows_junction(input_junc, self.outside)

        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    artifact_root="other-artifacts",
                    category="payloads",
                    identity="InputEscape",
                    ext="json",
                    input_file="inputs_junc/outside_input.json",
                )
            )

    def test_symlink_file_and_ancestor_rejected_or_skipped(self) -> None:
        outside_file = self.outside / "linked_secret.txt"
        outside_file.write_bytes(b"outside")
        file_link = self.ws / "input_symlink.txt"
        self._create_symlink_or_skip(file_link, outside_file, target_is_directory=False)

        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="SymlinkInput",
                    ext="txt",
                    input_file="input_symlink.txt",
                )
            )

    def test_genuine_ancestor_symlink_rejected_or_skipped(self) -> None:
        """Verify ancestor symlink directory escaping workspace is rejected where symlinks are permitted."""
        ancestor_symlink = self.ws / "ancestor_symlink_dir"
        self._create_symlink_or_skip(
            ancestor_symlink, self.outside, target_is_directory=True
        )

        with self.assertRaises(PathSafetyError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    artifact_root="ancestor_symlink_dir/artifacts",
                    category="payloads",
                    identity="AncestorSymlinkEscape",
                    ext="json",
                    text="{}",
                )
            )


class TestLocksManifestCorruptionAndPartialFailures(OrganizerTestBase):
    def test_corrupted_manifest_causes_safe_refusal_without_regeneration(self) -> None:
        art_root = self.ws / ".handyman-artifacts"
        art_root.mkdir()
        manifest_path = art_root / MANIFEST_FILENAME
        corrupt_bytes = b"{not valid json"
        manifest_path.write_bytes(corrupt_bytes)

        with self.assertRaises(ManifestCorruptError):
            preview_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="Rule1",
                    ext="json",
                    text="{}",
                )
            )
        with self.assertRaises(ManifestCorruptError):
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="Rule1",
                    ext="json",
                    text="{}",
                )
            )
        self.assertEqual(manifest_path.read_bytes(), corrupt_bytes)
        self.assertFalse((art_root / "payloads").exists())

        # Wrong schema version is also safely refused.
        wrong_schema = b'{"schema_version": "99.0", "artifact_root": ".handyman-artifacts", "entries": []}'
        manifest_path.write_bytes(wrong_schema)
        with self.assertRaises(ManifestCorruptError):
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="Rule1",
                    ext="json",
                    text="{}",
                )
            )
        self.assertEqual(manifest_path.read_bytes(), wrong_schema)

    def test_existing_lock_refuses_write_and_is_never_auto_removed(self) -> None:
        art_root = self.ws / ".handyman-artifacts"
        art_root.mkdir()
        lock_path = art_root / LOCK_FILENAME
        lock_bytes = b'{"pid": 999999, "note": "existing lock"}\n'
        lock_path.write_bytes(lock_bytes)

        # Preview succeeds read-only and warns lock_present=True without touching lock.
        preview = preview_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity="UnderLock",
                ext="json",
                text="{}",
            )
        )
        self.assertTrue(preview["lock_present"])
        self.assertEqual(lock_path.read_bytes(), lock_bytes)

        # Write fails clearly and preserves the existing lock untouched.
        with self.assertRaises(LockHeldError):
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="UnderLock",
                    ext="json",
                    text="{}",
                )
            )
        self.assertTrue(lock_path.exists())
        self.assertEqual(lock_path.read_bytes(), lock_bytes)
        self.assertFalse((art_root / "payloads").exists())

    def test_lock_contention_between_active_writer_and_second_writer(self) -> None:
        art_root = self.ws / ".handyman-artifacts"
        art_root.mkdir()

        # First writer holds the exclusive lock while a second writer (via CLI subprocess) attempts to write.
        with ArtifactRootLock(art_root) as lock:
            self.assertTrue(lock.acquired)
            proc = self._run_cli(
                "write",
                "--workspace-root",
                str(self.ws),
                "--category",
                "payloads",
                "--identity",
                "ConcurrentWriterB",
                "--ext",
                "json",
                "--text",
                '{"writer": "B"}',
                "--json",
            )
            self.assertNotEqual(proc.returncode, 0)
            err_payload = json.loads(proc.stderr)
            self.assertEqual(err_payload["error_code"], "LOCK_HELD")
            self.assertTrue((art_root / LOCK_FILENAME).exists())
            self.assertFalse((art_root / "payloads" / "ConcurrentWriterB.json").exists())

        # Once the first writer releases its own lock, a subsequent write succeeds cleanly.
        self.assertFalse((art_root / LOCK_FILENAME).exists())
        result = write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity="WriterAfterRelease",
                ext="json",
                text='{"writer": "after"}',
            )
        )
        self.assertEqual(result["status"], "ok")

    def test_simulated_manifest_failure_reports_partial_write_and_keeps_existing_data(self) -> None:
        # Create one healthy artifact and manifest first.
        first = write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity="HealthyFirst",
                ext="json",
                text='{"ok": 1}',
            )
        )
        first_artifact = Path(str(first["destination_path"]))
        manifest_path = Path(str(first["manifest_path"]))
        before_first_bytes = first_artifact.read_bytes()
        before_manifest_bytes = manifest_path.read_bytes()

        def failing_replace(_src: Path, _dst: Path) -> None:
            raise OSError("Simulated manifest atomic replace failure")

        with self.assertRaises(PartialWriteError) as ctx:
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="PartialSecond",
                    ext="json",
                    text='{"ok": 2}',
                ),
                manifest_replace_fn=failing_replace,
            )

        err = ctx.exception
        self.assertFalse(err.manifest_updated)
        created_second = Path(err.created_artifact_path)
        # Newly created artifact was NOT silently deleted.
        self.assertTrue(created_second.is_file())
        self.assertEqual(created_second.read_bytes(), b'{"ok": 2}')
        # Existing artifact and previous manifest remain intact.
        self.assertEqual(first_artifact.read_bytes(), before_first_bytes)
        self.assertEqual(manifest_path.read_bytes(), before_manifest_bytes)
        # No stray temp manifest files or lock left behind.
        art_root = self.ws / ".handyman-artifacts"
        self.assertFalse((art_root / LOCK_FILENAME).exists())
        leftover_tmps = [p.name for p in art_root.iterdir() if ".tmp." in p.name]
        self.assertEqual(leftover_tmps, [])

    def test_manifest_repeated_positive_short_writes_succeeds_with_complete_valid_json(self) -> None:
        """Inject repeated positive short writes (e.g. 5 bytes per write) and verify complete valid JSON persisted."""
        art_root = self.ws / ".handyman-artifacts"
        art_root.mkdir()
        manifest_path = art_root / MANIFEST_FILENAME

        sample_manifest = {
            "schema_version": "1.0",
            "artifact_root": ".handyman-artifacts",
            "entries": [
                {
                    "relative_path": "payloads/RuleA.json",
                    "category": "payloads",
                    "identity": "RuleA",
                    "created_at_utc": "2026-11-19T00:00:00Z",
                    "sha256": "a" * 64,
                    "size_bytes": 100,
                    "input_mode": "file",
                },
                {
                    "relative_path": "scripts/HelperB.py",
                    "category": "scripts",
                    "identity": "HelperB",
                    "created_at_utc": "2026-11-19T00:01:00Z",
                    "sha256": "b" * 64,
                    "size_bytes": 200,
                    "input_mode": "text-utf8",
                },
            ],
        }

        write_call_count = 0

        def short_chunk_writer(fd: int, data: bytes) -> int:
            nonlocal write_call_count
            write_call_count += 1
            chunk = data[:5]
            return os.write(fd, chunk)

        saved_path = save_manifest_atomic(
            art_root,
            sample_manifest,
            write_fn=short_chunk_writer,
        )
        self.assertEqual(saved_path, manifest_path)
        self.assertGreater(write_call_count, 10)

        persisted_text = manifest_path.read_text(encoding="utf-8")
        parsed = json.loads(persisted_text)
        self.assertEqual(parsed["schema_version"], "1.0")
        self.assertEqual(len(parsed["entries"]), 2)
        self.assertEqual(parsed["entries"][0]["identity"], "RuleA")
        self.assertEqual(parsed["entries"][1]["identity"], "HelperB")

    def test_manifest_short_write_and_zero_progress_rejected(self) -> None:
        """Verify that zero progress in manifest persistence raises error and leaves existing intact."""
        art_root = self.ws / ".handyman-artifacts"
        art_root.mkdir()
        manifest_path = art_root / MANIFEST_FILENAME
        healthy_manifest = {
            "schema_version": "1.0",
            "artifact_root": ".handyman-artifacts",
            "entries": [
                {
                    "relative_path": "payloads/test.json",
                    "category": "payloads",
                    "identity": "PreExisting",
                    "created_at_utc": "2026-11-19T00:00:00Z",
                    "sha256": "0" * 64,
                    "size_bytes": 10,
                    "input_mode": "file",
                }
            ],
        }
        manifest_path.write_text(json.dumps(healthy_manifest, indent=2), encoding="utf-8")
        before_bytes = manifest_path.read_bytes()

        # Simulate a writer that reports zero bytes written (zero progress)
        def zero_progress_writer(_fd: int, _data: bytes) -> int:
            return 0

        with self.assertRaises(OSError) as ctx:
            save_manifest_atomic(
                art_root,
                healthy_manifest,
                write_fn=zero_progress_writer,
            )
        self.assertIn("Zero progress", str(ctx.exception))
        # Previous manifest must be retained untouched
        self.assertEqual(manifest_path.read_bytes(), before_bytes)
        # Temporary file must be unlinked
        leftover_tmps = [p.name for p in art_root.iterdir() if ".tmp." in p.name]
        self.assertEqual(leftover_tmps, [])

    def test_manifest_prefix_write_failure_retains_previous_manifest(self) -> None:
        """Verify that writing a partial prefix and then failing retains the previous manifest untouched."""
        art_root = self.ws / ".handyman-artifacts"
        art_root.mkdir()
        manifest_path = art_root / MANIFEST_FILENAME
        original_manifest = {
            "schema_version": "1.0",
            "artifact_root": ".handyman-artifacts",
            "entries": [
                {
                    "relative_path": "payloads/Original.json",
                    "category": "payloads",
                    "identity": "Original",
                    "created_at_utc": "2026-11-19T00:00:00Z",
                    "sha256": "1" * 64,
                    "size_bytes": 42,
                    "input_mode": "file",
                }
            ],
        }
        manifest_path.write_text(json.dumps(original_manifest, indent=2), encoding="utf-8")
        before_bytes = manifest_path.read_bytes()

        call_count = 0

        def prefix_then_fail_writer(fd: int, data: bytes) -> int:
            nonlocal call_count
            call_count += 1
            if call_count == 1:
                return os.write(fd, data[:10])
            raise OSError("Simulated disk error after writing prefix")

        with self.assertRaises(OSError):
            save_manifest_atomic(
                art_root,
                {"schema_version": "1.0", "artifact_root": ".handyman-artifacts", "entries": []},
                write_fn=prefix_then_fail_writer,
            )

        self.assertEqual(manifest_path.read_bytes(), before_bytes)
        leftover_tmps = [p.name for p in art_root.iterdir() if ".tmp." in p.name]
        self.assertEqual(leftover_tmps, [])

    def test_manifest_failed_write_retains_previous_manifest(self) -> None:
        """Verify that an I/O error during manifest write retains previous manifest byte-for-byte."""
        art_root = self.ws / ".handyman-artifacts"
        art_root.mkdir()
        manifest_path = art_root / MANIFEST_FILENAME
        healthy_bytes = b'{"schema_version": "1.0", "artifact_root": ".handyman-artifacts", "entries": []}\n'
        manifest_path.write_bytes(healthy_bytes)

        def disk_full_writer(_fd: int, _data: bytes) -> int:
            raise OSError("Disk full")

        with self.assertRaises(OSError):
            save_manifest_atomic(
                art_root,
                {"schema_version": "1.0", "artifact_root": ".handyman-artifacts", "entries": []},
                write_fn=disk_full_writer,
            )

        self.assertEqual(manifest_path.read_bytes(), healthy_bytes)
        leftover_tmps = [p.name for p in art_root.iterdir() if ".tmp." in p.name]
        self.assertEqual(leftover_tmps, [])

    def test_artifact_creation_failure_does_not_claim_file_exists(self) -> None:
        """Failure before creation must raise ArtifactWriteError with file_created=False, lock released, and pre-existing data intact."""
        first = write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity="PreExistingFirst",
                ext="json",
                text='{"pre": 1}',
            )
        )
        first_art_path = Path(str(first["destination_path"]))
        manifest_path = Path(str(first["manifest_path"]))
        first_bytes = first_art_path.read_bytes()
        manifest_bytes = manifest_path.read_bytes()

        def failing_open(_path: Path, _flags: int) -> int:
            raise PermissionError("Simulated permission denied on open")

        with self.assertRaises(ArtifactWriteError) as ctx:
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="PreCreationFail",
                    ext="json",
                    text='{"test": 1}',
                ),
                artifact_open_fn=failing_open,
            )

        err = ctx.exception
        self.assertFalse(err.file_created)
        self.assertFalse(err.content_incomplete)
        self.assertFalse(err.manifest_updated)
        self.assertFalse(Path(err.affected_path).exists())
        self.assertEqual(first_art_path.read_bytes(), first_bytes)
        self.assertEqual(manifest_path.read_bytes(), manifest_bytes)
        art_root = self.ws / ".handyman-artifacts"
        self.assertFalse((art_root / LOCK_FILENAME).exists())

    def test_artifact_write_failure_keeps_partial_artifact_for_inspection(self) -> None:
        """Failure during writing must retain the partial artifact on disk without silent deletion, release lock, and preserve pre-existing data."""
        first = write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity="PreExistingWrite",
                ext="json",
                text='{"pre": "write"}',
            )
        )
        first_art_path = Path(str(first["destination_path"]))
        manifest_path = Path(str(first["manifest_path"]))
        first_bytes = first_art_path.read_bytes()
        manifest_bytes = manifest_path.read_bytes()

        def failing_write(_fd: int, _data: bytes) -> int:
            raise OSError("Simulated write failure mid-stream")

        with self.assertRaises(ArtifactWriteError) as ctx:
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="MidStreamFail",
                    ext="json",
                    text='{"test": "payload"}',
                ),
                artifact_write_fn=failing_write,
            )

        err = ctx.exception
        self.assertTrue(err.file_created)
        self.assertTrue(err.content_incomplete)
        self.assertFalse(err.manifest_updated)
        partial_file = Path(err.affected_path)
        self.assertTrue(partial_file.is_file())
        self.assertEqual(first_art_path.read_bytes(), first_bytes)
        self.assertEqual(manifest_path.read_bytes(), manifest_bytes)
        art_root = self.ws / ".handyman-artifacts"
        self.assertFalse((art_root / LOCK_FILENAME).exists())

    def test_artifact_flush_failure_keeps_partial_artifact_for_inspection(self) -> None:
        """Failure during flush must retain partial artifact, release lock, and preserve pre-existing data."""
        first = write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity="PreExistingFlush",
                ext="json",
                text='{"pre": "flush"}',
            )
        )
        first_art_path = Path(str(first["destination_path"]))
        manifest_path = Path(str(first["manifest_path"]))
        first_bytes = first_art_path.read_bytes()
        manifest_bytes = manifest_path.read_bytes()

        def failing_flush(_fd: int) -> None:
            raise OSError("Simulated flush device error")

        with self.assertRaises(ArtifactWriteError) as ctx:
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="FlushFail",
                    ext="json",
                    text='{"test": "flush"}',
                ),
                artifact_flush_fn=failing_flush,
            )

        err = ctx.exception
        self.assertTrue(err.file_created)
        self.assertTrue(err.content_incomplete)
        self.assertFalse(err.manifest_updated)
        self.assertTrue(Path(err.affected_path).is_file())
        self.assertEqual(first_art_path.read_bytes(), first_bytes)
        self.assertEqual(manifest_path.read_bytes(), manifest_bytes)
        art_root = self.ws / ".handyman-artifacts"
        self.assertFalse((art_root / LOCK_FILENAME).exists())

    def test_artifact_fsync_failure_keeps_partial_artifact_for_inspection(self) -> None:
        """Failure during fsync must retain the partial artifact on disk without silent deletion, release lock, and preserve pre-existing data."""
        first = write_artifact(
            ArtifactRequest(
                workspace_root=self.ws,
                category="payloads",
                identity="PreExistingFsync",
                ext="json",
                text='{"pre": "fsync"}',
            )
        )
        first_art_path = Path(str(first["destination_path"]))
        manifest_path = Path(str(first["manifest_path"]))
        first_bytes = first_art_path.read_bytes()
        manifest_bytes = manifest_path.read_bytes()

        def failing_fsync(_fd: int) -> None:
            raise OSError("Simulated fsync device error")

        with self.assertRaises(ArtifactWriteError) as ctx:
            write_artifact(
                ArtifactRequest(
                    workspace_root=self.ws,
                    category="payloads",
                    identity="FsyncFail",
                    ext="json",
                    text='{"test": "fsync"}',
                ),
                artifact_fsync_fn=failing_fsync,
            )

        err = ctx.exception
        self.assertTrue(err.file_created)
        self.assertTrue(err.content_incomplete)
        self.assertFalse(err.manifest_updated)
        self.assertTrue(Path(err.affected_path).is_file())
        self.assertEqual(first_art_path.read_bytes(), first_bytes)
        self.assertEqual(manifest_path.read_bytes(), manifest_bytes)
        art_root = self.ws / ".handyman-artifacts"
        self.assertFalse((art_root / LOCK_FILENAME).exists())


class TestCliEntryPointWithoutInstallation(OrganizerTestBase):
    def test_cli_preview_write_and_error_exit_codes(self) -> None:
        # 1. Valid preview -> exit 0, zero writes.
        preview_proc = self._run_cli(
            "preview",
            "--workspace-root",
            str(self.ws),
            "--category",
            "scripts",
            "--identity",
            "CLI Demo Script",
            "--ext",
            "py",
            "--text",
            "print('hello synthetic')\n",
            "--json",
        )
        self.assertEqual(preview_proc.returncode, 0, msg=preview_proc.stderr)
        preview_data = json.loads(preview_proc.stdout)
        self.assertEqual(preview_data["mode"], "preview")
        self.assertFalse((self.ws / ".handyman-artifacts").exists())

        # 2. Valid write -> exit 0, creates artifact and manifest.
        write_proc = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "scripts",
            "--identity",
            "CLI Demo Script",
            "--ext",
            "py",
            "--text",
            "print('hello synthetic')\n",
            "--json",
        )
        self.assertEqual(write_proc.returncode, 0, msg=write_proc.stderr)
        write_data = json.loads(write_proc.stdout)
        self.assertTrue(Path(write_data["destination_path"]).is_file())

        # 3. Repeat write (collision) -> non-zero exit code.
        collide_proc = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "scripts",
            "--identity",
            "CLI Demo Script",
            "--ext",
            "py",
            "--text",
            "print('conflict')\n",
        )
        self.assertEqual(collide_proc.returncode, 1)
        self.assertIn("COLLISION_ERROR", collide_proc.stderr)

        # 4. Unknown category -> non-zero exit code.
        bad_cat_proc = self._run_cli(
            "preview",
            "--workspace-root",
            str(self.ws),
            "--category",
            "unknown-cat",
            "--identity",
            "Test",
            "--ext",
            "txt",
            "--text",
            "x",
        )
        self.assertEqual(bad_cat_proc.returncode, 1)
        self.assertIn("VALIDATION_ERROR", bad_cat_proc.stderr)

        # 5. Missing required args -> argparse non-zero exit code (2).
        bad_args_proc = self._run_cli("preview")
        self.assertEqual(bad_args_proc.returncode, 2)

    def test_zero_write_preview_leaves_clean_workspace_identical(self) -> None:
        """Subprocess preview in fresh process leaves a clean workspace byte-for-byte identical.

        Guarantees:
        - No __pycache__ or .pyc bytecode caches created.
        - No .handyman-artifacts or category directories created.
        - No .handyman.lock or manifest.json created.
        """
        clean_ws = self.case_dir / "clean_workspace"
        clean_ws.mkdir()
        input_file = clean_ws / "input.txt"
        input_file.write_bytes(b"synthetic input content\r\n")

        snapshot_before = _snapshot_tree(clean_ws)

        # 1. Script entry point (tools/handyman_organizer.py)
        proc_script = subprocess.run(
            [
                sys.executable,
                str(CLI_ENTRYPOINT),
                "preview",
                "--workspace-root",
                str(clean_ws),
                "--category",
                "payloads",
                "--identity",
                "CleanScriptPreview",
                "--ext",
                "txt",
                "--input-file",
                "input.txt",
            ],
            cwd=REPO_ROOT,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_script.returncode, 0, msg=proc_script.stderr)
        snapshot_after_script = _snapshot_tree(clean_ws)
        self.assertEqual(snapshot_before, snapshot_after_script)

        # Explicit check that no __pycache__ was created inside clean_ws or src
        clean_ws_cache = list(clean_ws.rglob("__pycache__"))
        self.assertEqual(clean_ws_cache, [])

        # 2. Module entry point with -B (python -B -m handyman_organizer)
        env = os.environ.copy()
        env["PYTHONPATH"] = str(SRC_DIR)
        proc_module = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "handyman_organizer",
                "preview",
                "--workspace-root",
                str(clean_ws),
                "--category",
                "payloads",
                "--identity",
                "CleanModulePreview",
                "--ext",
                "txt",
                "--input-file",
                "input.txt",
            ],
            cwd=REPO_ROOT,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_module.returncode, 0, msg=proc_module.stderr)
        snapshot_after_module = _snapshot_tree(clean_ws)
        self.assertEqual(snapshot_before, snapshot_after_module)

    def test_cli_startup_with_and_without_pythonpath(self) -> None:
        """CLI entry point startup succeeds whether PYTHONPATH is unset, set to src, or set to another path."""
        # 1. PYTHONPATH unset
        clean_env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
        proc_help_no_pp = subprocess.run(
            [sys.executable, str(CLI_ENTRYPOINT), "--help"],
            cwd=REPO_ROOT,
            env=clean_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_help_no_pp.returncode, 0)
        self.assertIn("Pega_Handyman", proc_help_no_pp.stdout)

        proc_write_no_pp = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "diagnostics",
            "--identity",
            "DiagnosticNoPP",
            "--ext",
            "txt",
            "--text",
            "ok no pp",
            env=clean_env,
        )
        self.assertEqual(proc_write_no_pp.returncode, 0, msg=proc_write_no_pp.stderr)

        # 2. PYTHONPATH includes src
        pp_env = os.environ.copy()
        pp_env["PYTHONPATH"] = str(SRC_DIR)
        proc_help_with_pp = subprocess.run(
            [sys.executable, str(CLI_ENTRYPOINT), "--help"],
            cwd=REPO_ROOT,
            env=pp_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_help_with_pp.returncode, 0)
        self.assertIn("Pega_Handyman", proc_help_with_pp.stdout)

        proc_write_with_pp = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "diagnostics",
            "--identity",
            "DiagnosticWithPP",
            "--ext",
            "txt",
            "--text",
            "ok with pp",
            env=pp_env,
        )
        self.assertEqual(proc_write_with_pp.returncode, 0, msg=proc_write_with_pp.stderr)

        # 3. Documented module invocation with PYTHONPATH=src and -B
        proc_module_help = subprocess.run(
            [sys.executable, "-B", "-m", "handyman_organizer", "--help"],
            cwd=REPO_ROOT,
            env=pp_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_module_help.returncode, 0)
        self.assertIn("Pega_Handyman", proc_module_help.stdout)

        proc_module_write = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "handyman_organizer",
                "write",
                "--workspace-root",
                str(self.ws),
                "--category",
                "diagnostics",
                "--identity",
                "DiagnosticModuleRoute",
                "--ext",
                "txt",
                "--text",
                "ok module route",
            ],
            cwd=REPO_ROOT,
            env=pp_env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_module_write.returncode, 0, msg=proc_module_write.stderr)

    def test_cli_json_error_handling_modes(self) -> None:
        """Exercise CLI --json for collision, invalid input, corrupt manifest, and artifact I/O/partial write.

        Asserts non-zero exit code, parseable error JSON on stderr, matching error code, and no traceback.
        """
        # 1. Collision
        self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "payloads",
            "--identity",
            "InitialRule",
            "--ext",
            "json",
            "--text",
            '{"init": 1}',
            "--json",
        )
        proc_collision = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "payloads",
            "--identity",
            "InitialRule",
            "--ext",
            "json",
            "--text",
            '{"init": 2}',
            "--json",
        )
        self.assertEqual(proc_collision.returncode, 1)
        self.assertNotIn("Traceback", proc_collision.stderr)
        err_col = json.loads(proc_collision.stderr)
        self.assertEqual(err_col["status"], "error")
        self.assertEqual(err_col["error_code"], "COLLISION_ERROR")
        self.assertIn("suggested_slug", err_col["details"])

        # 2. Invalid input (unknown category)
        proc_invalid = self._run_cli(
            "preview",
            "--workspace-root",
            str(self.ws),
            "--category",
            "invalid_cat",
            "--identity",
            "RuleInvalid",
            "--ext",
            "json",
            "--text",
            "{}",
            "--json",
        )
        self.assertEqual(proc_invalid.returncode, 1)
        self.assertNotIn("Traceback", proc_invalid.stderr)
        err_inv = json.loads(proc_invalid.stderr)
        self.assertEqual(err_inv["status"], "error")
        self.assertEqual(err_inv["error_code"], "VALIDATION_ERROR")

        # 3. Corrupt manifest
        art_root = self.ws / ".handyman-artifacts"
        manifest_path = art_root / MANIFEST_FILENAME
        manifest_path.write_bytes(b"{not valid json")
        proc_corrupt = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "payloads",
            "--identity",
            "CorruptAttempt",
            "--ext",
            "json",
            "--text",
            "{}",
            "--json",
        )
        self.assertEqual(proc_corrupt.returncode, 1)
        self.assertNotIn("Traceback", proc_corrupt.stderr)
        err_corrupt = json.loads(proc_corrupt.stderr)
        self.assertEqual(err_corrupt["status"], "error")
        self.assertEqual(err_corrupt["error_code"], "MANIFEST_CORRUPT")

        # 4. Artifact I/O failure (write failure)
        manifest_path.unlink()  # Remove corrupt manifest so write proceeds to artifact creation
        env_art_write_fail = {"_HANDYMAN_TEST_INJECT_ERROR": "artifact_write"}
        proc_art_fail = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "payloads",
            "--identity",
            "IoFailRule",
            "--ext",
            "json",
            "--text",
            '{"fail": true}',
            "--json",
            env=env_art_write_fail,
        )
        self.assertEqual(proc_art_fail.returncode, 1)
        self.assertNotIn("Traceback", proc_art_fail.stderr)
        err_art = json.loads(proc_art_fail.stderr)
        self.assertEqual(err_art["status"], "error")
        self.assertEqual(err_art["error_code"], "ARTIFACT_WRITE_FAILURE")
        self.assertTrue(err_art["details"]["file_created"])
        self.assertTrue(err_art["details"]["content_incomplete"])
        self.assertFalse(err_art["details"]["manifest_updated"])

        # 5. Partial write failure (manifest update failure)
        env_partial_fail = {"_HANDYMAN_TEST_INJECT_ERROR": "manifest_replace"}
        proc_partial = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "payloads",
            "--identity",
            "PartialFailRule",
            "--ext",
            "json",
            "--text",
            '{"partial": true}',
            "--json",
            env=env_partial_fail,
        )
        self.assertEqual(proc_partial.returncode, 1)
        self.assertNotIn("Traceback", proc_partial.stderr)
        err_part = json.loads(proc_partial.stderr)
        self.assertEqual(err_part["status"], "error")
        self.assertEqual(err_part["error_code"], "PARTIAL_WRITE_FAILURE")
        self.assertTrue(err_part["details"]["file_created"])
        self.assertFalse(err_part["details"]["content_incomplete"])
        self.assertFalse(err_part["details"]["manifest_updated"])

    def test_cli_input_file_binary_and_quoted_json_exact_bytes(self) -> None:
        """Test successful --input-file with binary and quoted JSON fixtures.

        Verifies exact saved bytes, size, and SHA-256 against manifest entries.
        """
        # 1. Binary fixture containing null bytes, high bytes, CRLF, and LF
        binary_data = b"\x00\x01\x02\x7f\x80\xfe\xff\r\n\x00\n\t\x00"
        bin_file = self.ws / "binary_input.bin"
        bin_file.write_bytes(binary_data)
        bin_sha256 = hashlib.sha256(binary_data).hexdigest()

        proc_bin = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "snapshots",
            "--identity",
            "BinaryExactTest",
            "--ext",
            "bin",
            "--input-file",
            "binary_input.bin",
            "--json",
        )
        self.assertEqual(proc_bin.returncode, 0, msg=proc_bin.stderr)
        bin_res = json.loads(proc_bin.stdout)
        dest_bin_path = Path(bin_res["destination_path"])
        self.assertEqual(dest_bin_path.read_bytes(), binary_data)
        self.assertEqual(bin_res["size_bytes"], len(binary_data))
        self.assertEqual(bin_res["sha256"], bin_sha256)
        self.assertEqual(bin_res["input_mode"], "file")

        # 2. Quoted JSON fixture with escaped quotes, newlines, tabs, and unicode
        quoted_json_str = (
            '{\n'
            '  "rule_name": "Synthetic\\"Quoted\\"Name",\n'
            '  "description": "Multi-line description with \\"quotes\\", \\t tabs and symbols: \u2713 \u2605",\n'
            '  "active": true,\n'
            '  "nested": {\n'
            '    "id": "Work-Loan:SubmitApplication",\n'
            '    "version": "01.01.01"\n'
            '  }\n'
            '}\n'
        )
        quoted_json_bytes = quoted_json_str.encode("utf-8")
        json_file = self.ws / "quoted_input.json"
        json_file.write_bytes(quoted_json_bytes)
        json_sha256 = hashlib.sha256(quoted_json_bytes).hexdigest()

        proc_json = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "payloads",
            "--identity",
            "QuotedJsonExactTest",
            "--ext",
            "json",
            "--input-file",
            "quoted_input.json",
            "--json",
        )
        self.assertEqual(proc_json.returncode, 0, msg=proc_json.stderr)
        json_res = json.loads(proc_json.stdout)
        dest_json_path = Path(json_res["destination_path"])
        self.assertEqual(dest_json_path.read_bytes(), quoted_json_bytes)
        self.assertEqual(json_res["size_bytes"], len(quoted_json_bytes))
        self.assertEqual(json_res["sha256"], json_sha256)
        self.assertEqual(json_res["input_mode"], "file")

        # Verify manifest on disk recorded both entries with exact size and SHA-256
        art_root = self.ws / ".handyman-artifacts"
        manifest = load_manifest(art_root)
        self.assertIsNotNone(manifest)
        entries = manifest["entries"]
        bin_entry = next(e for e in entries if e["identity"] == "BinaryExactTest")
        self.assertEqual(bin_entry["size_bytes"], len(binary_data))
        self.assertEqual(bin_entry["sha256"], bin_sha256)
        json_entry = next(e for e in entries if e["identity"] == "QuotedJsonExactTest")
        self.assertEqual(json_entry["size_bytes"], len(quoted_json_bytes))
        self.assertEqual(json_entry["sha256"], json_sha256)

    def test_preview_in_clean_copy_snapshots_entire_tree_unchanged(self) -> None:
        """Test preview in a fresh subprocess using an isolated clean copy containing package, wrapper, and docs.

        Snapshots the entire copied tree before and after; asserts no files or directories are created or changed.
        Tests both the script route and the documented module route.
        """
        isolated_copy = self.case_dir / "isolated_project_copy"
        isolated_copy.mkdir()

        # Copy actual package, wrapper, and docs into the isolated copy
        shutil.copytree(SRC_DIR, isolated_copy / "src", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copytree(REPO_ROOT / "tools", isolated_copy / "tools", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))
        shutil.copytree(REPO_ROOT / "docs", isolated_copy / "docs", ignore=shutil.ignore_patterns("__pycache__", "*.pyc"))

        # Add a synthetic input file for preview
        input_file = isolated_copy / "input_payload.json"
        input_file.write_bytes(b'{"synthetic": "preview_input"}\r\n')

        # Take initial snapshot of the ENTIRE copied tree
        tree_snapshot_before = _snapshot_tree(isolated_copy)

        # 1. Test script route: py -3 isolated/tools/handyman_organizer.py preview ...
        script_path = isolated_copy / "tools" / "handyman_organizer.py"
        proc_script = subprocess.run(
            [
                sys.executable,
                str(script_path),
                "preview",
                "--workspace-root",
                str(isolated_copy),
                "--category",
                "payloads",
                "--identity",
                "IsolatedScriptPreview",
                "--ext",
                "json",
                "--input-file",
                "input_payload.json",
                "--json",
            ],
            cwd=isolated_copy,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_script.returncode, 0, msg=proc_script.stderr)
        tree_snapshot_after_script = _snapshot_tree(isolated_copy)
        self.assertEqual(tree_snapshot_before, tree_snapshot_after_script)

        # 2. Test documented module route: py -3 -B -m handyman_organizer preview ...
        env = os.environ.copy()
        env["PYTHONPATH"] = str(isolated_copy / "src")
        proc_module = subprocess.run(
            [
                sys.executable,
                "-B",
                "-m",
                "handyman_organizer",
                "preview",
                "--workspace-root",
                str(isolated_copy),
                "--category",
                "payloads",
                "--identity",
                "IsolatedModulePreview",
                "--ext",
                "json",
                "--input-file",
                "input_payload.json",
                "--json",
            ],
            cwd=isolated_copy,
            env=env,
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc_module.returncode, 0, msg=proc_module.stderr)
        tree_snapshot_after_module = _snapshot_tree(isolated_copy)
        self.assertEqual(tree_snapshot_before, tree_snapshot_after_module)

    def test_cli_json_artifact_failure_output_structure(self) -> None:
        """Verify that CLI --json outputs structured error with non-zero exit code on failure."""
        # 1. Lock contention error in JSON format
        art_root = self.ws / ".handyman-artifacts"
        art_root.mkdir()
        (art_root / LOCK_FILENAME).write_text("existing lock", encoding="utf-8")

        proc = self._run_cli(
            "write",
            "--workspace-root",
            str(self.ws),
            "--category",
            "payloads",
            "--identity",
            "LockedAttempt",
            "--ext",
            "json",
            "--text",
            "{}",
            "--json",
        )
        self.assertEqual(proc.returncode, 1)
        err = json.loads(proc.stderr)
        self.assertEqual(err["mode"], "write")
        self.assertEqual(err["status"], "error")
        self.assertEqual(err["error_code"], "LOCK_HELD")
        self.assertIn("lock_path", err["details"])


if __name__ == "__main__":
    unittest.main(verbosity=2)
