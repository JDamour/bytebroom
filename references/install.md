# Installing ByteBroom in different agents

ByteBroom is a standard Agent Skill: a folder named `bytebroom` containing `SKILL.md`, `scripts/` and `references/`. Any agent that reads the open SKILL.md format can use it. Unzip the package, then copy the `bytebroom` folder to the right place, or run the installer:

```
python bytebroom/scripts/install.py --agent all        # claude + codex + antigravity
python bytebroom/scripts/install.py --agent codex
python bytebroom/scripts/install.py --dest "D:\MyProject\.agents\skills"
```

| Agent | User-level folder (all projects) | Project-level folder |
| --- | --- | --- |
| Claude (app) | Upload `bytebroom.skill` as a skill, if your plan allows custom skills | - |
| Claude Code | `~/.claude/skills/bytebroom/` | `<project>/.claude/skills/bytebroom/` |
| OpenAI Codex (CLI, IDE, app) | `~/.agents/skills/bytebroom/` | `<repo>/.agents/skills/bytebroom/` |
| Google Antigravity (app, IDE) | `~/.gemini/config/skills/bytebroom/` | `<workspace>/.agents/skills/bytebroom/` |
| Google Antigravity CLI | `~/.gemini/antigravity-cli/skills/bytebroom/` | `<workspace>/.agents/skills/bytebroom/` |
| Cursor, Gemini CLI, others | Check the agent's skills docs; most read `.agents/skills/` | `<project>/.agents/skills/bytebroom/` |

On Windows `~` is `C:\Users\<you>`. Restart the agent if the skill does not appear. These locations are set by each vendor and have changed before; if one does not work, check that agent's current skills documentation.

## Using it

Ask in plain language: "my C drive is almost full, what can I delete?" or invoke it by name (`/bytebroom` in Claude Code and Antigravity, `$bytebroom` in Codex).

## Agents without skill support

Add this to the project's `AGENTS.md` (or the agent's rules file) and keep the `bytebroom` folder in the project:

```
When asked to free disk space or find what is using storage, read
bytebroom/SKILL.md and follow it exactly. Never delete scan findings with
your own shell commands; use bytebroom/scripts/clean.py.
```

## Requirements

Python 3.8 or newer. No packages to install. State (reports, manifests, quarantine) is kept in `~/.bytebroom/`.
