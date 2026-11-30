"""Unit tests for src/versions.py: the names of archival copies and the way back to the document."""
import importlib.util, random, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
spec = importlib.util.spec_from_file_location("versions", SRC / "versions.py")
versions = importlib.util.module_from_spec(spec); spec.loader.exec_module(versions)


def all_copy_names(src: Path):
    """Every name run may give a copy of src (see migrate.plan)."""
    ext = src.suffix.lower().lstrip(".")
    names = [p.name for p in versions.pdf_copy_names(src)]
    if ext in versions.ODF_FOR:
        names += [p.name for p in versions.copy_names(src, versions.ODF_FOR[ext])]
    return names


class Names(unittest.TestCase):
    def test_copy_names_in_order(self):
        self.assertEqual([p.name for p in versions.copy_names(Path("a/brief.doc"), "odt")], ["brief.odt", "brief.doc.odt"])
        self.assertEqual([p.name for p in versions.pdf_copy_names(Path("scan.PDF"))], ["scan_pdfa.pdf", "scan.PDF_pdfa.pdf"])
        self.assertEqual([p.name for p in versions.pdf_copy_names(Path("s.tif"))], ["s.pdf", "s.tif.pdf"])

    def test_pdfa_copy(self):
        self.assertTrue(versions.is_pdfa_copy("Scan_PDFA.pdf"))
        self.assertFalse(versions.is_pdfa_copy("scan.pdf"))

    def test_document_of(self):
        for n in ("x.doc", "x.odt", "x.pdf", "x_pdfa.pdf", "X.doc.odt", "x.pdf_pdfa.pdf", "x.tif.pdf"):
            self.assertEqual(versions.document_of(n), "x", n)
        self.assertEqual(versions.document_of("Brief 2004.03.01.doc"), "brief 2004.03.01")
        self.assertEqual(versions.document_of("notes.xyz"), "notes.xyz")      # unknown extension stays

    def test_preference(self):
        names = ["x.doc", "x.pdf", "x_pdfa.pdf", "x.odt", "x.jpg"]
        self.assertEqual(sorted(names, key=versions.preference), ["x_pdfa.pdf", "x.pdf", "x.odt", "x.doc", "x.jpg"])
        self.assertEqual(versions.preference("x.jpg"), len(versions.PREFER))


class RoundTrip(unittest.TestCase):
    """Property: every copy run names is recognised by sort as a version of its original."""
    def test_copies_belong_to_their_document(self):
        rng = random.Random(20261129)
        exts = sorted(versions.ODF_FOR) + sorted(versions.ODF) + ["pdf", "PDF"] + sorted(versions.IMAGES)
        alphabet = "abcXYZ äöü 0123456789._-"
        for _ in range(3000):
            stem = "".join(rng.choice(alphabet) for _ in range(rng.randint(1, 12))).strip(".") or "a"
            if rng.random() < 0.2:
                stem += rng.choice(["_pdfa", ".pdf", ".doc", ".2004"])
            src = Path(f"{stem}.{rng.choice(exts)}")
            doc = versions.document_of(src.name)
            for name in all_copy_names(src):
                self.assertEqual(versions.document_of(name), doc, f"{src.name} -> {name}")


if __name__ == "__main__":
    unittest.main()
