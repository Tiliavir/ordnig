"""Unit tests for src/text.py through its interface (read, best). Fixtures are built with the
standard library; PDF, OCR and LibreOffice need the image's tools (tests/smoke.sh)."""
import importlib.util, shutil, tempfile, unittest, zipfile
from email.message import EmailMessage
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
spec = importlib.util.spec_from_file_location("text", SRC / "text.py")
text = importlib.util.module_from_spec(spec); spec.loader.exec_module(text)

LETTER = "Sehr geehrte Damen und Herren, anbei erhalten Sie Ihre Beitragsrechnung für die Hausratversicherung"


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.root = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def put(self, name, data):
        p = self.root / name
        p.write_bytes(data.encode("utf-8") if isinstance(data, str) else data)
        return p

    def zipped(self, name, members):
        p = self.root / name
        with zipfile.ZipFile(p, "w") as z:
            for n, data in members.items():
                z.writestr(n, data)
        return p


class Read(Tmp):
    def test_plain_text_normalised(self):
        self.assertEqual(text.read(self.put("a.txt", f"  {LETTER}\n\n\tEnde  "), "deu"), f"{LETTER} Ende")

    def test_cp1252_text(self):
        self.assertIn("für", text.read(self.put("a.txt", LETTER.encode("cp1252")), "deu"))

    def test_html_without_tags_and_entities(self):
        got = text.read(self.put("a.html", f"<html><body><p>{LETTER} &amp; mehr</p></body></html>"), "deu")
        self.assertEqual(got, f"{LETTER} & mehr")

    def test_email_head_and_body(self):
        for subtype in ("plain", "html"):
            msg = EmailMessage()
            msg["Subject"], msg["From"] = "Ihre Rechnung", "service@example.org"
            msg.set_content(f"<p>{LETTER}</p>" if subtype == "html" else LETTER, subtype=subtype)
            got = text.read(self.put(f"{subtype}.eml", msg.as_bytes()), "deu")
            self.assertTrue(got.startswith("Ihre Rechnung service@example.org"), got)
            self.assertIn(LETTER, got)
            self.assertNotIn("<p>", got)

    def test_odf_flat_odf_and_ooxml(self):
        para = f"<text:p>{LETTER}</text:p><text:p>Zweiter Absatz</text:p>"
        files = [self.zipped("a.odt", {"content.xml": f"<office:document-content>{para}</office:document-content>"}),
                 self.put("a.fodt", f"<office:document>{para}</office:document>"),
                 self.zipped("a.docx", {"word/document.xml": f"<w:document><w:p>{LETTER}</w:p><w:p>Zweiter Absatz</w:p></w:document>"}),
                 self.zipped("a.pptx", {"ppt/slides/slide2.xml": "<a:p>Zweiter Absatz</a:p>",
                                        "ppt/slides/slide1.xml": f"<a:p>{LETTER}</a:p>"})]
        for f in files:
            self.assertEqual(text.read(f, "deu"), f"{LETTER} Zweiter Absatz", f.name)

    def test_cut_to_max_chars(self):
        self.assertEqual(len(text.read(self.put("a.txt", LETTER * 200), "deu")), text.MAX_CHARS)

    def test_no_text(self):
        for f in (self.put("kurz.txt", "Hallo Welt"), self.put("zahlen.txt", "12 34 56 78 90 12 34 56 78 90")):
            with self.assertRaises(text.NoText):
                text.read(f, "deu")

    def test_unreadable_with_reason(self):
        cases = {self.put("x.zip", "PK"): "format .zip is not read",
                 self.put("README", LETTER): "format .(no extension) is not read",
                 self.put("broken.docx", "no zip"): "broken .docx file",
                 self.zipped("empty.docx", {"other.xml": "<x/>"}): "broken .docx file",
                 self.put("charset.eml", f'Subject: x\nContent-Type: text/plain; charset="x-bogus"\n\n{LETTER}\n'):
                     "unknown encoding"}
        for f, reason in cases.items():
            with self.assertRaises(text.Unreadable) as cm:
                text.read(f, "deu")
            self.assertNotIsInstance(cm.exception, text.NoText)
            self.assertIn(reason, str(cm.exception), f.name)

    def test_missing_file_is_unreadable(self):
        with self.assertRaises(text.Unreadable):
            text.read(self.root / "gone.txt", "deu")


class Best(Tmp):
    def test_first_version_with_text_in_the_given_order(self):
        short, good, later = self.put("a.txt", "kurz"), self.put("a.html", LETTER), self.put("b.txt", "Anders " + LETTER)
        self.assertEqual(text.best([short, good, later], "deu"), (good, LETTER))

    def test_no_ocr_and_skips_unreadable(self):
        scan, broken, odt = self.put("a.tif", b"II*\x00"), self.put("a.docx", "no zip"), \
            self.zipped("a.odt", {"content.xml": f"<text:p>{LETTER}</text:p>"})
        self.assertEqual(text.best([scan, broken, odt], "deu"), (odt, LETTER))
        self.assertEqual(text.best([scan, broken], "deu"), (None, ""))
        self.assertEqual(text.best([], "deu"), (None, ""))


@unittest.skipUnless(shutil.which("gs"), "Ghostscript only in the image (tests/smoke.sh)")
class Pdf(Tmp):
    def test_text_pdf(self):
        ps = self.put("a.ps", f"%!PS\n/Helvetica findfont 12 scalefont setfont 72 720 moveto ({LETTER}) show showpage\n")
        pdf = self.root / "a.pdf"
        text._run(["gs", "-q", "-dNOPAUSE", "-dBATCH", "-sDEVICE=pdfwrite", "-o", str(pdf), str(ps)])
        self.assertIn("Hausratversicherung", text.read(pdf, "deu"))


if __name__ == "__main__":
    unittest.main()
