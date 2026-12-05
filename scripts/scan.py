#!/usr/bin/env python3
"""ByteBroom scanner: find reclaimable storage (dev caches, build output, stale
downloads, large files) and write a JSON report. Read-only: never deletes or
modifies anything outside ~/.bytebroom/reports.

Usage:
  python scan.py                       # scan the home folder + known cache locations
  python scan.py --roots D:\\ E:\\Projects # scan specific drives/folders as well as caches
  python scan.py --list-drives         # show every mounted drive and its free space, then exit
  python scan.py --all-drives          # scan every fixed drive (add --include-removable for USB/external)
  python scan.py --min-mb 200 --stale-days 180 --large-file-mb 2048

Standard library only. Python 3.8+.
"""
import argparse
import fnmatch
import json
import os
import platform
import shutil
import subprocess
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


def read_worktree_link(path):
    """If `path` is a linked git worktree return (admin_dir, common_git_dir),
    else None. A linked worktree has a small `.git` FILE pointing into
    <repo>/.git/worktrees/<name>; submodules point elsewhere and are ignored."""
    git_file = os.path.join(path, ".git")
    try:
        if os.path.islink(git_file) or not os.path.isfile(git_file) or os.path.getsize(git_file) > 4096:
            return None
        with open(git_file, "r", encoding="utf-8", errors="replace") as fh:
            text = fh.read().strip()
    except OSError:
        return None
    if not text.startswith("gitdir:"):
        return None
    admin = text[len("gitdir:"):].strip()
    if not os.path.isabs(admin):
        admin = os.path.join(path, admin)
    admin = os.path.normpath(admin)
    holder = os.path.dirname(admin)
    if os.path.basename(holder).lower() != "worktrees":
        return None
    return admin, os.path.dirname(holder)


def worktree_details(path, admin):
    """Branch and number of uncommitted/untracked entries (None if git cannot say)."""
    branch = ""
    try:
        with open(os.path.join(admin, "HEAD"), "r", encoding="utf-8", errors="replace") as fh:
            head = fh.read().strip()
        branch = head[len("ref: refs/heads/"):] if head.startswith("ref: refs/heads/") else "(detached)"
    except OSError:
        pass
    uncommitted, on_branch = None, branch != "(detached)"
    git = shutil.which("git")
    if git:
        try:
            r = subprocess.run([git, "-C", path, "--no-optional-locks", "status", "--porcelain"],
                               capture_output=True, text=True, timeout=30)
            if r.returncode == 0:
                uncommitted = len([l for l in r.stdout.splitlines() if l.strip()])
            if branch == "(detached)":
                # commits made on a detached HEAD belong to no branch and would be lost
                r = subprocess.run([git, "-C", path, "branch", "--all", "--contains", "HEAD",
                                    "--format=%(refname)"], capture_output=True, text=True, timeout=30)
                on_branch = r.returncode == 0 and any(l.startswith("refs/") for l in r.stdout.splitlines())
        except (OSError, subprocess.SubprocessError):
            pass
    return branch, uncommitted, on_branch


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
        for key in ("preferred_command", "manual_only", "contents_only"):  # extra may add more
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

    # --- git worktrees ----------------------------------------------------
    def worktree(self, d):
        """Report `d` as one finding if it is a linked git worktree that has been
        idle long enough. Returns True when reported (the walker then skips it)."""
        link = read_worktree_link(d)
        if not link:
            return False
        admin, common = link
        idle = idle_days(d, self.artifact_names, self.now)
        if idle is None or idle < self.args.worktree_days:
            return False
        size, files, err = du(d)
        self.errors += err
        if size < self.min_bytes:
            return False
        extra = {"idle_days": idle}
        if not os.path.isdir(admin):
            rule = {"id": "git_worktree", "label": "Orphaned git worktree", "tier": "review",
                    "reason": "A git worktree whose repository no longer exists or no longer knows it. "
                              "Git cannot say whether it holds unsaved work.",
                    "regenerate": "Not possible from git. Look inside before removing."}
            extra["orphaned"] = True
        else:
            branch, uncommitted, on_branch = worktree_details(d, admin)
            repo = os.path.dirname(common) if os.path.basename(common).lower() == ".git" else common
            extra.update({"git_worktree": True, "repo": repo, "branch": branch, "uncommitted": uncommitted,
                          "preferred_command": 'git -C "%s" worktree remove "%s"' % (common, d)})
            if uncommitted == 0 and not on_branch:
                rule = {"id": "git_worktree", "label": "Git worktree (commits on no branch)", "tier": "review",
                        "reason": "An extra checkout on a detached HEAD whose commits are not on any branch. "
                                  "Removing it would leave those commits unreachable.",
                        "regenerate": "Create a branch there first: git -C \"%s\" switch -c <name>" % d}
            elif uncommitted == 0:
                rule = {"id": "git_worktree", "label": "Git worktree (clean)", "tier": "likely",
                        "reason": "An extra checkout of a repository with nothing uncommitted. Its branch and "
                                  "commits stay in the repository; only ignored files such as build output go.",
                        "regenerate": 'git worktree add "%s" %s' % (d, branch or "<branch>")}
            else:
                rule = {"id": "git_worktree", "tier": "review",
                        "label": "Git worktree (uncommitted)" if uncommitted else "Git worktree (state unknown)",
                        "reason": "An extra checkout of a repository that has uncommitted or untracked files, or "
                                  "that git could not inspect. Removing it would lose that work.",
                        "regenerate": "Commits stay in the repository; uncommitted files cannot be recovered."}
        self.add(d, rule, "git_worktree", size, files, extra)
        return True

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
            if depth and ".git" in names and not self.args.no_worktrees and self.worktree(d):
                continue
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


REAL_FS = {"ext2", "ext3", "ext4", "btrfs", "xfs", "f2fs", "zfs", "ntfs", "ntfs3", "fuseblk",
           "vfat", "exfat", "apfs", "hfsplus", "reiserfs", "jfs", "bcachefs"}
NETWORK_FS = {"nfs", "nfs4", "cifs", "smb3", "smbfs", "sshfs", "fuse.sshfs", "9p", "ceph", "glusterfs", "afs"}
AUTO_KINDS = ("fixed",)
EXTRA_KINDS = ("removable", "external")


def _windows_drives():
    import ctypes
    k = ctypes.windll.kernel32
    k.SetErrorMode(1)  # no "insert a disk" dialog for empty card readers
    kinds = {2: "removable", 3: "fixed", 4: "network", 5: "optical", 6: "fixed"}
    out = []
    mask = k.GetLogicalDrives()
    for i in range(26):
        if not (mask >> i) & 1:
            continue
        root = "%s:\\" % chr(65 + i)
        kind = kinds.get(k.GetDriveTypeW(ctypes.c_wchar_p(root)), "unknown")
        label = ""
        if kind in ("fixed", "removable"):
            buf = ctypes.create_unicode_buffer(261)
            if k.GetVolumeInformationW(ctypes.c_wchar_p(root), buf, 261, None, None, None, None, 0):
                label = buf.value
        out.append({"drive": root, "label": label, "kind": kind})
    return out


def _darwin_drives():
    out = [{"drive": "/", "label": "", "kind": "fixed"}]
    try:
        for e in os.scandir("/Volumes"):
            # the boot volume shows up here as a symlink to "/"
            if e.is_symlink() or not os.path.ismount(e.path):
                continue
            out.append({"drive": e.path, "label": e.name, "kind": "external"})
    except OSError:
        pass
    return out


def _linux_drives():
    out, seen = [], set()
    try:
        with open("/proc/mounts", "r", encoding="utf-8", errors="replace") as fh:
            lines = fh.read().splitlines()
    except OSError:
        return [{"drive": "/", "label": "", "kind": "fixed"}]
    for line in lines:
        parts = line.split()
        if len(parts) < 3:
            continue
        mount = parts[1].replace("\\040", " ")
        fstype = parts[2]
        if fstype in NETWORK_FS:
            kind = "network"
        elif fstype in REAL_FS:
            kind = "removable" if mount.startswith(("/media/", "/run/media/")) else "fixed"
        else:
            continue
        if mount.startswith(("/boot", "/snap", "/var/lib/docker", "/var/snap")):
            continue
        try:
            dev = os.stat(mount).st_dev
        except OSError:
            continue
        if dev in seen:  # bind mounts, btrfs subvolumes
            continue
        seen.add(dev)
        out.append({"drive": mount, "label": os.path.basename(mount), "kind": kind})
    if not any(d["drive"] == "/" for d in out):
        out.insert(0, {"drive": "/", "label": "", "kind": "fixed"})
    return out


def list_drives():
    """Every mounted volume that answers a size query. Read-only.

    kind is one of fixed, removable, external (macOS /Volumes), network,
    optical, unknown. Only "fixed" drives are scanned by --all-drives.
    """
    k = os_key()
    try:
        found = _windows_drives() if k == "windows" else _darwin_drives() if k == "darwin" else _linux_drives()
    except Exception:  # detection must never break a scan
        found = []
    out = []
    for d in found:
        try:
            u = shutil.disk_usage(d["drive"])
        except OSError:
            continue  # no media, offline share
        if not u.total:
            continue
        d.update(_usage_fields(u))
        out.append(d)
    return out


def _usage_fields(u):
    return {"total": human(u.total), "total_bytes": u.total, "free": human(u.free), "free_bytes": u.free,
            "used_pct": round(100.0 * (u.total - u.free) / u.total, 1) if u.total else 0}


def _inside(path, parent):
    a, b = nc(path), nc(parent)
    return a == b or a.startswith(b.rstrip(os.sep) + os.sep)


def drive_of(path, drives):
    """The mounted drive a path lives on (longest matching mount point)."""
    best = ""
    for d in drives:
        m = d["drive"]
        if _inside(path, m) and len(m) > len(best):
            best = m
    return best or (Path(path).anchor or "/")


def pick_roots(explicit, all_drives, include_removable, drives, home, sysdirs):
    """Decide which folders to walk. Roots nested inside another root are
    dropped so nothing is reported twice, unless the walker would not reach
    them from the outer root (they sit under a skipped system folder)."""
    roots = [os.path.abspath(os.path.expanduser(r)) for r in (explicit or [])]
    if all_drives:
        kinds = AUTO_KINDS + (EXTRA_KINDS if include_removable else ())
        roots += [d["drive"] for d in drives if d["kind"] in kinds]
        roots.append(home)
    if not roots:
        roots = [home]
    kept = []
    for r in sorted(set(os.path.normpath(r) for r in roots), key=len):
        def reached_from(k):
            # the walker starting at k skips system folders below k
            return _inside(r, k) and not any(nc(s) != nc(k) and _inside(s, k) and _inside(r, s) for s in sysdirs)
        if any(reached_from(k) for k in kept):
            continue
        kept.append(r)
    return kept


def disk_info(drives, roots):
    """All detected drives plus the drive of every root, each marked scanned or not."""
    out = [dict(d) for d in drives]
    known = {nc(d["drive"]) for d in out}
    for p in roots:
        anchor = drive_of(p, drives)
        if nc(anchor) in known:
            continue
        try:
            u = shutil.disk_usage(p)
        except OSError:
            continue
        known.add(nc(anchor))
        entry = {"drive": anchor, "label": "", "kind": "unknown"}
        entry.update(_usage_fields(u))
        out.append(entry)
    for d in out:
        d["scanned"] = any(nc(drive_of(r, out)) == nc(d["drive"]) for r in roots)
    return out


def print_disks(disks, w, show_scanned=True):
    for d in disks:
        label = (" [%s]" % d["label"]) if d.get("label") else ""
        note = "" if (not show_scanned or d.get("scanned")) else "  - not scanned"
        w("  Disk %s%s  %s  %s free of %s  (%s%% used)%s\n"
          % (d["drive"], label, d["kind"], d["free"], d["total"], d["used_pct"], note))


def main():
    ap = argparse.ArgumentParser(description="ByteBroom scanner (read-only).")
    ap.add_argument("--roots", nargs="*", default=None,
                    help="Folders/drives to walk for project artifacts and large files. Default: home folder.")
    ap.add_argument("--all-drives", action="store_true",
                    help="Walk every fixed drive (plus --roots). Network and optical drives are never added automatically.")
    ap.add_argument("--include-removable", action="store_true",
                    help="With --all-drives, also walk removable and external drives (USB sticks, SD cards, /Volumes).")
    ap.add_argument("--list-drives", action="store_true",
                    help="Print every mounted drive with its free space and exit. Scans nothing.")
    ap.add_argument("--no-globals", action="store_true", help="Skip known global cache locations.")
    ap.add_argument("--no-walk", action="store_true", help="Only check known cache locations (fast).")
    ap.add_argument("--min-mb", type=float, default=50, help="Ignore findings smaller than this (default 50).")
    ap.add_argument("--large-file-mb", type=float, default=1024, help="Report single files at least this big (default 1024).")
    ap.add_argument("--stale-days", type=int, default=90, help="Downloads untouched this long are reported (default 90).")
    ap.add_argument("--worktree-days", type=int, default=30,
                    help="Report git worktrees untouched this long as one finding (default 30).")
    ap.add_argument("--no-worktrees", action="store_true", help="Do not report git worktrees.")
    ap.add_argument("--max-depth", type=int, default=12)
    ap.add_argument("--out", default=None, help="Report path. Default: ~/.bytebroom/reports/scan-<time>.json")
    ap.add_argument("--rules", default=str(HERE / "rules.json"))
    ap.add_argument("--top", type=int, default=40, help="Rows to print (the JSON report always has all).")
    args = ap.parse_args()

    with open(args.rules, "r", encoding="utf-8") as fh:
        rules = json.load(fh)

    drives = list_drives()
    if args.list_drives:
        sys.stdout.write("ByteBroom drives\n")
        print_disks(drives, sys.stdout.write, show_scanned=False)
        if not drives:
            sys.stdout.write("  No drives detected.\n")
        return

    missing = [r for r in (args.roots or []) if not os.path.isdir(os.path.abspath(os.path.expanduser(r)))]
    if missing:
        sys.exit("Not a folder: " + ", ".join(missing))

    started = time.time()
    sc = Scanner(rules, args)
    roots = pick_roots(args.roots, args.all_drives, args.include_removable, drives, str(Path.home()), sc.sysdirs)
    if not args.no_globals:
        sc.scan_globals()
    if not args.no_walk:
        for r in roots:
            sc.walk(r)

    sc.findings.sort(key=lambda f: -f["size_bytes"])
    for i, f in enumerate(sc.findings, 1):
        f["id"] = "F%03d" % i

    disks = disk_info(drives, ([] if args.no_walk else roots) + ([] if args.no_globals else [str(Path.home())]))
    totals, by_drive = {}, {}
    for f in sc.findings:
        f["drive"] = drive_of(f["path"], disks)
        for bucket in (totals, by_drive.setdefault(f["drive"], {})):
            t = bucket.setdefault(f["tier"], {"count": 0, "bytes": 0})
            t["count"] += 1
            t["bytes"] += f["size_bytes"]
    for bucket in [totals] + list(by_drive.values()):
        for t in bucket.values():
            t["size"] = human(t["bytes"])

    report = {
        "tool": "bytebroom", "version": VERSION,
        "generated_at": datetime.now().isoformat(timespec="seconds"),
        "platform": platform.platform(), "roots": roots,
        "options": {"min_mb": args.min_mb, "large_file_mb": args.large_file_mb, "stale_days": args.stale_days,
                    "worktree_days": args.worktree_days},
        "disks": disks,
        "totals": totals,
        "by_drive": by_drive,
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
    print_disks(disks, w)
    skipped = [d["drive"] for d in disks if not d["scanned"] and d["kind"] == "fixed"]
    if skipped:
        w("  Not scanned: %s. Use --all-drives to include every fixed drive.\n" % ", ".join(skipped))
    w("\n")
    if len(by_drive) > 1:
        for drive in sorted(by_drive):
            w("  %-10s %s\n" % (drive, ", ".join("%s %s" % (tier, by_drive[drive][tier]["size"])
                                               for tier in ("safe", "likely", "review") if tier in by_drive[drive])))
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
