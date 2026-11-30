"""Unit tests for src/report.py: console tables, the tree and the Markdown report."""
import importlib.util, tempfile, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
spec = importlib.util.spec_from_file_location("report", SRC / "report.py")
report = importlib.util.module_from_spec(spec); spec.loader.exec_module(report)


class Numbers(unittest.TestCase):
    def test_formats(self):
        self.assertEqual((report.size(0), report.size(1536)), ("0 B", "1.5 KB"))
        self.assertEqual(report.num(1234567), "1,234,567")
        self.assertEqual((report.duration(65), report.duration(3725)), ("1:05 min", "1:02:05"))
        self.assertEqual((report.files_word(1), report.files_word(2)), ("1 file", "2 files"))


class Table(unittest.TestCase):
    def test_two_columns(self):
        self.assertEqual(report.table_lines("Run", [("Files", 3), None, ("Errors", 0)]), [
            "┌────────┬───┐", "│ Run    │   │", "├────────┼───┤", "│ Files  │ 3 │",
            "├────────┼───┤", "│ Errors │ 0 │", "└────────┴───┘"])

    def test_three_columns_right_aligned(self):
        lines = report.table_lines("Check", [("Files in total", "12", "1.5 KB")])
        self.assertEqual(lines[1], "│ Check          │    │        │")
        self.assertEqual(lines[3], "│ Files in total │ 12 │ 1.5 KB │")


class Tree(unittest.TestCase):
    def test_default_counts_files(self):
        out = report.tree("archive", {"A/x.doc": "→ x.odt", "b.pdf": "→ b_pdfa.pdf"})
        self.assertEqual(out, ["archive/  —  2 files", "├── A/  —  1 file", "│   └── x.doc  → x.odt",
                               "└── b.pdf  → b_pdfa.pdf"])
        self.assertEqual(report.tree("a", {"x": "n"})[0], "a/  —  1 file")

    def test_folder_note_and_empty_folders(self):
        seen = {}
        def note(rel, below):
            seen[rel] = sorted(below); return f"{len(below)}"
        out = report.tree("r", {"a/b/c.txt": "c", "a/d.txt": "d"}, note, folders=["a/empty", "."])
        self.assertEqual(out, ["r/  —  2", "└── a/  —  2", "    ├── b/  —  1", "    │   └── c.txt  c",
                               "    ├── empty/  —  0", "    └── d.txt  d"])
        self.assertEqual(seen["a/b"], ["a/b/c.txt"])


class Markdown(unittest.TestCase):
    def test_tree_then_summary(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "sub/r.md"
            report.write_markdown(p, "Conversion", "/archive", ["archive/"], [("Files", 2), None], ["note", ""], ["## More"])
            text = p.read_text()
        self.assertLess(text.index("## Tree"), text.index("## Summary"))
        self.assertIn("| Files | 2 |", text); self.assertIn("- note\n", text); self.assertTrue(text.endswith("## More\n"))
        report.write_markdown(None, "x", "/", [], [], [])          # no path: nothing written


if __name__ == "__main__":
    unittest.main()
