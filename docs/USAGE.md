# pegadev-agent-skills: Workspace Organizer CLI Usage & Conventions

The pegadev-agent-skills workspace organizer is a local-first helper that routes newly generated AI development artifacts directly into a clean, project-local root (`.pegadev-artifacts/` by default) with full metadata and zero external dependencies.

> **Renamed**: The package (`pegadev_organizer`), script (`tools/pegadev_organizer.py`), default artifact root (`.pegadev-artifacts/`), and lock file (`.pegadev.lock`) were renamed from the old handyman names. Old folders are not read automatically; pass `--artifact-root .handyman-artifacts` explicitly to keep using an old folder.

---

## 1. Zero-Install Windows Command

The organizer runs directly from the workspace root using Python 3's standard library. No `pip install`, virtual environment activation, or third-party packages are required.

### Preferred: Script Entry Point
The script entry point `tools/pegadev_organizer.py` is the recommended route. It automatically suppresses bytecode cache creation (`sys.dont_write_bytecode = True`) and ensures `src/` takes precedence over `tools/` and existing `PYTHONPATH` entries:
```powershell
py -3 tools/pegadev_organizer.py preview --category <category> --identity "<identity>" --ext <ext> [--input-file <path> | --text "<text>"]
py -3 tools/pegadev_organizer.py write   --category <category> --identity "<identity>" --ext <ext> [--input-file <path> | --text "<text>"]
```

### Alternative: Module Route
When invoking via the module route, `src/` must be explicitly added to `PYTHONPATH`, and the `-B` flag must be passed to prevent Python from creating `__pycache__` bytecode caches:
```powershell
$env:PYTHONPATH = "src"
py -3 -B -m pegadev_organizer preview --category <category> --identity "<identity>" --ext <ext> [--input-file <path> | --text "<text>"]
py -3 -B -m pegadev_organizer write   --category <category> --identity "<identity>" --ext <ext> [--input-file <path> | --text "<text>"]
```

All validation failures, collision errors, and lock refusals return **non-zero exit codes** (exit code 1 for organizer errors, exit code 2 for CLI argument errors).

---

## 2. Direct Placement Convention for AI Agents

When generating synthetic rule payloads, before-change snapshots, test fixtures, diagnostic logs, or helper scripts:

1. **Write directly into the organizer**: Direct the coding agent to place newly generated artifacts through the organizer's `write` command rather than generating loose files in the workspace root.
2. **Explicit Category & Identity**:
   - `--category`: Strict allowlist: `payloads`, `scripts`, `snapshots`, `diagnostics`, `tests`. Categories are never guessed from content.
   - `--identity`: Supply a descriptive, verbatim label (e.g., `"Work-Cover-ApplyLoan:CreateApplication/v2"`). Identity is preserved in full in manifest metadata.
3. **No Automatic Cleanup / Move**:
   - If an existing file in the workspace root is copied into the organizer via `--input-file`, the source file is **preserved untouched**.
   - The organizer **does NOT clean up, move, or delete** the original file in this release. Any file migration is a distinct manual or future dry-run action.

---

## 3. Input Handling & Byte Safety

### Recommendation: Use `--input-file` for JSON and Quoted Payloads
For structured data (JSON, XML) and quoted content, **always prefer `--input-file <path>` over `--text`**.
Shell argument parsing across Windows PowerShell 5.1, PowerShell 7+, and cmd handles escape characters, single quotes, and double quotes differently. In particular, PowerShell often strips or alters embedded double quotes in JSON strings before passing the argument vector to Python. Passing the payload via an input file bypasses shell argument parsing entirely and preserves exact binary bytes with zero quoting issues.

- **File input (`--input-file <path>`)**:
  - The input file must exist inside the workspace and outside the artifact root.
  - Exact binary bytes are preserved byte-for-byte. No line-ending translation, BOM alteration, or character decoding is performed.
- **Inline text (`--text "<content>"`)**:
  - Encoded explicitly as UTF-8 without byte order mark (BOM).
  - Suitable for simple, unquoted text strings.
  - It does not promise to reproduce the encoding or newline style of an original external file.
- **Empty input rejection**: Empty files (0 bytes) and empty text strings are rejected with an actionable error.

---

## 4. Preview vs. Write & Lock Safety

- **Preview performs ZERO writes**:
  - `preview` validates all arguments, paths, ancestor links/junctions, and detects collision risks against disk and manifest.
  - It does **not** create directories, files, or manifest entries, and does **not** acquire a lock.
  - **Preview is not a reservation**: Another process or writer can change files between preview and write.
- **Write revalidates under an exclusive lock**:
  - `write` re-runs all validations inside an exclusive lock context (`.pegadev.lock`).
  - Uses `O_CREAT | O_EXCL` for the lock file. If the lock is already held, it **fails immediately with `LOCK_HELD` (exit code 1)** and **never automatically removes an existing lock**.
  - Artifact files are written using exclusive binary creation (`open(..., "xb")`), guaranteeing no existing file is overwritten.
  - Manifest is updated atomically on the same filesystem volume via temporary file + `fsync` + `os.replace`.
  - If artifact file creation succeeds but manifest persistence fails, a `PARTIAL_WRITE_FAILURE` is reported honestly naming the created artifact path; the newly created artifact is **not** silently deleted.

---

## 5. Windows Safety Guards

The organizer validates and defends against Windows-specific filesystem hazards:

- **Case-insensitive collisions**: Checks destinations case-insensitively on both disk and manifest entries. Two identities differing only by case (e.g. `OrderFlow` vs `orderflow`) are detected and refused with alternative `--slug` suggestions.
- **DOS reserved device names**: Rejects `CON`, `PRN`, `AUX`, `NUL`, `COM1`-`COM9`, `LPT1`-`LPT9` (case-insensitive, with or without extensions, with leading/trailing spaces before or after dots like `CON .txt`, and including superscript digit variants `COM¹`-`COM³` / `LPT¹`-`LPT³` which Windows normalizes to device names).
- **Alternate Data Streams (ADS)**: Rejects colons (`:`) in relative paths, extensions, slugs, and input paths.
- **Trailing dots and spaces**: Rejects filenames ending in spaces or dots, which Windows NTFS would otherwise truncate silently.
- **Path-length limits**: Enforces safe length limits on identities, stems (80 characters), extensions, and full resolved paths (240 characters) to avoid Windows `MAX_PATH` errors.
- **Symlinks, Windows junctions, and ancestor traversal**: Rejects absolute destinations, `..` traversal segments, UNC paths, and checks all existing ancestor components down to the target for symlinks and Windows NTFS junctions/reparse points.
- **Overlap protection**: Prevents the artifact root from overlapping protected project roots (`src`, `tests`, `docs`, `prompts`, `tools`, `.git`, `.venv`).

---

## 6. Synthetic Walkthrough Examples

### Example A: Preview an AI-generated payload

```powershell
py -3 tools/pegadev_organizer.py preview `
  --category payloads `
  --identity "Work-Loan-Case:SubmitApplication" `
  --ext json `
  --text '{"rule": "SubmitApplication", "synthetic": true}'
```

**Output:**
```text
Mode:        preview
Status:      ok
Destination: <workspace>/.pegadev-artifacts/payloads/Work-Loan-Case_SubmitApplication.json
Relative:    payloads/Work-Loan-Case_SubmitApplication.json
Category:    payloads
Identity:    Work-Loan-Case:SubmitApplication
Input mode:  text-utf8 (utf-8)
Size bytes:  48
SHA-256:     ...
Manifest:    <workspace>/.pegadev-artifacts/manifest.json
Note:        Preview performed no filesystem writes and is not a reservation; write will revalidate everything under an exclusive lock.
```

### Example B: Explicitly write the artifact

```powershell
py -3 tools/pegadev_organizer.py write `
  --category payloads `
  --identity "Work-Loan-Case:SubmitApplication" `
  --ext json `
  --text '{"rule": "SubmitApplication", "synthetic": true}'
```

**Output:**
```text
Mode:        write
Status:      ok
Destination: <workspace>/.pegadev-artifacts/payloads/Work-Loan-Case_SubmitApplication.json
Relative:    payloads/Work-Loan-Case_SubmitApplication.json
Category:    payloads
Identity:    Work-Loan-Case:SubmitApplication
Input mode:  text-utf8 (utf-8)
Size bytes:  48
SHA-256:     ...
Manifest:    <workspace>/.pegadev-artifacts/manifest.json
Created UTC: 2026-11-19T...
```

### Example C: Overriding slug when identity sanitizes to a conflict

If a collision occurs or an identity needs custom disambiguation:
```powershell
py -3 tools/pegadev_organizer.py write `
  --category payloads `
  --identity "Work-Loan-Case:SubmitApplication" `
  --slug "SubmitApplication-custom-01" `
  --ext json `
  --text '{"rule": "SubmitApplication", "version": 2}'
```

The file will be named `payloads/SubmitApplication-custom-01.json`, while the full verbatim identity `"Work-Loan-Case:SubmitApplication"` is preserved in `manifest.json`.

---

## 7. Remaining Limits & Non-Goals

1. **No Move / Delete / Cleanup**: The organizer only creates new files. It does not delete, move, or rename existing files in the workspace root.
2. **No Overwrite**: Overwriting existing files is strictly disallowed in this release.
3. **No Rule Parsing**: The organizer treats all payloads as passive data. It does not validate Pega rule semantics, XML/JSON correctness, or ruleset hierarchies.
4. **No Cross-Device Atomicity**: Atomic manifest replacement via `os.replace` is guaranteed on same-volume local storage; cross-filesystem or networked drives are not covered.
5. **No Hostile Race-Condition Immunity (TOCTOU)**: Ancestor checks validate the filesystem tree before writing and under the organizer's exclusive lock; the organizer does not defend against a hostile background process concurrently altering directory structures mid-write.
6. **No Pega Runtime Connection**: Operates entirely offline with synthetic data.
