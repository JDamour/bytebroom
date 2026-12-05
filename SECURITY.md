# Security policy

ByteBroom deletes and moves files on request, so these count as security issues:

- Any way to make `clean.py` delete or move a path that is not in the scan report it was given.
- Any way around the protected-path checks (system folders, home folder, drive roots, `.git`, symlinks and junctions).
- A scan that follows a link or reparse point out of the requested roots.
- File or folder names on disk that change what the scripts do (path or argument injection).
- A rule in `rules.json` whose tier is too permissive for what it matches.

## Reporting

Please do not open a public issue for these. Use **Security > Report a vulnerability** on the GitHub repository (private vulnerability reporting). Include the OS, Python version, the folder layout needed to reproduce, and the commands run.

You should get a first reply within a week. Fixes are released as soon as they are ready and credited to the reporter unless you ask otherwise.

## Supported versions

Only the latest release and the `main` branch receive fixes.

## Scope notes

A scan report is trusted input: anyone who can edit the report file can already delete the same files directly. The guardrails still apply to edited reports, and bypasses of those are in scope.
