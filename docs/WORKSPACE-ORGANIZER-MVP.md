# Workspace organizer: proposed MVP

Status: a starting specification for discussion, not a compatibility claim or permission to implement. The first agent response should propose a small slice and identify any adjustment needed.

## User story
As a Pega developer using an AI coding agent, I want newly generated development artifacts placed under one explicit project-local root, so the workspace stays readable and I can review what was produced without changing existing tool layouts.

## Proposed first slice
1. Accept explicit metadata for one planned artifact: category, caller-supplied identity/label, extension and a synthetic sample or caller-provided content source inside the allowed workspace.
2. Preview the destination and any validation errors, with no filesystem writes. Unknown categories do not get guessed from content or a filename prefix.
3. On a separate explicit write request, create a new artifact only inside the chosen root. Create category folders only when needed. Preserve content bytes and record the supplied identity in a small manifest.
4. Refuse collisions and report alternatives. No overwrite flag in the first release.
5. Document how to ask Antigravity to use those destinations for future generated artifacts. This is a manual convention until a supported integration is separately designed and tested.

If the agent recommends a plan-only first milestone before write support, it must label that milestone clearly. Do not call plan-only code a complete organizer.

## Suggested layout, not a standard
Use one owner-approved root, represented here as `<artifact-root>/`. Candidate categories: `payloads/`, `scripts/`, `snapshots/`, `diagnostics/`, `tests/`. Those labels are ordinary workspace categories, not a complete Pega rule taxonomy. No folder is created until used.

Implementation source code, this starter pack and ordinary project documentation stay in their normal project locations. Required test-runner discovery paths, framework config and client-specific instruction files must not be relocated just to fit the organizer.

A candidate manifest records a format version and, for each created file: relative path, explicit category, full supplied identity, creation event/time and content hash. Let the plan justify the minimal fields. Manifest entries must never be treated as commands. Handle reserved filename characters by encoding or using a generated safe ID, preserving the original label in metadata. Two different identities must not map silently to the same file.

## Important limits
- No universal Rule-* type mapping, ruleset/version inference, semantic merge, validation of rule correctness or runtime equivalence.
- No scanning another checkout, reading real rule dumps or borrowing fixtures from work.
- No in-place rule rewrite, bulk migration, automatic deletion, rename or cleanup.
- No automatic before-change backups or claim of reliable rollback. A stored snapshot is not a verified restoration process.
- No Pega deployment, API access, credentials, telemetry or network dependency at runtime.
- No claim to catch every secret. Keep generated artifacts ignored by Git by default; ignoring is not encryption or permission to store sensitive data. If Git is later initialized, verify ignored/untracked state before any commit and explain that ignore rules do not untrack committed files.

The first release helps prevent new clutter. It does not automatically clear existing root files. Any later migration tool needs a separate dry-run, explicitly selected inputs and approval of the concrete moves.

## Filesystem safety requirements
Resolve and validate the chosen workspace and artifact root. Reject absolute destination segments, `..`, path separator tricks and symlinks or junctions that would escape the allowed root. Do not follow arbitrary links during input reads. The root must not overlap the source-code location in a way that creates recursive copies.

Use exclusive creation rather than an existence check followed by overwrite-capable writing. Validate everything possible before writing. If a multi-file operation partially fails, report exactly what was created and whether metadata is complete; never label it successful. Do not silently delete files to hide a failed operation. Document how the chosen platform handles atomic manifest updates and whether crash recovery is supported. Stop at supported local filesystem behavior; do not promise cross-device atomicity.

## Synthetic acceptance tests
- Preview with a nonexistent artifact root creates no folders, files or manifest and leaves the whole fixture tree unchanged.
- A valid explicit write creates only the expected artifact, needed folders and manifest entry; bytes match the synthetic input.
- Repeating the same destination is refused without changing the existing file or metadata.
- Two labels that sanitize to the same filename are detected, not merged; full identities survive in metadata.
- Missing/unknown category is reported without guessing. Empty or invalid input gets an actionable error.
- Absolute paths, `../` traversal and platform-appropriate separators cannot escape the root.
- A link/junction pointing outside the allowed root is refused; unsupported platform tests are marked skipped, not passed.
- Spaces, Unicode and long/reserved names are handled safely or rejected with a clear documented limit.
- An invalid or corrupted manifest causes a safe refusal, not silent regeneration over existing data.
- Simulated write/manifest failure is reported honestly; existing artifacts remain unchanged.
- No tests require a network connection, Pega instance, credentials or employer files.
- Supported operating systems are named based on actual tests. Test output distinguishes expected failures, passes and skips.

## Done means
A documented entry point, a quick synthetic example, preview and write behavior as agreed, tests with captured results, an explanation of limits, and safe local usage instructions. Do not claim it is production-ready, integrated into Antigravity, published, licensed or compatible with untested Pega versions.
