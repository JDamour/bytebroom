# Contributing to ByteBroom

Thanks for helping. The most useful contributions are new detection rules and reports of anything ByteBroom got wrong.

## Ground rules

ByteBroom deletes files, so the bar for safety is higher than for most tools.

- **When unsure about a tier, use `review`.** A missed saving is fine; a deleted file is not.
- **Never loosen a guardrail** in `clean.py` (`protected_reason`, the report-ID check, `manual_only`) without a test and a clear reason in the PR.
- **Standard library only**, Python 3.8 compatible. No `pip install` step, ever.
- **The scanner stays read-only.** It may only write its report.

## Adding a rule

Most tools need only an entry in `scripts/rules.json`. The format is in [references/rules-format.md](references/rules-format.md).

1. Pick `project_artifacts` (a folder inside projects, identified by marker files beside it) or `global_caches` (a fixed location per OS).
2. Choose marker files that make a false match very unlikely. A bare folder name such as `build` or `cache` is not enough.
3. Pick the tier using the guide at the end of `rules-format.md`.
4. If the owning tool keeps its own index of the files (hard links, a database, shared blobs), set `manual_only` and give its `preferred_command`.
5. Write `reason` and `regenerate` for a non-expert: what it is, and exactly how to get it back, including the cost (time, network).
6. Give paths for every OS you can verify. Leave out the ones you cannot.

Say in the PR how you verified the path and that deleting it is harmless (a link to the tool's docs is ideal).

## Running the tests

```bash
python -m unittest discover -s tests -v
```

Tests run the real scripts in a subprocess with `HOME`/`USERPROFILE` pointed at a temporary directory. Keep it that way: a test must never scan or delete anything on the machine it runs on. Add a test for any change to `scan.py` or `clean.py`.

CI runs the suite on Windows, macOS and Linux.

## Pull requests

- One change per PR; keep diffs small.
- Update `SKILL.md`, `README.md` or `references/` when behaviour visible to the user or the agent changes.
- Add a line to `CHANGELOG.md` under "Unreleased".

## Reporting a wrong deletion or a false match

Open an issue with the rule ID, the tier, the OS, and the folder layout around the match (names only; do not post file contents or private paths). If it is a safety problem, see [SECURITY.md](SECURITY.md) first.

By contributing you agree that your work is released under the [MIT License](LICENSE) and that you will follow the [Code of Conduct](CODE_OF_CONDUCT.md).
