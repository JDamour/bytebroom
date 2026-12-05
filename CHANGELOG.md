# Changelog

All notable changes to ByteBroom are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

### Added

- `scan.py --list-drives`: show every mounted drive with its label, kind and free space without scanning.
- `scan.py --all-drives`: walk every fixed drive; `--include-removable` adds removable and external drives. Network and optical drives are never added automatically.
- The report lists every detected drive in `disks` (with `kind`, `label` and `scanned`), tags each finding with its `drive`, and adds `by_drive` totals per tier. The console summary names fixed drives that were not scanned.
- Git worktrees: a linked worktree idle for `--worktree-days` (default 30) is reported as one finding with its repository, branch and number of uncommitted files. Clean ones are `likely`, dirty, uninspectable and orphaned ones are `review`. `--no-worktrees` turns this off.
- `clean.py` removes worktrees with `git worktree remove` (never forced), so git refuses dirty or locked worktrees and the branch is kept.
- The skill now checks all drives first and scans all fixed drives when the user asks about storage in general.

### Changed

- Overlapping `--roots` are merged, so a folder is no longer reported twice.
- `clean.py` can remove a single file at the top of a non-system Windows drive (`D:\old.iso`). Folders there and anything at the top of the system drive are still refused.

### Fixed

- `clean.py` measured freed space on `/` only on macOS and Linux, and mishandled UNC paths on Windows; it now measures the volume each item lives on.

## 0.1.0

First public release.

### Added

- `scan.py`: read-only scanner for project artifacts, global caches, stale downloads and large files, with a JSON report and three safety tiers.
- `clean.py`: delete or quarantine findings by ID, with dry run, restore and purge.
- `install.py`: copy the skill into Claude Code, Codex and Antigravity skills folders.
- `rules.json`: 15 project-artifact rules and 30 known cache locations across Windows, macOS and Linux.
- `tools/package.py`: build `bytebroom.skill` for agents that take an uploaded skill.
- Test suite and CI on Windows, macOS and Linux.
