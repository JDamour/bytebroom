# Changelog

All notable changes to ByteBroom are listed here. The format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and versions follow [Semantic Versioning](https://semver.org/).

## Unreleased

## 0.1.0

First public release.

### Added

- `scan.py`: read-only scanner for project artifacts, global caches, stale downloads and large files, with a JSON report and three safety tiers.
- `clean.py`: delete or quarantine findings by ID, with dry run, restore and purge.
- `install.py`: copy the skill into Claude Code, Codex and Antigravity skills folders.
- `rules.json`: 15 project-artifact rules and 30 known cache locations across Windows, macOS and Linux.
- `tools/package.py`: build `bytebroom.skill` for agents that take an uploaded skill.
- Test suite and CI on Windows, macOS and Linux.
