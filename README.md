# pegadev-agent-skills

> **Unofficial community project. Not affiliated with, sponsored by, or endorsed by Pegasystems Inc.** Works with Pega software; it is not a Pega product.

Agent skills and guardrails for Pega developers, plus a small local workspace organizer. All examples use synthetic data only.

pegadev-agent-skills is an independent, local-first collection of small helpers for Pega developers and testers. The first tool is a workspace organizer for AI-generated development artifacts, implemented using the Python 3 standard library with zero external dependencies.

## Workspace Layout
- `tools/pegadev_organizer.py`: Zero-install script entry point (preferred; suppresses bytecode-cache generation and prioritizes `src/`).
- `src/pegadev_organizer/`: Core organizer modules (path validation, exclusive locking, atomic manifest, CLI).
- `tests/test_organizer.py`: Synthetic unit test suite verifying acceptance tests, Windows safety guards, and failure handling.
- `docs/`: Project documentation and guides:
  - `docs/USAGE.md`: CLI usage, commands, agent conventions, and limits.
  - `docs/PROJECT-BRIEF.md`: Purpose, audience, problem statement, and scope boundaries.
  - `docs/WORKSPACE-ORGANIZER-MVP.md`: Organizer MVP specifications and acceptance criteria.
  - `docs/BACKLOG-REFERENCE.md`: Backlog reference and guidelines.
  - `docs/research/35-NEW-IDEAS.md`: Optional catalogue of candidate ideas (reference only).
- `prompts/`: Reference planning and approval prompts (`01-START-HERE.txt`, `02-AFTER-PLAN-APPROVAL.txt`).
- `AGENTS.md`: Project boundaries, agent instructions, and organizer direct-placement conventions.
- `README.md`: pegadev-agent-skills overview and current status.
- `PEGADEV-BOOTSTRAP.txt`: Historical single-file starter bootstrap (preserved untouched; excluded from release).

## Quick Start
Run directly from this workspace without package installation.

### Preferred: Script Entry Point
The script entry point automatically suppresses bytecode cache creation (`sys.dont_write_bytecode = True`) and ensures `src/` takes precedence over `tools/` and existing `PYTHONPATH` entries:
```powershell
# Preview destination with zero filesystem writes
py -3 tools/pegadev_organizer.py preview --category <category> --identity "<identity>" --ext <ext> [--input-file <path> | --text "<text>"]

# Safe exclusive write under .pegadev.lock
py -3 tools/pegadev_organizer.py write   --category <category> --identity "<identity>" --ext <ext> [--input-file <path> | --text "<text>"]
```

### Alternative: Module Route
When invoking via the module route, `src/` must be explicitly on `PYTHONPATH`, and the `-B` flag must be passed to prevent Python from writing `__pycache__` bytecode caches:
```powershell
$env:PYTHONPATH = "src"
py -3 -B -m pegadev_organizer preview --category <category> --identity "<identity>" --ext <ext> [--input-file <path> | --text "<text>"]
py -3 -B -m pegadev_organizer write   --category <category> --identity "<identity>" --ext <ext> [--input-file <path> | --text "<text>"]
```

### Recommendation: Use `--input-file` for JSON and Quoted Payloads
For structured data (JSON, XML) and quoted content, **always prefer `--input-file <path>` over `--text`**. Shell argument handling across Windows PowerShell 5.1, PowerShell 7+, and cmd often strips or alters double quotes before Python receives the argument vector. Passing the payload via an input file preserves exact bytes without shell quoting interference.

## What Antigravity reads
The current Antigravity documentation says a root `AGENTS.md` or `GEMINI.md` is loaded as project instructions. This workspace uses `AGENTS.md` to define strict local boundaries and organizer direct-placement conventions.

## Current state & offline MVP scope
The pegadev-agent-skills workspace organizer MVP v1 is an **offline-only developer helper implemented and tested locally**:
- **Offline MVP Scope**: Local filesystem utility only. Makes no network calls, requires no Pega credentials or login, performs no Pega API calls, and makes no production environment changes.
- **Runtime**: Python 3 standard library only (no external packages or dependencies installed; verified on Windows with Python 3.13.1).
- **CLI Entry Point**: `tools/pegadev_organizer.py`, runnable directly without package installation.
- **Documentation**: See [docs/USAGE.md](docs/USAGE.md) for full usage, options, and synthetic examples.
- **Implemented features**:
  - `preview`: Validates workspace, paths, ancestor links, categories, and collisions with zero filesystem writes.
  - `write`: Revalidates under an exclusive non-stealing lock (`.pegadev.lock`), writes files exclusively (`xb`), updates `<artifact-root>/manifest.json` atomically via same-volume replace, and reports partial writes honestly without deleting created artifacts.
  - **Safety**: Rejects Windows reserved device names, Alternate Data Streams (`:`), trailing spaces/dots, path traversal, links/junctions escaping the root, and case-insensitive collisions.
- **Known limits & boundaries (no production-readiness claims)**:
  - This is an offline MVP helper, not enterprise or production software.
  - All tests use synthetic fixtures; passing local tests do not demonstrate Pega version compatibility or runtime guarantees.
  - No move, delete, or automatic cleanup of existing workspace files in this release.
  - No file overwrite flag.
  - File atomicity relies strictly on local same-volume `os.replace` semantics; cross-volume atomicity is not claimed.
  - Exclusive locks block concurrent writers but are never stolen or removed automatically if held by another process or aborted run.

Documentation checked 19 November 2026:
- https://antigravity.google/docs/rules/
- https://antigravity.google/docs/customization-discovery/

## Trademarks

Pegasystems, Pega, and the Pega logo are trademarks or registered trademarks of Pegasystems Inc. and/or its affiliates. All other trademarks are the property of their respective owners. This project does not use Pega logos or branding.

## License

MIT, see [LICENSE](LICENSE). Copyright (c) 2026 Sridhar Khetavath.
