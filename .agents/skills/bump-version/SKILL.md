---
name: bump-version
description: >-
  Bumps Pixem version metadata and writes user-facing CHANGELOG.md release
  notes in Simplified Technical English (ASD-STE100). Use when the user asks to
  bump the version or prepare a release (for example, /bump-version v0.4.0).
  Don't use for git commits or tags unless explicitly requested.
---

# Bump Version Skill

## 1. Verify the New Version

Check that the user provided a valid semantic version (strip any leading `v`
for code constants, such as `v0.4.0` -> `0.4.0`). If the user omitted the
version, ask for clarification first.

## 2. Update Version Metadata

Update the version string (without a leading `v`, such as `"0.4.0"`) in both
files:

- `src/about_dialog.py`:
  - Update `DEFAULT_VERSION`.
- `pixem.spec`:
  - Update the fallback return string in `_read_default_version()` so it
    matches `DEFAULT_VERSION`.

`src/main.py` (`--version` and `app.setApplicationVersion`) and `pixem.spec`
(macOS bundle `version` and `CFBundleShortVersionString`) read `DEFAULT_VERSION`
from `src/about_dialog.py` automatically.

## 3. Review Recent Changes

List all commits since the previous release tag:

```bash
git log $(git describe --tags --abbrev=0)..HEAD --format='=== %h %s ===%n%b'
```

Group the changes by user impact rather than one bullet per commit. Omit fixes
for bugs introduced in the same unreleased cycle.

## 4. Update CHANGELOG.md (User-Facing "What" + ASD-STE100)

Insert `## [vx.y.z] - YYYY-MM-DD` (with a leading `v` and the current date)
above the previous release header in `CHANGELOG.md`. Group entries under
`### Added`, `### Changed`, `### Fixed`, `### Performance`, or
`### Documentation`.

Apply the `asd-ste100` skill (when available) and enforce both rules below:

1. **Focus on "What", Not "How"**: `CHANGELOG.md` serves users of Pixem, not
   maintainers who read `git log`. State user-visible capabilities, supported
   embroidery or image formats, UI behavior, keyboard shortcuts, MCP tools, and
   fixed symptoms. Omit internal Python class or helper names, module paths, Qt
   signal names, and implementation mechanics.
2. **Use ASD-STE100 Simplified Technical English**:
   - Start entries with active imperative verbs (`Support`, `Add`, `Update`,
     `Fix`, `Keep`).
   - Keep sentences short (`<= 20` words for actions, `<= 25` words for
     descriptions), with one main idea per sentence.
   - Use simple tenses only. Avoid `-ing` participles, passive voice, phrasal
     verbs (`fall back`, `spin up`), prose semicolons, and filler adjectives
     (`comprehensive`, `seamless`, `robust`).

### Example

- **Avoid ("how" + internal symbols)**:
  `Add _compute_covered_colors and optimize_partition_route_requested Signal in
  MainWindow and McpBridge to call PathFinder.optimize_route.`
- **Prefer ("what" + ASD-STE100)**:
  `Add the pixem_optimize_partition_route MCP tool so AI agents optimize
  partition stitch routes with undo support.`

## 5. Check Documentation and Run Tests

- `docs/changelog.md` includes `../CHANGELOG.md` automatically, so do not
  duplicate release notes there.
- Check `README.md` if major user-visible features, dependencies, or CLI/MCP
  workflows changed since the previous release.
- Run `make tests` (and `make docs-build` if `docs/venv` exists) to confirm
  tests and documentation build cleanly.

## 6. Verify and Notify User

Verify that no stale previous version string remains in `src/about_dialog.py`
or `pixem.spec`. Summarize the updated files, and do not commit or create a git
tag (pushing a `v*` tag triggers `.github/workflows/release.yml`) unless asked.
