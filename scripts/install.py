#!/usr/bin/env python3
"""Copy the ByteBroom skill folder into an agent's user-level skills directory.

  python scripts/install.py --agent codex
  python scripts/install.py --agent claude antigravity
  python scripts/install.py --agent all
  python scripts/install.py --dest /path/to/project/.agents/skills   # any other agent / project scope

Locations can change between agent versions; if a skill does not show up, check
the agent's docs and use --dest.
"""
import argparse
import shutil
from pathlib import Path

SKILL_DIR = Path(__file__).resolve().parent.parent
HOME = Path.home()
TARGETS = {
    "claude": [HOME / ".claude" / "skills"],                     # Claude Code
    "codex": [HOME / ".agents" / "skills"],                      # OpenAI Codex CLI / IDE / app
    "antigravity": [HOME / ".gemini" / "config" / "skills",      # Antigravity app / IDE
                    HOME / ".gemini" / "antigravity-cli" / "skills"],  # Antigravity CLI
}


def install(dest_root):
    dest = Path(dest_root) / "bytebroom"
    if dest.resolve() == SKILL_DIR:
        print("already here: %s" % dest)
        return
    if dest.exists():
        shutil.rmtree(dest)
    # Only the skill itself: repo housekeeping (git data, tests, CI) stays behind.
    shutil.copytree(SKILL_DIR, dest, ignore=shutil.ignore_patterns(
        "__pycache__", "*.pyc", ".git", ".github", ".gitignore", ".gitattributes",
        "tests", "tools", "dist"))
    print("installed: %s" % dest)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--agent", nargs="*", default=[], choices=list(TARGETS) + ["all"])
    ap.add_argument("--dest", nargs="*", default=[], help="Extra skills folders to install into.")
    a = ap.parse_args()
    agents = list(TARGETS) if "all" in a.agent else a.agent
    if not agents and not a.dest:
        ap.error("give --agent and/or --dest")
    for name in agents:
        for root in TARGETS[name]:
            install(root)
    for root in a.dest:
        install(root)


if __name__ == "__main__":
    main()
