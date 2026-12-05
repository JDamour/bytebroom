#!/usr/bin/env python3
"""ByteBroom scanner: find reclaimable storage (dev caches, build output, stale
downloads, large files) and write a JSON report. Read-only: never deletes or
modifies anything outside ~/.bytebroom/reports.

Usage:
  python scan.py                       # scan the home folder + known cache locations
  python scan.py --roots D:\\ E:\\Projects # scan specific drives/folders as well as caches
  python scan.py --min-mb 200 --stale-days 180 --large-file-mb 2048

Standard library only. Python 3.8+.
"""
import argparse
import fnmatch
import json
import os
import platform
import shutil
import sys
import time
from datetime import datetime
from pathlib import Path

VERSION = "0.1.0"
HERE = Path(__file__).resolve().parent
STATE_DIR = Path.home() / ".bytebroom"
SKIP_NAMES = {".git", ".svn", ".hg", "$recycle.bin", "system volume information",
              ".bytebroom", ".bytebroom-quarantine", ".trash", ".trashes", "site-packages"}
TIER_ORDER = {"safe": 0, "likely": 1, "review": 2}


def os_key():
    s = platform.system().lower()
    if s.startswith("win"):
        return "windows"
    return "darwin" if s == "darwin" else "linux"


def expand(p):
    out = os.path.expandvars(os.path.expanduser(p))
    if "%" in out or "$" in out:  # unresolved variable on this machine
        return None
    return os.path.normpath(out)


def nc(p):
    return os.path.normcase(os.path.normpath(p))


def long_path(p):
    """Windows: allow paths longer than 260 chars (deep node_modules trees)."""
    if os.name == "nt":
        p = os.path.abspath(p)
        if not p.startswith("\\\\"):
            return "\\\\?\\" + p
    return p


def is_link(entry):
    """True for symlinks, junctions and other reparse points (incl. cloud-only
    placeholders). These are never followed or counted."""
    try:
        if entry.is_symlink():
            return True
        if hasattr(entry, "is_junction") and entry.is_junction():
            return True
        if os.name == "nt":
            st = entry.stat(follow_symlinks=False)
            return bool(getattr(st, "st_file_attributes", 0) & 0x400)
    except OSError:
        return True
    return False


def du(path):
    """Return (bytes, file_count, error_count) for a file or directory tree."""
    try:
        if not os.path.isdir(path):
            return os.stat(path).st_size, 1, 0
    except OSError:
        return 0, 0, 1
    total = files = errors = 0
    stack = [long_path(path)]
    while stack:
        d = stack.pop()
        try:
            with os.scandir(d) as it:
                for e in it:
                    try:
                        if is_link(e):
                            continue
                        if e.is_dir(follow_symlinks=False):
                            stack.append(e.path)
                        else:
                            total += e.stat(follow_symlinks=False).st_size
                            files += 1
                    except OSError:
                        errors += 1
        except OSError:
            errors += 1
    return total, files, errors


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0


def has(names_lower, pattern):
    p = pattern.lower()
    if any(c in p for c in "*?["):
        return any(fnmatch.fnmatchcase(n, p) for n in names_lower)
    return p in names_lower


def rule_matches(rule, parent_names, dirpath):
    if "markers_all" in rule and not all(has(parent_names, m) for m in rule["markers_all"]):
        return False
    if "markers_any" in rule and not any(has(parent_names, m) for m in rule["markers_any"]):
        return False
    if "self_markers" in rule:
        try:
            inner = {n.lower() for n in os.listdir(dirpath)}
        except OSError:
            return False
        if not any(has(inner, m) for m in rule["self_markers"]):
            return False
    return True


def idle_days(project_dir, artifact_names, now):
    """Approximate days since the project was last touched: newest mtime among
    the project's own files, two levels deep, ignoring artifact folders."""
    newest = 0.0
    seen = 0
    try:
        with os.scandir(project_dir) as it:
            for e in it:
                low = e.name.lower()
                if low in artifact_names or low in SKIP_NAMES:
                    continue
                try:
                    newest = max(newest, e.stat(follow_symlinks=False).st_mtime)
                    if e.is_dir(follow_symlinks=False) and not is_link(e):
                        with os.scandir(e.path) as sub:
                            for s in sub:
                                seen += 1
                                if seen > 2000:
                                    break
                                if s.name.lower() in artifact_names:
                                    continue
                                newest = max(newest, s.stat(follow_symlinks=False).st_mtime)
                except OSError:
                    continue
    except OSError:
        return None
    if not newest:
        return None
    return max(0, int((now - newest) / 86400))


def system_dirs():
    out = set()
    k = os_key()
    if k == "windows":
        for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramData", "ProgramW6432"):
            v = os.environ.get(var)
            if v:
                out.add(nc(v))
        out.add(nc(str(Path.home() / "AppData")))
    elif k == "darwin":
        for p in ("/System", "/Library", "/Applications", "/usr", "/bin", "/sbin", "/private", "/Volumes",
                  "/cores", "/dev", str(Path.home() / "Library")):
            out.add(nc(p))
    else:
        for p in ("/proc", "/sys", "/dev", "/usr", "/bin", "/sbin", "/lib", "/lib64", "/var", "/etc",
                  "/boot", "/snap", "/run", "/opt", "/tmp", "/mnt", "/media"):
            out.add(nc(p))
    return out


class Scanner:
    def __init__(self, rules, args):
        self.rules = rules
        self.args = args
        self.now = time.time()
        self.min_bytes = int(args.min_mb * 1024 * 1024)
        self.large_bytes = int(args.large_file_mb * 1024 * 1024)
        self.findings = []
        self.errors = 0
        self.dirs_walked = 0
        self.by_name = {}
        self.artifact_names = set()
        for r in rules["project_artifacts"]:
            for n in r["names"]:
                self.by_name.setdefault(n.lower(), []).append(r)
                self.artifact_names.add(n.lower())
        self.ignored_files = {n.lower() for n in rules.get("system_files_ignored", [])}
        self.claimed = set()   # paths already reported; the walker will not descend into them
        self.sysdirs = system_dirs()

    def add(self, path, rule, category, size, files, extra=None):
        f = {
            "path": os.path.normpath(path),
            "category": category,
            "rule": rule["id"],
            "label": rule["label"],
            "tier": rule["tier"],
            "size_bytes": size,
            "size": human(size),
            "files": files,
            "reason": rule["reason"],
            "regenerate": rule.get("regenerate", ""),
        }
        for key in ("preferred_command", "manual_only", "contents_only"):
            if rule.get(key):
                f[key] = rule[key]
        if extra:
            f.update(extra)
        self.findings.append(f)
        self.claimed.add(nc(path))

    # --- known cache locations -------------------------------------------
    def scan_globals(self):
        k = os_key()
        for rule in self.rules["global_caches"]:
            for raw in rule.get("paths", {}).get(k, []):
                p = expand(raw)
                if not p or not os.path.isdir(p):
                    continue
                self.claimed.add(nc(p))
                if rule.get("children") or rule.get("stale_children"):
                    self._children(p, rule)
                    continue
                size, files, err = du(p)
                self.errors += err
                if size >= self.min_bytes:
                    self.add(p, rule, "global_cache", size, files)

    def _children(self, parent, rule):
        try:
            entries = list(os.scandir(parent))
        except OSError:
            self.errors += 1
            return
        for e in entries:
            if is_link(e):
                continue
            extra = {}
            if rule.get("stale_children"):
                try:
                    age = int((self.now - e.stat(follow_symlinks=False).st_mtime) / 86400)
                except OSError:
                    continue
                if age < self.args.stale_days:
                    continue
                extra["idle_days"] = age
            size, files, err = du(e.path)
            self.errors += err
            if size >= self.min_bytes:
                self.add(e.path, rule, "global_cache" if not rule.get("stale_children") else "stale_download",
                         size, files, extra)

    # --- project walk -----------------------------------------------------
    def walk(self, root):
        stack = [(os.path.normpath(root), 0)]
        while stack:
            d, depth = stack.pop()
            self.dirs_walked += 1
            try:
                entries = list(os.scandir(d))
            except OSError:
                self.errors += 1
                continue
            names = {e.name.lower() for e in entries}
            for e in entries:
                low = e.name.lower()
                try:
                    if is_link(e):
                        continue
                    if not e.is_dir(follow_symlinks=False):
                        if low in self.ignored_files:
                            continue
                        st = e.stat(follow_symlinks=False)
                        if st.st_size >= self.large_bytes:
                            self.add(e.path, {
                                "id": "large_file", "label": "Large file", "tier": "review",
                                "reason": "A single very large file. ByteBroom cannot tell whether you need it.",
                                "regenerate": "Unknown. This may be your only copy.",
                            }, "large_file", st.st_size, 1,
                                {"idle_days": max(0, int((self.now - st.st_mtime) / 86400))})
                        continue
                except OSError:
                    self.errors += 1
                    continue
                if low in SKIP_NAMES:
                    continue
                key = nc(e.path)
                if key in self.claimed or key in self.sysdirs:
                    continue
                matched = None
                for rule in self.by_name.get(low, ()):
                    if rule_matches(rule, names, e.path):
                        matched = rule
                        break
                if matched:
                    size, files, err = du(e.path)
                    self.errors += err
                    if size >= self.min_bytes:
                        self.add(e.path, matched, "project_artifact", size, files, {
                            "project": d,
                            "project_idle_days": idle_days(d, self.artifact_names, self.now),
                        })
                    else:
                        self.claimed.add(key)
                    continue
                if depth < self.args.max_depth:
                    stack.append((e.path, depth + 1))


def disk_info(paths):
    seen, out = set(), []
    for p in paths:
        try:
            u = shutil.disk_usage(p)
        except OSError:
            continue
        anchor = Path(p).resolve().anchor or "/"
        key = (anchor, u.total)
        if key in seen:
            continue
        seen.add(key)
        out.append({"drive": anchor, "total": human(u.total), "free": human(u.free),
                    "free_bytes": u.free, "used_pct": round(100.0 * (u.total - u.free) / u.total, 1) if u.total else 0})
    return out


def main():
    ap = argparse.ArgumentParser(description="ByteBroom scanner (read-only).")
    ap.add_argument("--roots", nargs="*", default=None,
                    help="Folders/drives to walk for project artifacts and large files. Default: home folder.")
    ap.add_argument("--no-globals", action="store_true", help="Skip known global cache locations.")
    ap.add_argument("--no-walk", action="store_true", help="Only check known cache locations (fast).")
    ap.add_argument("--min-mb", type=float, default=50, help="Ignore findings smaller than this (default 50).")
    ap.add_argument("--large-file-mb", type=float, default=1024, help="Report single files at least this big (default 1024).")
    ap.add_argument("--stale-days", type=int, default=90, help="Downloads untouched this long are reported (default 90).")
    ap.add_argument("--max-depth", type=int, default=12)
    ap.add_argument("--out", default=None, help="Report path. Default: ~/.bytebroom/reports/scan-<time>.json")
    ap.add_argument("--rules", default=str(HERE / "rules.json"))
    ap.add_argument("--top", type=int, default=40, help="Rows to print (the JSON report always has all).")
    args = ap.parse_args()

    with open(args.rules, "r", encoding="utf-8") as fh:
        rules = json.load(fh)

    roots = [os.path.abspath(os.path.expanduser(r)) for r in (args.roots or [str(Path.home())])]
    missing = [r for r in roots if not os.path.isdir(r)]
    if missing:
        sys.exit("Not a folder: " + ", ".join(missing))

    started = time.time()
    sc = Scanner(rules, args)
    if not args.no_globals:
        sc.scan_globals()
    if not args.no_walk:
        for r in roots:
            sc.walk(r)

    sc.findings.sort(key=lambda f: -f["size_bytes"])
    for i, f in enumerate(sc.findings, 1):
        f["id"] = "F%03d" % i

    totals = {}
    for f in sc.findings:
        t = totals.setdefault(f["tier"], {"count": 0, "bytes": 0})
        t["count"] += 1
        t["bytes"] += f["size_bytes"]
    for t in totals.values():
        t["size"] = human(t["bytes"])

    report = {
        "tool": "bytebroom", "version": VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "platform": platform.platform(), "roots": roots,
        "options": {"min_mb": args.min_mb, "large_file_mb": args.large_file_mb, "stale_days": args.stale_days},
        "disks": disk_info(roots + [str(Path.home())]),
        "totals": totals,
        "unreadable_entries": sc.errors,
        "dirs_walked": sc.dirs_walked,
        "seconds": round(time.time() - started, 1),
        "findings": sc.findings,
    }

    out = Path(args.out) if args.out else STATE_DIR / "reports" / ("scan-%s.json" % datetime.now().strftime("%Y%m%d-%H%M%S"))
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(report, indent=2), encoding="utf-8")

    # ---- console summary ----
    w = sys.stdout.write
    w("ByteBroom scan  (%s, %d folders walked, %.1fs)\n" % (report["generated_at"], sc.dirs_walked, report["seconds"]))
    for d in report["disks"]:
        w("  Disk %s  %s free of %s  (%s%% used)\n" % (d["drive"], d["free"], d["total"], d["used_pct"]))
    w("\n")
    for tier in ("safe", "likely", "review"):
        t = totals.get(tier)
        if t:
            w("  %-7s %3d items  %s\n" % (tier, t["count"], t["size"]))
    if not sc.findings:
        w("  Nothing above %.0f MB found.\n" % args.min_mb)
    w("\n%-5s %10s  %-7s %-30s %s\n" % ("ID", "SIZE", "TIER", "WHAT", "PATH"))
    for f in sc.findings[:args.top]:
        flag = " [manual]" if f.get("manual_only") else ""
        w("%-5s %10s  %-7s %-30s %s%s\n" % (f["id"], f["size"], f["tier"], f["label"][:30], f["path"], flag))
    if len(sc.findings) > args.top:
        w("... %d more in the report\n" % (len(sc.findings) - args.top))
    if sc.errors:
        w("\nNote: %d entries could not be read (permissions or files in use); sizes may be undercounted.\n" % sc.errors)
    w("\nREPORT: %s\n" % out)


if __name__ == "__main__":
    main()
