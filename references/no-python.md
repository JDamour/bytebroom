# When Python is not available

ByteBroom's scripts need Python 3.8+ (standard library only). Check with `python --version` (Windows) or `python3 --version`.

If it is missing:

- Windows: `winget install Python.Python.3.12` (ask the user first), or install from the Microsoft Store.
- macOS: `xcode-select --install` provides `python3`, or `brew install python`.
- Linux: use the distro package manager.

## Read-only fallback without Python

You can still give the user a rough picture. These commands only measure; do not delete with ad-hoc commands, because the guardrails live in `clean.py`.

Windows PowerShell, biggest folders directly under a path:

```powershell
Get-ChildItem "D:\" -Directory -Force -ErrorAction SilentlyContinue | ForEach-Object {
  $s = (Get-ChildItem $_.FullName -Recurse -File -Force -ErrorAction SilentlyContinue | Measure-Object Length -Sum).Sum
  [pscustomobject]@{ GB = [math]::Round($s/1GB, 2); Path = $_.FullName }
} | Sort-Object GB -Descending | Select-Object -First 20
```

Find all `node_modules` and Unity `Library` folders:

```powershell
Get-ChildItem "D:\" -Directory -Recurse -Force -Include node_modules,Library -ErrorAction SilentlyContinue |
  Where-Object { $_.FullName -notmatch '\\node_modules\\.+\\node_modules' } | Select-Object FullName
```

macOS / Linux:

```bash
du -sh ~/* ~/.[!.]* 2>/dev/null | sort -rh | head -20
find ~ -type d \( -name node_modules -o -name Library \) -prune 2>/dev/null
```

Explain the results with the same three tiers, then recommend installing Python so the cleaning step can run with its safety checks.
