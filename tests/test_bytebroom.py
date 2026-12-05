"""End-to-end tests for ByteBroom. Standard library only:

    python -m unittest discover -s tests -v

Every test runs the real scripts in a subprocess with the home folder pointed
at a temporary directory, so nothing on the developer's machine is scanned,
quarantined or deleted.
"""
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import importlib.util
import zipfile
from pathlib import Path
from unittest import mock

REPO = Path(__file__).resolve().parent.parent
SCRIPTS = REPO / "scripts"


def load(name):
    spec = importlib.util.spec_from_file_location("bytebroom_" + name, str(SCRIPTS / (name + ".py")))
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def write(path, size=10):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"x" * size)


class Sandbox(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(os.path.realpath(self._tmp.name))
        self.home = self.tmp / "home"
        self.work = self.tmp / "work"
        self.home.mkdir()
        self.work.mkdir()
        self.report = self.tmp / "report.json"
        self.env = dict(os.environ)
        for var in ("HOME", "USERPROFILE"):
            self.env[var] = str(self.home)
        for var in ("LOCALAPPDATA", "APPDATA", "TEMP", "TMP"):
            self.env[var] = str(self.home / "AppData" / var)

    def run_script(self, name, *args):
        return subprocess.run([sys.executable, str(SCRIPTS / name)] + [str(a) for a in args],
                              env=self.env, capture_output=True, text=True)

    def scan(self, *extra):
        r = self.run_script("scan.py", "--roots", self.work, "--no-globals", "--min-mb", "0",
                            "--out", self.report, *extra)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("REPORT:", r.stdout)
        return json.loads(self.report.read_text(encoding="utf-8"))

    def clean(self, *args):
        return self.run_script("clean.py", *args)

    def apply(self, *args):
        return self.clean("apply", "--report", self.report, *args)

    def finding(self, report, path):
        want = os.path.normcase(os.path.normpath(str(path)))
        for f in report["findings"]:
            if os.path.normcase(f["path"]) == want:
                return f
        return None

    def forge_report(self, **finding):
        base = {"id": "F001", "tier": "safe", "label": "forged", "size_bytes": 1, "size": "1 B"}
        base.update(finding)
        self.report.write_text(json.dumps({"findings": [base]}), encoding="utf-8")


class ScanTests(Sandbox):
    def test_markers_decide_what_is_reported(self):
        write(self.work / "app" / "package.json")
        write(self.work / "app" / "node_modules" / "left-pad" / "index.js", 4096)
        write(self.work / "notes" / "node_modules" / "mine.txt")     # no package.json beside it
        write(self.work / "music" / "Library" / "song.mp3")           # not a Unity project
        write(self.work / "game" / "Assets" / "a.txt")
        write(self.work / "game" / "ProjectSettings" / "p.txt")
        write(self.work / "game" / "Library" / "cache.bin", 2048)
        report = self.scan()

        nm = self.finding(report, self.work / "app" / "node_modules")
        self.assertIsNotNone(nm)
        self.assertEqual((nm["rule"], nm["tier"], nm["size_bytes"]), ("node_modules", "safe", 4096))
        self.assertEqual(self.finding(report, self.work / "game" / "Library")["rule"], "unity_library")
        self.assertIsNone(self.finding(report, self.work / "notes" / "node_modules"))
        self.assertIsNone(self.finding(report, self.work / "music" / "Library"))

    def test_venv_needs_its_own_marker(self):
        write(self.work / "p" / ".venv" / "pyvenv.cfg")
        write(self.work / "q" / "env" / "settings.txt")
        report = self.scan()
        self.assertEqual(self.finding(report, self.work / "p" / ".venv")["tier"], "likely")
        self.assertIsNone(self.finding(report, self.work / "q" / "env"))

    def test_large_files_are_review_tier(self):
        write(self.work / "video.mkv", 4096)
        write(self.work / "small.txt", 10)
        report = self.scan("--large-file-mb", "0.002")
        f = self.finding(report, self.work / "video.mkv")
        self.assertEqual((f["rule"], f["tier"]), ("large_file", "review"))
        self.assertIsNone(self.finding(report, self.work / "small.txt"))

    def test_ids_are_ordered_by_size_and_min_mb_filters(self):
        write(self.work / "a" / "package.json")
        write(self.work / "a" / "node_modules" / "x", 1000)
        write(self.work / "b" / "package.json")
        write(self.work / "b" / "node_modules" / "x", 9000)
        report = self.scan()
        self.assertEqual([f["id"] for f in report["findings"]], ["F001", "F002"])
        self.assertEqual(report["findings"][0]["size_bytes"], 9000)
        self.assertEqual(report["totals"]["safe"]["count"], 2)

        r = self.run_script("scan.py", "--roots", self.work, "--no-globals", "--out", self.report)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(self.report.read_text(encoding="utf-8"))["findings"], [])

    def test_scan_changes_nothing(self):
        write(self.work / "app" / "package.json")
        write(self.work / "app" / "node_modules" / "x", 500)
        before = sorted(str(p) for p in self.work.rglob("*"))
        self.scan()
        self.assertEqual(before, sorted(str(p) for p in self.work.rglob("*")))

    def test_missing_root_is_an_error(self):
        r = self.run_script("scan.py", "--roots", self.work / "nope", "--no-globals", "--out", self.report)
        self.assertNotEqual(r.returncode, 0)
        self.assertFalse(self.report.exists())


class DriveTests(Sandbox):
    def test_list_drives_scans_nothing(self):
        r = self.run_script("scan.py", "--list-drives", "--out", self.report)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Disk ", r.stdout)
        self.assertNotIn("REPORT:", r.stdout)
        self.assertFalse(self.report.exists())
        self.assertFalse((self.home / ".bytebroom").exists())

    def test_report_describes_every_drive(self):
        write(self.work / "app" / "package.json")
        write(self.work / "app" / "node_modules" / "x", 4096)
        report = self.scan()
        self.assertTrue(report["disks"])
        for d in report["disks"]:
            for key in ("drive", "kind", "free_bytes", "total_bytes", "used_pct", "scanned"):
                self.assertIn(key, d)
        scanned = [d["drive"] for d in report["disks"] if d["scanned"]]
        self.assertEqual(len(scanned), 1)
        f = report["findings"][0]
        self.assertEqual(f["drive"], scanned[0])
        self.assertEqual(report["by_drive"][f["drive"]]["safe"], report["totals"]["safe"])

    def test_overlapping_roots_report_once(self):
        write(self.work / "sub" / "video.mkv", 4096)
        r = self.run_script("scan.py", "--roots", self.work, self.work / "sub", self.work, "--no-globals",
                            "--min-mb", "0", "--large-file-mb", "0.002", "--out", self.report)
        self.assertEqual(r.returncode, 0, r.stderr)
        report = json.loads(self.report.read_text(encoding="utf-8"))
        self.assertEqual(len(report["findings"]), 1)
        self.assertEqual(len(report["roots"]), 1)

    def test_all_drives_picks_fixed_drives_only(self):
        scan = load("scan")
        a, b, c, n = (str(self.tmp / x) for x in ("a", "b", "c", "n"))
        home = os.path.join(a, "home", "me")
        drives = [{"drive": a, "kind": "fixed"}, {"drive": b, "kind": "fixed"},
                  {"drive": c, "kind": "removable"}, {"drive": n, "kind": "network"}]
        self.assertEqual(scan.pick_roots(None, False, False, drives, home, set()), [home])
        self.assertEqual(sorted(scan.pick_roots(None, True, False, drives, home, set())), [a, b])
        self.assertEqual(sorted(scan.pick_roots(None, True, True, drives, home, set())), [a, b, c])
        self.assertEqual(sorted(scan.pick_roots([n], True, False, drives, home, set())), [a, b, n])

    def test_roots_under_skipped_system_folders_are_kept(self):
        scan = load("scan")
        outer = str(self.tmp / "disk")
        hidden = os.path.join(outer, "mnt", "data")
        sysdirs = {scan.nc(os.path.join(outer, "mnt"))}
        self.assertEqual(sorted(scan.pick_roots([outer, hidden], False, False, [], outer, sysdirs)),
                         [outer, hidden])
        # both roots inside a system folder (a temp dir under /tmp): still merged
        inner = os.path.join(hidden, "sub")
        self.assertEqual(scan.pick_roots([hidden, inner], False, False, [], outer, sysdirs), [hidden])

    def test_drive_of_uses_the_longest_mount(self):
        scan = load("scan")
        outer, inner = str(self.tmp / "m"), str(self.tmp / "m" / "vol")
        drives = [{"drive": outer}, {"drive": inner}]
        self.assertEqual(scan.drive_of(os.path.join(inner, "x", "y"), drives), inner)
        self.assertEqual(scan.drive_of(os.path.join(outer, "volume2", "y"), drives), outer)

    @unittest.skipUnless(os.name == "nt", "drive letters are Windows only")
    def test_top_level_file_on_a_data_drive_is_allowed(self):
        clean = load("clean")
        with mock.patch.dict(os.environ, {"SystemDrive": "C:"}), \
                mock.patch.object(clean.os.path, "isfile", return_value=True), \
                mock.patch.object(clean.os.path, "islink", return_value=False):
            self.assertIsNone(clean.protected_reason("Q:\\old.iso"))
            self.assertIn("drive root", clean.protected_reason("C:\\old.iso"))
            self.assertIn("drive root", clean.protected_reason("Q:\\"))
        with mock.patch.dict(os.environ, {"SystemDrive": "C:"}), \
                mock.patch.object(clean.os.path, "isfile", return_value=False), \
                mock.patch.object(clean.os.path, "islink", return_value=False):
            self.assertIn("drive root", clean.protected_reason("Q:\\folder"))

    def test_volume_of_finds_the_mount(self):
        clean = load("clean")
        target = self.work / "deep" / "file.bin"
        write(target)
        vol = clean.volume_of(str(target))
        self.assertTrue(os.path.isdir(vol))
        self.assertTrue(os.path.normcase(str(target)).startswith(os.path.normcase(vol)))
        self.assertEqual(os.stat(vol).st_dev, os.stat(str(target)).st_dev)


@unittest.skipUnless(shutil.which("git"), "git is not installed")
class WorktreeTests(Sandbox):
    def git(self, *args, cwd=None):
        r = subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@example.com",
                            "-c", "commit.gpgsign=false"] + [str(a) for a in args],
                           cwd=str(cwd or self.repo), env=self.env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def setUp(self):
        super().setUp()
        self.repo = self.work / "repo"
        self.repo.mkdir()
        self.git("init", "-q")
        write(self.repo / "readme.txt")
        write(self.repo / ".gitignore", 0)
        (self.repo / ".gitignore").write_text("build/\n", encoding="utf-8")
        self.git("add", "-A")
        self.git("commit", "-q", "-m", "init")
        self.wt = self.work / "trees" / "feature"
        self.git("worktree", "add", "-q", "-b", "feature", self.wt)
        write(self.wt / "build" / "out.bin", 5000)       # ignored build output

    def scan_wt(self, *extra):
        return self.scan("--worktree-days", "0", *extra)

    def test_clean_worktree_is_reported_once_as_likely(self):
        report = self.scan_wt()
        f = self.finding(report, self.wt)
        self.assertIsNotNone(f)
        self.assertEqual((f["rule"], f["tier"], f["branch"], f["uncommitted"]), ("git_worktree", "likely", "feature", 0))
        self.assertTrue(f["git_worktree"])
        self.assertEqual(os.path.normcase(f["repo"]), os.path.normcase(str(self.repo)))
        self.assertIsNone(self.finding(report, self.repo))               # the main checkout is never a finding
        self.assertEqual([x for x in report["findings"] if x["path"].startswith(str(self.wt) + os.sep)], [])

    def test_recent_or_disabled_worktrees_are_not_reported(self):
        self.assertIsNone(self.finding(self.scan(), self.wt))            # default 30 days
        self.assertIsNone(self.finding(self.scan_wt("--no-worktrees"), self.wt))

    def test_dirty_worktree_is_review_and_git_refuses_to_remove_it(self):
        write(self.wt / "unsaved.txt")
        f = self.finding(self.scan_wt(), self.wt)
        self.assertEqual((f["tier"], f["uncommitted"]), ("review", 1))
        r = self.apply("--ids", f["id"], "--yes")
        self.assertEqual(r.returncode, 1)
        self.assertIn("--allow-review-delete", r.stdout)
        r = self.apply("--ids", f["id"], "--allow-review-delete", "--yes")
        self.assertIn("git refused", r.stdout)
        self.assertTrue((self.wt / "unsaved.txt").exists())

    def test_clean_worktree_is_removed_through_git(self):
        f = self.finding(self.scan_wt(), self.wt)
        r = self.apply("--ids", f["id"])
        self.assertIn("git-worktree-remove", r.stdout)
        self.assertTrue(self.wt.exists())                                # dry run
        r = self.apply("--ids", f["id"], "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.wt.exists())
        self.assertNotIn("feature]", self.git("worktree", "list"))
        self.assertIn("feature", self.git("branch", "--list", "feature"))  # the branch survives
        self.assertTrue((self.repo / "readme.txt").exists())

    def test_detached_commits_on_no_branch_are_review(self):
        self.git("switch", "-q", "--detach", cwd=self.wt)
        self.assertEqual(self.finding(self.scan_wt(), self.wt)["tier"], "likely")   # still on "feature"
        write(self.wt / "new.txt")
        self.git("add", "-A", cwd=self.wt)
        self.git("commit", "-q", "-m", "loose", cwd=self.wt)
        f = self.finding(self.scan_wt(), self.wt)
        self.assertEqual((f["tier"], f["uncommitted"], f["branch"]), ("review", 0, "(detached)"))
        self.assertEqual(self.apply("--ids", f["id"], "--yes").returncode, 1)
        self.assertTrue(self.wt.exists())

    def test_quarantine_mode_refuses_worktrees(self):
        f = self.finding(self.scan_wt(), self.wt)
        r = self.apply("--ids", f["id"], "--mode", "quarantine", "--yes")
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED", r.stdout)
        self.assertTrue(self.wt.exists())

    def test_forged_worktree_flag_cannot_delete_a_normal_folder(self):
        target = self.work / "plain"
        write(target / "data.txt")
        self.forge_report(path=str(target), git_worktree=True)
        r = self.apply("--ids", "F001", "--mode", "delete", "--yes")
        self.assertEqual(r.returncode, 1)
        self.assertIn("no longer a linked git worktree", r.stdout)
        self.assertTrue((target / "data.txt").exists())
        self.forge_report(path=str(self.repo), git_worktree=True)        # the main checkout
        self.assertEqual(self.apply("--ids", "F001", "--mode", "delete", "--yes").returncode, 1)
        self.assertTrue((self.repo / "readme.txt").exists())

    def test_orphaned_worktree_is_review_and_quarantined(self):
        shutil.rmtree(str(self.repo / ".git" / "worktrees"))
        f = self.finding(self.scan_wt(), self.wt)
        self.assertEqual(f["tier"], "review")
        self.assertTrue(f["orphaned"])
        self.assertNotIn("git_worktree", f)
        r = self.apply("--ids", f["id"], "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("quarantine", r.stdout)
        self.assertFalse(self.wt.exists())

    def test_submodule_style_git_file_is_not_a_worktree(self):
        sub = self.work / "super" / "lib"
        write(sub / "code.c", 4096)
        (sub / ".git").write_text("gitdir: ../.git/modules/lib\n", encoding="utf-8")
        self.assertIsNone(self.finding(self.scan_wt(), sub))


class CleanTests(Sandbox):
    def setUp(self):
        super().setUp()
        self.nm = self.work / "app" / "node_modules"
        self.venv = self.work / "py" / ".venv"
        self.big = self.work / "big.iso"
        write(self.work / "app" / "package.json")
        write(self.nm / "pkg" / "index.js", 3000)
        write(self.venv / "pyvenv.cfg", 2000)
        write(self.big, 5000)
        report = self.scan("--large-file-mb", "0.004")
        self.id_nm = self.finding(report, self.nm)["id"]
        self.id_venv = self.finding(report, self.venv)["id"]
        self.id_big = self.finding(report, self.big)["id"]

    def test_dry_run_changes_nothing(self):
        r = self.apply("--ids", self.id_nm, self.id_venv, self.id_big)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("DRY RUN", r.stdout)
        self.assertTrue(self.nm.exists() and self.venv.exists() and self.big.exists())
        self.assertFalse((self.home / ".bytebroom" / "manifests").exists())

    def test_auto_mode_deletes_safe_and_quarantines_the_rest(self):
        r = self.apply("--ids", self.id_nm, self.id_venv, self.id_big, "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.nm.exists() or self.venv.exists() or self.big.exists())
        self.assertTrue((self.work / "app" / "package.json").exists())

        manifests = list((self.home / ".bytebroom" / "manifests").glob("*.json"))
        self.assertEqual(len(manifests), 1)
        entries = {e["id"]: e for e in json.loads(manifests[0].read_text(encoding="utf-8"))["entries"]}
        self.assertEqual(entries[self.id_nm]["action"], "delete")
        self.assertNotIn("quarantined", entries[self.id_nm])
        for fid in (self.id_venv, self.id_big):
            self.assertEqual(entries[fid]["action"], "quarantine")
            self.assertTrue(os.path.exists(entries[fid]["quarantined"]))

    def test_restore_and_purge(self):
        r = self.apply("--ids", self.id_venv, self.id_big, "--yes")
        batch = [l for l in r.stdout.splitlines() if l.startswith("BATCH:")][0].split()[1]
        self.assertIn(batch, self.clean("list").stdout)

        r = self.clean("restore", "--batch", batch)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual((self.venv / "pyvenv.cfg").stat().st_size, 2000)
        self.assertEqual(self.big.stat().st_size, 5000)
        self.assertIn("Quarantine is empty", self.clean("list").stdout)

        self.apply("--ids", self.id_big, "--yes")
        self.assertIn("DRY RUN", self.clean("purge").stdout)
        self.assertNotIn("Quarantine is empty", self.clean("list").stdout)
        self.assertEqual(self.clean("purge", "--yes").returncode, 0)
        self.assertIn("Quarantine is empty", self.clean("list").stdout)
        self.assertFalse(self.big.exists())

    def test_restore_unknown_batch_fails(self):
        self.assertEqual(self.clean("restore", "--batch", "nope").returncode, 1)

    def test_quarantine_mode_keeps_everything_recoverable(self):
        r = self.apply("--ids", self.id_nm, "--mode", "quarantine", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.nm.exists())
        batch = [l for l in r.stdout.splitlines() if l.startswith("BATCH:")][0].split()[1]
        self.clean("restore", "--batch", batch)
        self.assertTrue((self.nm / "pkg" / "index.js").exists())

    def test_review_items_need_an_explicit_flag_for_permanent_delete(self):
        r = self.apply("--ids", self.id_big, "--mode", "delete", "--yes")
        self.assertEqual(r.returncode, 1)
        self.assertIn("REFUSED", r.stdout)
        self.assertTrue(self.big.exists())
        r = self.apply("--ids", self.id_big, "--mode", "delete", "--allow-review-delete", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.big.exists())

    def test_ids_not_in_the_report_are_refused(self):
        r = self.apply("--ids", "F999", "--yes")
        self.assertEqual(r.returncode, 1)
        self.assertIn("not in this report", r.stdout)


class GuardrailTests(Sandbox):
    def assert_refused(self, text, **finding):
        self.forge_report(**finding)
        r = self.apply("--ids", "F001", "--mode", "delete", "--yes")
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn(text, r.stdout)
        self.assertTrue(os.path.lexists(finding["path"]))

    def test_home_folder_and_its_parents_are_refused(self):
        write(self.home / "keep.txt")
        self.assert_refused("home folder", path=str(self.home))
        self.assert_refused("home folder", path=str(self.tmp))

    def test_drive_root_is_refused(self):
        self.assert_refused("drive root", path=os.path.abspath(os.sep))

    def test_git_folders_are_refused(self):
        target = self.work / "repo" / ".git" / "objects"
        write(target / "pack")
        self.assert_refused(".git", path=str(target))

    def test_manual_only_findings_are_refused(self):
        target = self.work / "docker"
        write(target / "disk.vhdx")
        self.assert_refused("manual only", path=str(target), manual_only=True,
                            preferred_command="docker system prune")

    def test_symlinks_are_refused(self):
        real = self.work / "real"
        write(real / "data.txt")
        link = self.work / "link"
        try:
            os.symlink(str(real), str(link), target_is_directory=True)
        except (OSError, NotImplementedError):
            self.skipTest("symlinks not available here")
        self.assert_refused("symlink", path=str(link))
        self.assertTrue((real / "data.txt").exists())

    def test_contents_only_keeps_the_folder(self):
        target = self.work / "temp"
        write(target / "a.tmp")
        write(target / "sub" / "b.tmp")
        self.forge_report(path=str(target), contents_only=True)
        r = self.apply("--ids", "F001", "--yes")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(target.is_dir())
        self.assertEqual(list(target.iterdir()), [])


class RulesTests(unittest.TestCase):
    def test_rules_file_is_consistent(self):
        rules = json.loads((SCRIPTS / "rules.json").read_text(encoding="utf-8"))
        ids = [r["id"] for r in rules["project_artifacts"] + rules["global_caches"]]
        self.assertEqual(len(ids), len(set(ids)), "duplicate rule id")
        for r in rules["project_artifacts"] + rules["global_caches"]:
            self.assertIn(r["tier"], ("safe", "likely", "review"), r["id"])
            for key in ("label", "reason"):
                self.assertTrue(r.get(key), "%s needs %s" % (r["id"], key))
        for r in rules["project_artifacts"]:
            self.assertTrue(r["names"], r["id"])
        for r in rules["global_caches"]:
            self.assertTrue(r["paths"], r["id"])
            self.assertLessEqual(set(r["paths"]), {"windows", "darwin", "linux"}, r["id"])
            if r.get("manual_only"):
                self.assertTrue(r.get("preferred_command"), "%s is manual_only without a command" % r["id"])


class PackagingTests(Sandbox):
    def test_install_copies_only_the_skill(self):
        dest = self.tmp / "skills"
        r = self.run_script("install.py", "--dest", dest)
        self.assertEqual(r.returncode, 0, r.stderr)
        skill = dest / "bytebroom"
        for rel in ("SKILL.md", "scripts/scan.py", "scripts/clean.py", "scripts/rules.json",
                    "references/install.md"):
            self.assertTrue((skill / rel).is_file(), rel)
        for rel in (".git", ".github", "tests", "tools", "dist"):
            self.assertFalse((skill / rel).exists(), rel)

    def test_package_builds_a_skill_archive(self):
        out = self.tmp / "bytebroom.skill"
        r = subprocess.run([sys.executable, str(REPO / "tools" / "package.py"), "--out", str(out)],
                           capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        with zipfile.ZipFile(out) as z:
            names = set(z.namelist())
        self.assertIn("bytebroom/SKILL.md", names)
        self.assertIn("bytebroom/scripts/clean.py", names)
        self.assertFalse([n for n in names if n.startswith(("bytebroom/tests", "bytebroom/.git"))])


if __name__ == "__main__":
    unittest.main()
