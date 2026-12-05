#!/usr/bin/env python3
"""ByteBroom cleaner: act on findings from a scan report, by ID only.

  python clean.py apply --report R.json --ids F001 F004          # dry run: shows the plan
  python clean.py apply --report R.json --ids F001 F004 --yes    # do it
  python clean.py list                                           # show quarantined batches
  python clean.py restore --batch <name>                         # put a batch back
  python clean.py purge --yes [--older-than-days 14]             # permanently empty quarantine

Modes for `apply` (--mode):
  auto        (default) safe tier -> delete; likely/review tier -> quarantine
  quarantine  move everything to the quarantine folder (reversible, frees no space until purge)
  delete      permanent delete; review-tier items also need --allow-review-delete

Guardrails: only paths present in the report can be touched; system folders, the
home folder itself, drive roots and manual_only findings are refused. Git
worktrees are removed with `git worktree remove` (never forced), so git itself
refuses any worktree that holds uncommitted or untracked files. The one
thing allowed at the top of a drive is a single file on a non-system Windows
drive (D:\\old.iso); folders there, and anything at the top of the system drive, are refused.
Standard library only. Python 3.8+.
"""
import argparse
import json
import os
import shutil
import stat
import subprocess
import sys
import time
from datetime import datetime
from pathlib import Path

STATE_DIR = Path.home() / ".bytebroom"
MANIFESTS = STATE_DIR / "manifests"
HOME_QUARANTINE = STATE_DIR / "quarantine"
VOLUME_QUARANTINE_NAME = ".bytebroom-quarantine"


def human(n):
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return ("%d %s" % (n, unit)) if unit == "B" else ("%.1f %s" % (n, unit))
        n /= 1024.0


def long_path(p):
    if os.name == "nt":
        p = os.path.abspath(p)
        if not p.startswith("\\\\"):
            return "\\\\?\\" + p
    return p


def top_level_file_on_data_drive(p):
    """D:\\big.iso is fine to remove; D:\\, D:\\folder and C:\\anything are not."""
    if os.name != "nt" or len(p.parts) != 2 or not p.drive:
        return False
    system = os.environ.get("SystemDrive") or os.path.splitdrive(os.environ.get("SystemRoot", "C:\\"))[0]
    if not system or p.drive.lower() == system.lower():
        return False
    return os.path.isfile(str(p))


def volume_of(path):
    """Mount point / drive that a path lives on, for free-space accounting."""
    path = os.path.abspath(path)
    if os.name == "nt":
        drive = os.path.splitdrive(path)[0]
        return (drive + "\\") if drive else path[:3]
    try:
        top = Path(path)
        dev = os.lstat(str(top)).st_dev
        while top.parent != top and os.stat(str(top.parent)).st_dev == dev:
            top = top.parent
        return str(top)
    except OSError:
        return "/"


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


def remove_worktree(path, common):
    """Let git remove a linked worktree. Not forced: git refuses dirty or locked ones."""
    r = subprocess.run([shutil.which("git") or "git", "-C", common, "worktree", "remove", os.path.abspath(path)],
                       capture_output=True, text=True, timeout=600)
    if r.returncode != 0:
        lines = [l.strip() for l in (r.stderr or r.stdout).splitlines() if l.strip()]
        raise RuntimeError("git refused: %s" % (lines[-1] if lines else "exit %d" % r.returncode))


def protected_reason(path):
    p = Path(os.path.abspath(path))
    home = Path.home().resolve()
    if os.path.islink(str(p)):
        return "is a symlink"
    if len(p.parts) < 3 and not top_level_file_on_data_drive(p):
        return "too close to a drive root"
    try:
        real = p.resolve()   # /var vs /private/var, 8.3 names, links higher up the path
    except OSError:
        return "cannot be resolved"
    if p == home or p in home.parents or real == home or real in home.parents:
        return "is the home folder or above it"
    sysdirs = []
    if os.name == "nt":
        for var in ("SystemRoot", "ProgramFiles", "ProgramFiles(x86)", "ProgramW6432"):
            if os.environ.get(var):
                sysdirs.append(Path(os.environ[var]))
    else:
        sysdirs = [Path(x) for x in ("/usr", "/bin", "/sbin", "/lib", "/lib64", "/etc", "/boot", "/System",
                                     "/Library", "/Applications", "/proc", "/sys", "/dev")]
    pc = os.path.normcase(str(p))
    for s in sysdirs:
        sc = os.path.normcase(str(s))
        if pc == sc or pc.startswith(sc + os.sep):
            return "is inside a system folder (%s)" % s
    for part in p.parts:
        if part.lower() == ".git":
            return "is inside a .git folder"
    return None


def rm_tree(path, failures):
    def on_err(func, p, _exc):
        try:
            os.chmod(p, stat.S_IWRITE)
            func(p)
        except OSError:
            failures.append(p)
    target = long_path(path)
    if os.path.isdir(target) and not os.path.islink(target):
        if sys.version_info >= (3, 12):
            shutil.rmtree(target, onexc=on_err)
        else:
            shutil.rmtree(target, onerror=on_err)
    else:
        try:
            os.remove(target)
        except OSError:
            on_err(os.remove, target, None)


def quarantine_dir_for(path, batch):
    """Prefer a quarantine folder on the same volume so the move is instant."""
    try:
        dev = os.stat(path).st_dev
        if os.stat(str(Path.home())).st_dev == dev:
            q = HOME_QUARANTINE / batch
            q.mkdir(parents=True, exist_ok=True)
            return q
        top = Path(os.path.abspath(path))
        while top.parent != top and os.stat(str(top.parent)).st_dev == dev:
            top = top.parent
        q = top / VOLUME_QUARANTINE_NAME / batch
        q.mkdir(parents=True, exist_ok=True)
        return q
    except OSError:
        q = HOME_QUARANTINE / batch
        q.mkdir(parents=True, exist_ok=True)
        return q


def free_bytes(path):
    try:
        return shutil.disk_usage(path).free
    except OSError:
        return 0


def cmd_apply(args):
    report = json.loads(Path(args.report).read_text(encoding="utf-8"))
    by_id = {f["id"]: f for f in report["findings"]}
    wanted = [i.upper() for i in args.ids]
    plan, refused = [], []
    for fid in wanted:
        f = by_id.get(fid)
        if not f:
            refused.append((fid, "not in this report"))
            continue
        if f.get("manual_only"):
            refused.append((fid, "manual only - use: %s" % f.get("preferred_command", "the tool's own cleaner")))
            continue
        if not os.path.lexists(f["path"]):
            refused.append((fid, "no longer exists"))
            continue
        why = protected_reason(f["path"])
        if why:
            refused.append((fid, "protected: " + why))
            continue
        tier = f["tier"]
        if f.get("git_worktree"):
            link = read_worktree_link(f["path"])
            if not link or not os.path.isdir(link[0]):
                refused.append((fid, "no longer a linked git worktree"))
                continue
            if args.mode == "quarantine":
                refused.append((fid, "git worktrees are removed by git, which cannot be undone; use auto or delete mode"))
                continue
            if not shutil.which("git"):
                refused.append((fid, "git is not installed"))
                continue
            if tier == "review" and not args.allow_review_delete:
                refused.append((fid, "review-tier worktree: removal is permanent, needs --allow-review-delete"))
                continue
            action = "git-worktree-remove"
        elif f.get("contents_only"):
            action = "delete-contents"
        elif args.mode == "quarantine":
            action = "quarantine"
        elif args.mode == "delete":
            if tier == "review" and not args.allow_review_delete:
                refused.append((fid, "review tier needs --allow-review-delete for permanent delete (or use quarantine)"))
                continue
            action = "delete"
        else:
            action = "delete" if tier == "safe" else "quarantine"
        plan.append((f, action))

    total = sum(f["size_bytes"] for f, _ in plan)
    print("ByteBroom plan (%s):" % ("EXECUTING" if args.yes else "DRY RUN - nothing changed"))
    for f, action in plan:
        print("  %-5s %-19s %10s  %s" % (f["id"], action, f["size"], f["path"]))
    for fid, why in refused:
        print("  %-5s REFUSED             %s" % (fid, why))
    print("  Total selected: %s" % human(total))
    if not args.yes:
        print("\nRe-run with --yes to execute.")
        return 0 if plan else 1
    if not plan:
        return 1

    batch = datetime.now().strftime("%Y%m%d-%H%M%S")
    n = 1
    while (MANIFESTS / (batch + ".json")).exists():  # two runs in the same second
        n += 1
        batch = "%s-%d" % (batch[:15], n)
    entries = []
    before = {d: free_bytes(d) for d in {volume_of(f["path"]) for f, _ in plan}}
    for f, action in plan:
        path, failures, entry = f["path"], [], {"id": f["id"], "original": f["path"], "size_bytes": f["size_bytes"],
                                                 "action": action, "label": f["label"]}
        try:
            if action == "git-worktree-remove":
                link = read_worktree_link(path)
                if not link:
                    raise RuntimeError("no longer a linked git worktree")
                remove_worktree(path, link[1])
            elif action == "delete":
                rm_tree(path, failures)
            elif action == "delete-contents":
                for name in os.listdir(path):
                    rm_tree(os.path.join(path, name), failures)
            else:
                qdir = quarantine_dir_for(path, batch)
                dest = qdir / ("%s_%s" % (f["id"], os.path.basename(path.rstrip("\\/"))))
                shutil.move(path, str(dest))
                entry["quarantined"] = str(dest)
            entry["status"] = "partial" if failures else "ok"
            entry["failed_entries"] = len(failures)
        except Exception as exc:  # keep going with the remaining items
            entry["status"] = "error"
            entry["error"] = "%s: %s" % (type(exc).__name__, exc)
        entries.append(entry)
        note = ""
        if entry["status"] == "partial":
            note = "  (%d entries in use or locked were skipped)" % len(failures)
        elif entry["status"] == "error":
            note = "  " + entry["error"]
        print("  %-5s %-19s %s%s" % (f["id"], action, entry["status"], note))

    freed = sum(max(0, free_bytes(d) - b) for d, b in before.items())
    MANIFESTS.mkdir(parents=True, exist_ok=True)
    manifest = {"batch": batch, "report": str(args.report), "created": datetime.now().isoformat(timespec="seconds"),
                "freed_bytes": freed, "entries": entries}
    (MANIFESTS / (batch + ".json")).write_text(json.dumps(manifest, indent=2), encoding="utf-8")
    print("\nFreed now: %s" % human(freed))
    q = [e for e in entries if e.get("quarantined")]
    if q:
        print("Quarantined %d item(s), %s. They still use disk space until you run `purge`."
              % (len(q), human(sum(e["size_bytes"] for e in q))))
        print("Undo with: clean.py restore --batch %s" % batch)
    print("BATCH: %s" % batch)
    return 0


def load_manifests():
    out = []
    if MANIFESTS.is_dir():
        for p in sorted(MANIFESTS.glob("*.json")):
            try:
                out.append((p, json.loads(p.read_text(encoding="utf-8"))))
            except (OSError, ValueError):
                continue
    return out


def cmd_list(_args):
    any_q = False
    for _p, m in load_manifests():
        live = [e for e in m["entries"] if e.get("quarantined") and os.path.lexists(e["quarantined"])]
        if live:
            any_q = True
            print("Batch %s  (%s)" % (m["batch"], m["created"]))
            for e in live:
                print("  %-5s %10s  %s" % (e["id"], human(e["size_bytes"]), e["original"]))
    if not any_q:
        print("Quarantine is empty.")
    return 0


def cmd_restore(args):
    for p, m in load_manifests():
        if m["batch"] != args.batch:
            continue
        for e in m["entries"]:
            q = e.get("quarantined")
            if not q or not os.path.lexists(q):
                continue
            if os.path.lexists(e["original"]):
                print("  %-5s SKIPPED  something already exists at %s" % (e["id"], e["original"]))
                continue
            os.makedirs(os.path.dirname(e["original"]), exist_ok=True)
            shutil.move(q, e["original"])
            e["status"] = "restored"
            print("  %-5s restored  %s" % (e["id"], e["original"]))
        p.write_text(json.dumps(m, indent=2), encoding="utf-8")
        return 0
    print("No such batch: %s" % args.batch)
    return 1


def cmd_purge(args):
    cutoff = time.time() - args.older_than_days * 86400
    total, items = 0, []
    for p, m in load_manifests():
        if p.stat().st_mtime > cutoff:
            continue
        for e in m["entries"]:
            q = e.get("quarantined")
            if q and os.path.lexists(q):
                items.append((p, m, e))
                total += e["size_bytes"]
    if not items:
        print("Nothing to purge.")
        return 0
    print("Purge %s: %d item(s), %s" % ("EXECUTING" if args.yes else "DRY RUN", len(items), human(total)))
    for _p, m, e in items:
        print("  %s %-5s %10s  %s" % (m["batch"], e["id"], human(e["size_bytes"]), e["original"]))
    if not args.yes:
        print("\nRe-run with --yes to permanently delete these.")
        return 0
    for p, m, e in items:
        failures = []
        rm_tree(e["quarantined"], failures)
        e["status"] = "purged" if not failures else "purge-partial"
        parent = os.path.dirname(e["quarantined"])
        try:
            os.rmdir(parent)
        except OSError:
            pass
        p.write_text(json.dumps(m, indent=2), encoding="utf-8")
    print("Purged.")
    return 0


def main():
    ap = argparse.ArgumentParser(description="ByteBroom cleaner.")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("apply")
    a.add_argument("--report", required=True)
    a.add_argument("--ids", nargs="+", required=True)
    a.add_argument("--mode", choices=["auto", "quarantine", "delete"], default="auto")
    a.add_argument("--allow-review-delete", action="store_true")
    a.add_argument("--yes", action="store_true")
    a.set_defaults(fn=cmd_apply)
    sub.add_parser("list").set_defaults(fn=cmd_list)
    r = sub.add_parser("restore")
    r.add_argument("--batch", required=True)
    r.set_defaults(fn=cmd_restore)
    p = sub.add_parser("purge")
    p.add_argument("--older-than-days", type=float, default=0)
    p.add_argument("--yes", action="store_true")
    p.set_defaults(fn=cmd_purge)
    args = ap.parse_args()
    sys.exit(args.fn(args))


if __name__ == "__main__":
    main()
