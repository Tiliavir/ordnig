"""Unit tests for src/archive.py: the one walk that check, run and sort share."""
import importlib.util, tempfile, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
spec = importlib.util.spec_from_file_location("archive", SRC / "archive.py")
archive = importlib.util.module_from_spec(spec); spec.loader.exec_module(archive)


class Names(unittest.TestCase):
    def test_ext(self):
        self.assertEqual([archive.ext_of(n) for n in ("a.PDF", "a.tar.gz", "README", ".profile", ".x.doc", "a.")],
                         ["pdf", "gz", "", "", "doc", ""])

    def test_temp(self):
        self.assertTrue(all(archive.is_temp(n) for n in ("~$brief.doc", ".~lock.a.odt#", "._a.pdf")))
        self.assertFalse(archive.is_temp("brief.doc"))


class Walk(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.root = Path(self.dir.name)
        for f in ("b/2.txt", "b/1.txt", "a.txt", "home/Inbox/new.txt", "home/Inbox/.ordnig/folders.yaml",
                  "#recycle/x.txt", "@eaDir/x.txt", ".snapshot/x.txt", ".hidden/x.txt", "@mine/x.txt",
                  "Old/x.txt"):
            p = self.root / f; p.parent.mkdir(parents=True, exist_ok=True); p.write_text("x")

    def tearDown(self):
        self.dir.cleanup()

    def rel(self, **kw):
        return [str(p.relative_to(self.root)) for d, _, names in archive.walk(self.root, **kw) for p in (d / n for n in names)]

    def test_system_folders_and_inbox_are_left_out_sorted(self):
        self.assertEqual(self.rel(inbox=self.root / "home/Inbox"),
                         ["a.txt", ".hidden/x.txt", "@mine/x.txt", "Old/x.txt", "b/1.txt", "b/2.txt"])

    def test_without_inbox_the_inbox_is_part_of_it(self):
        self.assertIn("home/Inbox/new.txt", self.rel())
        self.assertNotIn("home/Inbox/.ordnig/folders.yaml", self.rel())      # state never

    def test_inbox_equal_to_the_archive_is_not_skipped(self):
        self.assertIn("a.txt", self.rel(inbox=self.root))

    def test_ignore_and_hidden_for_learning(self):
        self.assertEqual(self.rel(inbox=self.root / "home/Inbox", ignore=["Old"], hidden=False),
                         ["a.txt", "b/1.txt", "b/2.txt"])

    def test_files_and_inside(self):
        self.assertEqual(len(list(archive.files(self.root, self.root / "home/Inbox"))), 6)
        inbox = self.root / "home/Inbox"
        self.assertTrue(archive.inside(inbox / "x/y.txt", {inbox}))
        self.assertFalse(archive.inside(self.root / "home/Inboxes/y.txt", {inbox}))
        self.assertEqual(archive.skipped(self.root, self.root / "missing"), set())


if __name__ == "__main__":
    unittest.main()
