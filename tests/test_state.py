"""Unit tests for src/state.py: lock, format version, exit codes."""
import importlib.util, json, os, subprocess, sys, tempfile, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
spec = importlib.util.spec_from_file_location("state", SRC / "state.py")
state = importlib.util.module_from_spec(spec); spec.loader.exec_module(state)

OPEN = """import importlib.util, pathlib, sys
spec = importlib.util.spec_from_file_location("state", sys.argv[1])
state = importlib.util.module_from_spec(spec); spec.loader.exec_module(state)
state.open_state(pathlib.Path(sys.argv[2]))
"""
HOLD = OPEN + 'print("locked", flush=True); sys.stdin.read()\n'


class State(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.folder = Path(self.dir.name) / ".ordnig"

    def tearDown(self):
        self.dir.cleanup()

    def open_in_child(self):
        """open_state in a second process: POSIX locks belong to the process."""
        return subprocess.run([sys.executable, "-I", "-c", OPEN,
                               str(SRC / "state.py"), str(self.folder)], capture_output=True, text=True)

    def test_writes_format_and_holder(self):
        state.open_state(self.folder)
        self.assertEqual(json.loads((self.folder / "version.json").read_text())["format"], state.FORMAT)
        self.assertIn("PID", (self.folder / "lock").read_text())

    def test_second_process_is_refused_while_locked(self):
        holder = subprocess.Popen([sys.executable, "-I", "-c", HOLD, str(SRC / "state.py"), str(self.folder)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            r = self.open_in_child()
            self.assertEqual(r.returncode, state.LOCKED)
            self.assertIn("another ordnig run", r.stderr)
        finally:
            holder.stdin.close(); holder.wait(10); holder.stdout.close()
        self.assertEqual(self.open_in_child().returncode, 0)     # released when the holder ends

    def test_newer_or_broken_format_stops_with_setup_code(self):
        self.folder.mkdir()
        for content in (json.dumps({"format": state.FORMAT + 1}), "broken"):
            (self.folder / "version.json").write_text(content)
            r = self.open_in_child()
            self.assertEqual(r.returncode, state.SETUP, r.stderr)
        self.assertIn("unreadable", r.stderr)

    def test_older_format_is_migrated_step_by_step(self):
        self.folder.mkdir()
        old = state.FORMAT - 1
        (self.folder / "version.json").write_text(json.dumps({"format": old}))
        done = []
        state.MIGRATIONS[old] = lambda f, root: done.append(f)
        try:
            state.check_format(self.folder)
        finally:
            del state.MIGRATIONS[old]
        self.assertEqual(done, [self.folder])
        self.assertEqual(json.loads((self.folder / "version.json").read_text())["format"], state.FORMAT)

    def test_run_maps_messages_to_setup_code(self):
        for main, code in ((lambda: None, 0), (lambda: state.REVIEW, 4), (lambda: sys.exit("Archive missing"), 2)):
            with self.assertRaises(SystemExit) as e:
                state.run(main)
            self.assertEqual(e.exception.code, code)


class LogPaths(unittest.TestCase):
    """The conversion log stores paths relative to the archive, not container paths."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.root = Path(self.dir.name) / "archive"

    def tearDown(self):
        self.dir.cleanup()

    def test_rel_and_abs(self):
        self.assertEqual(state.to_rel(str(self.root / "a" / "b.pdf"), self.root), "a/b.pdf")
        self.assertEqual(state.to_rel("/elsewhere/b.pdf", self.root), "/elsewhere/b.pdf")
        self.assertEqual(state.to_rel("", self.root), "")
        self.assertEqual(state.to_abs("a/b.pdf", self.root), str(self.root / "a" / "b.pdf"))
        self.assertEqual(state.to_abs("/old/b.pdf", self.root), "/old/b.pdf")


class NoMigration(unittest.TestCase):
    """Before production nothing is migrated: old state folders are refused, not rewritten."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.folder = Path(self.dir.name) / ".ordnig"
        self.folder.mkdir()

    def tearDown(self):
        self.dir.cleanup()

    def test_older_format_without_migration_stops(self):
        (self.folder / "version.json").write_text(json.dumps({"format": 1}))
        with self.assertRaises(SystemExit) as e:
            state.check_format(self.folder)
        self.assertEqual(e.exception.code, state.SETUP)

    def test_german_state_files_stop(self):
        (self.folder / "regeln.toml").write_text("")
        with self.assertRaises(SystemExit) as e:
            state.open_state(self.folder)
        self.assertEqual(e.exception.code, state.SETUP)


class Mounts(unittest.TestCase):
    """A lock on SMB with nobrl only works on this machine: warn."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.m = Path(self.dir.name) / "mounts"

    def tearDown(self):
        self.dir.cleanup()

    def warns(self, line, path="/archive/home/Inbox/.ordnig/lock"):
        self.m.write_text("overlay / overlay rw,relatime 0 0\n" + line + "\n")
        return state.warn_local_lock(Path(path), str(self.m))

    def test_nobrl_warns(self):
        self.assertTrue(self.warns("//nas/home /archive/home cifs rw,vers=3.1.1,nobrl,cache=strict 0 0"))

    def test_cifs_with_locks_local_disk_and_other_mounts_do_not(self):
        self.assertFalse(self.warns("//nas/home /archive/home cifs rw,vers=3.1.1,cache=strict 0 0"))
        self.assertFalse(self.warns("/dev/sda1 /archive/home ext4 rw,nobrl 0 0"))
        self.assertFalse(self.warns("//nas/home /archive/homes cifs rw,nobrl 0 0"))   # prefix, not parent

    def test_longest_mount_point_wins_and_escapes(self):
        self.m.write_text("//nas/a /archive cifs rw,nobrl 0 0\n/dev/sdb /archive/my\\040home ext4 rw 0 0\n")
        self.assertEqual(state.mount_of(Path("/archive/my home/x"), str(self.m))[0], "ext4")
        self.assertEqual(state.mount_of(Path("/archive/other"), str(self.m))[0], "cifs")
        self.m.write_text("/dev/sdb /archive/Dokumente\\040Ü ext4 rw 0 0\n")
        self.assertEqual(state.mount_of(Path("/archive/Dokumente Ü/x"), str(self.m))[0], "ext4")


class Location(unittest.TestCase):
    """The inbox is <archive>/Inbox or --inbox, never searched for; .ordnig lives in it."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.root = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def test_default_or_parameter(self):
        self.assertEqual(state.state_dir(self.root), (self.root / "Inbox/.ordnig").resolve())
        self.assertEqual(state.inbox_dir(self.root, self.root / "home/Post"), (self.root / "home/Post").resolve())

    def test_no_search(self):
        (self.root / "home/00_Eingang/.ordnig").mkdir(parents=True)                # not found by its state
        self.assertEqual(state.inbox_dir(self.root), (self.root / "Inbox").resolve())

    def test_missing_inbox_is_not_created(self):
        with self.assertRaises(SystemExit) as e:
            state.need_inbox(self.root / "Inbox")
        self.assertEqual(e.exception.code, state.SETUP)
        self.assertFalse((self.root / "Inbox").exists())


class Logs(unittest.TestCase):
    """State is the only module that knows the files in .ordnig: logs through its interface."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.root = Path(self.dir.name).resolve() / "archive"
        (self.root / "Inbox").mkdir(parents=True); (self.root / "docs").mkdir()
        self.st = state.State(self.root)

    def tearDown(self):
        self.dir.cleanup()

    def row(self, src, target, action="pdfa", status="ok"):
        return dict(source=str(self.root / src), action=action, target=str(self.root / target) if target else "",
                    status=status, pdfa="2u", note="", time="2026-11-29 10:00:00", seconds="1.0")

    def test_run_log_relative_on_disk_absolute_for_the_run(self):
        self.st.open()
        (self.root / "docs/a.pdf").write_text("x")
        with self.st.run_log_writer() as put:
            put(self.row("docs/a.doc", "docs/a.odt", "odf"))
            put(self.row("docs/a.doc", "docs/a.pdf"))
            put(self.row("docs/a.doc", "docs/a.pdf"))                  # newer row for the same copy
            put(self.row("docs/b.doc", "", status="error"))
        text = self.st.run_log.read_text()
        self.assertTrue(text.startswith(",".join(state.RUN_FIELDS) + "\n"))
        self.assertNotIn(str(self.root), text)
        self.assertEqual(self.st.run_rows()[0]["source"], str(self.root / "docs/a.doc"))
        self.assertEqual(self.st.converted(), {"docs/a.doc": ["a.pdf"]})          # existing copies, once
        done, generated = self.st.done_and_generated()
        self.assertEqual(done, {str(self.root / "docs/a.doc")})
        self.assertEqual(generated, {str(self.root / "docs/a.odt"), str(self.root / "docs/a.pdf")})

    def test_readers_refuse_logs_of_another_version(self):
        self.st.dir.mkdir()
        self.st.run_log.write_text("source,action,target,status,pdfa,note,time\n/a.doc,pdfa,/a.pdf,ok,2u,x,t\n")
        self.st.sort_log.write_text("time,file,status,to,copies,source,reason\n")
        for read in (self.st.converted, self.st.done_and_generated, self.st.sort_copies, self.st.check_sort_log):
            with self.assertRaises(SystemExit) as e:
                read()
            self.assertEqual(e.exception.code, state.SETUP, read.__name__)

    def test_sort_log_and_sort_copies(self):
        self.st.open()
        self.st.check_sort_log()                                        # no log yet: fine
        rows = [dict(time="t1", file="a.pdf", status="filed", to="Bank/a.pdf", copies=["Tax/a.pdf", "X/a.pdf"],
                     source="model 0.90: x", reason="", sha256="ab"),
                dict(time="t1", file="b.pdf", status="review", to="_Review/b.pdf", copies=[], source="",
                     reason="unsure", sha256="")]
        self.st.append_sort(rows[:1]); self.st.append_sort(rows[1:])
        lines = self.st.sort_log.read_text().splitlines()
        self.assertEqual((lines[0], len(lines)), (",".join(state.SORT_FIELDS), 3))
        self.assertIn("Tax/a.pdf | X/a.pdf", lines[1])
        self.assertEqual(self.st.sort_copies(), {"ab": 3})

    def test_nothing_there_yet(self):
        self.assertEqual((self.st.run_rows(), self.st.converted(), self.st.sort_copies()), ([], {}, {}))
        self.assertFalse(self.st.dir.exists())                          # readers create nothing


class Baseline(unittest.TestCase):
    """The checksum baseline is stored like all state: under the lock, format checked."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); d = Path(self.dir.name).resolve()
        self.root, self.manifest = d / "archive", d / "manifest.sha256"
        (self.root / "Inbox").mkdir(parents=True)
        self.manifest.write_text("0" * 64 + "  docs/a.txt\n")

    def tearDown(self):
        self.dir.cleanup()

    def cli(self, *args):
        return subprocess.run([sys.executable, "-I", str(SRC / "state.py"), *args], capture_output=True, text=True)

    def test_stored_with_format_and_lock(self):
        r = self.cli("store-baseline", str(self.root), str(self.manifest))
        self.assertEqual(r.returncode, 0, r.stderr)
        folder = self.root / "Inbox/.ordnig"
        self.assertEqual((folder / "manifest.sha256").read_text(), self.manifest.read_text())
        self.assertTrue((folder / "version.json").exists() and (folder / "lock").exists())
        self.assertEqual(self.cli("baseline", str(self.root)).stdout.strip(), str(folder / "manifest.sha256"))

    def test_refused_for_old_state_missing_inbox_and_lock(self):
        folder = self.root / "Inbox/.ordnig"; folder.mkdir()
        (folder / "regeln.toml").write_text("")
        self.assertEqual(self.cli("store-baseline", str(self.root), str(self.manifest)).returncode, state.SETUP)
        self.assertFalse((folder / "manifest.sha256").exists())
        r = self.cli("store-baseline", str(self.root), str(self.manifest), "--inbox", str(self.root / "Post"))
        self.assertEqual(r.returncode, state.SETUP)
        self.assertFalse((self.root / "Post").exists())
        (folder / "regeln.toml").unlink()
        holder = subprocess.Popen([sys.executable, "-I", "-c", HOLD, str(SRC / "state.py"), str(folder)],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "locked")
            self.assertEqual(self.cli("store-baseline", str(self.root), str(self.manifest)).returncode, state.LOCKED)
        finally:
            holder.stdin.close(); holder.wait(10); holder.stdout.close()

    @unittest.skipIf(os.geteuid() == 0, "root may write anywhere")
    def test_read_only_inbox(self):
        (self.root / "Inbox").chmod(0o555)
        try:
            r = self.cli("store-baseline", str(self.root), str(self.manifest))
        finally:
            (self.root / "Inbox").chmod(0o755)
        self.assertEqual(r.returncode, state.SETUP)
        self.assertIn("read-only", r.stderr)


if __name__ == "__main__":
    unittest.main()
