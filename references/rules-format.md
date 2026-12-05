# rules.json format

`scripts/rules.json` holds all detection knowledge. Edit it to teach ByteBroom about a new tool.

## project_artifacts

Folders found while walking the scan roots. A folder is reported when its name matches and its markers are present, so a folder that merely happens to be called `Library` or `build` is left alone.

```json
{"id": "unity_library", "names": ["Library"],
 "markers_all": ["Assets", "ProjectSettings"],
 "tier": "safe", "label": "Unity Library cache",
 "reason": "...", "regenerate": "..."}
```

| Field | Meaning |
| --- | --- |
| `names` | Folder names to match (case-insensitive). |
| `markers_all` | Every one of these must exist beside the folder (in its parent). |
| `markers_any` | At least one must exist beside the folder. Wildcards allowed (`*.csproj`). |
| `self_markers` | At least one must exist inside the folder (`pyvenv.cfg` for a venv). |
| `tier` | `safe`, `likely` or `review`. |
| `label`, `reason`, `regenerate` | Text shown to the user. |

A matched folder is measured and not searched further. Rules are tried in file order; the first match wins.

## global_caches

Known locations, per OS (`windows`, `darwin`, `linux`). `~` and `%VAR%` are expanded; a path whose variable does not exist on the machine is skipped.

| Field | Meaning |
| --- | --- |
| `paths` | Map of OS to a list of paths. |
| `children` | Report each child folder separately (one row per AI model, per emulator image). |
| `stale_children` | Report children not modified for `--stale-days` (used for Downloads). |
| `contents_only` | Clean empties the folder but keeps it (temp folders). Always a permanent delete; locked files are skipped. |
| `manual_only` | `clean.py` refuses; the agent offers `preferred_command` instead. Use for anything a tool tracks in its own database. |
| `preferred_command` | The tool's own cleanup command. |

## Choosing a tier

- `safe`: a tool recreates it with no user input beyond one command and a network connection.
- `likely`: recreating needs a file that may not exist (requirements.txt), a long rebuild, or a re-download that might no longer be offered.
- `review`: anything the user made or chose to keep. When unsure, use `review`.
