# ByteBroom

[![tests](https://github.com/JDamour/bytebroom/actions/workflows/tests.yml/badge.svg)](https://github.com/JDamour/bytebroom/actions/workflows/tests.yml)
[![License: MIT](https://img.shields.io/badge/license-MIT-blue.svg)](LICENSE)
![Python 3.8+](https://img.shields.io/badge/python-3.8%2B-blue.svg)

An [Agent Skill](https://agentskills.io) that lets your AI coding agent find and **safely** reclaim wasted disk space: developer caches, build junk, stale downloads and very large files.

Ask your agent *"my C drive is almost full, what can I delete?"* and it will scan read-only, explain every finding, and remove only what you approve.

- **Read-only scan.** Nothing is touched until you pick items by ID from a report you have seen.
- **Three safety tiers.** `safe` (regenerates by itself), `likely` (recoverable with effort), `review` (your own data).
- **Undo.** Anything that is not a pure cache goes to a quarantine folder first and can be restored.
- **Guardrails in code, not in the prompt.** The cleaner refuses system folders, the home folder, drive roots, `.git` folders, symlinks and anything that was not in the scan report.
- **No dependencies.** Python 3.8+ standard library. Windows, macOS and Linux.
- **Works with any agent** that reads the open `SKILL.md` format: Claude Code, Claude apps, OpenAI Codex, Google Antigravity, Cursor, Gemini CLI and others.

## What it finds

| Kind | Examples |
| --- | --- |
| Project dependencies and build output | `node_modules`, Unity `Library`/`Temp`, Unreal `Intermediate`, Rust `target`, .NET `bin`/`obj`, Gradle/CMake `build`, `.next`, `dist`, Composer `vendor`, CocoaPods `Pods`, Python venvs and `__pycache__` |
| Global package caches | npm, pnpm, Yarn, pip, uv, conda, NuGet, Gradle, Maven, Cargo, Go modules, Composer |
| Tooling downloads | Playwright and Puppeteer browsers, Android system images and virtual devices, Xcode DerivedData, Unity Asset Store downloads and old Editor installs |
| Local AI models | Hugging Face hub, Ollama, LM Studio, PyTorch hub |
| Everything else | Old items in Downloads, single very large files, temp folders, crash dumps, VS Code caches, Docker data |

A folder is only reported when its marker files are beside it (`node_modules` next to a `package.json`, `Library` next to `Assets` and `ProjectSettings`), so a folder that just happens to be called `build` or `Library` is left alone.

## Install

Clone straight into your agent's skills folder:

```bash
git clone https://github.com/JDamour/bytebroom ~/.claude/skills/bytebroom     # Claude Code
git clone https://github.com/JDamour/bytebroom ~/.agents/skills/bytebroom     # OpenAI Codex
```

Or clone anywhere and let the installer copy it:

```bash
git clone https://github.com/JDamour/bytebroom
python bytebroom/scripts/install.py --agent all        # claude + codex + antigravity
python bytebroom/scripts/install.py --dest "path/to/project/.agents/skills"
```

For agents that take an uploaded skill file, build one with `python tools/package.py` (writes `dist/bytebroom.skill`).

Folder locations for every supported agent, and what to do for agents without skill support, are in [references/install.md](references/install.md).

## Use it

Just ask in plain language, or invoke it by name (`/bytebroom` in Claude Code and Antigravity, `$bytebroom` in Codex). The agent follows [SKILL.md](SKILL.md): agree the scope, scan, present findings by tier, let you choose, show a dry run, clean, report back.

### Without an agent

The scripts are ordinary command-line tools. Use `python3` on macOS/Linux.

```bash
python scripts/scan.py                              # home folder + known caches
python scripts/scan.py --list-drives                # every drive and its free space, scans nothing
python scripts/scan.py --all-drives                 # every fixed drive + known caches
python scripts/scan.py --roots "D:\" --min-mb 200   # a specific drive
python scripts/scan.py --no-walk                    # known caches only, takes seconds
```

```
ID          SIZE  TIER    WHAT                           PATH
F001      6.2 GB  safe    Unity Library cache            D:\Games\Prototype\Library
F002      3.1 GB  review  Large file                     D:\Recordings\demo.mkv
F003      1.4 GB  safe    Node.js dependencies           D:\web\shop\node_modules
F004    820.5 MB  likely  Python virtual environment     D:\ml\notebook\.venv

REPORT: C:\Users\me\.bytebroom\reports\scan-20260101-120000.json
```

```bash
python scripts/clean.py apply --report <report.json> --ids F001 F003 F004         # dry run
python scripts/clean.py apply --report <report.json> --ids F001 F003 F004 --yes   # do it
python scripts/clean.py list                        # what is in quarantine
python scripts/clean.py restore --batch <batch>     # put a batch back
python scripts/clean.py purge --yes                 # permanently empty quarantine
```

| Mode | `safe` | `likely` | `review` |
| --- | --- | --- | --- |
| `--mode auto` (default) | delete | quarantine | quarantine |
| `--mode quarantine` | quarantine | quarantine | quarantine |
| `--mode delete` | delete | delete | refused unless `--allow-review-delete` |

Quarantined items still use disk space until you `purge`. Reports, manifests and the quarantine live in `~/.bytebroom/` (or `.bytebroom-quarantine` at the top of another drive, so moves stay instant).

## How it stays safe

- Scanning never writes outside `~/.bytebroom/reports`.
- Deleting is by ID only, and an ID must exist in the report you pass in.
- Refused outright: drive roots and folders directly under them, the home folder and anything above it, system folders, anything inside `.git`, symlinks and junctions. A single file at the top of a non-system Windows drive (`D:\old.iso`) can be removed.
- Stale git worktrees are removed with `git worktree remove`, never forced: git refuses any worktree with uncommitted or untracked files, and the branch stays in the repository.
- `--all-drives` covers fixed drives only. Removable and external drives need `--include-removable`; network and optical drives are scanned only when you name them with `--roots`.
- Things a tool tracks in its own database (Docker data, Ollama models, conda and Go caches, Unity Editor installs) are `manual_only`: ByteBroom tells you the tool's own cleanup command and will not delete the files itself.
- Out of scope: the Windows registry, browser profiles, system files and uninstalling programs.

## Teach it a new tool

Detection lives in [scripts/rules.json](scripts/rules.json); most additions need no code. See [references/rules-format.md](references/rules-format.md) and [CONTRIBUTING.md](CONTRIBUTING.md).

## Development

```bash
python -m unittest discover -s tests -v
```

The tests run the real scripts against a temporary directory with the home folder redirected, so they never touch your machine's files.

## License

[MIT](LICENSE). ByteBroom deletes files when you tell it to; it comes with no warranty. Keep backups of anything you cannot replace.
