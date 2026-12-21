"""Unit tests for src/folders.py: reading folders.toml and placing a chosen folder in the archive."""
import importlib.util, re, tempfile, unittest
from datetime import date
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
spec = importlib.util.spec_from_file_location("folders", SRC / "folders.py")
folders = importlib.util.module_from_spec(spec); spec.loader.exec_module(folders)

TODAY = date(2026, 11, 16)


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.root = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def put(self, rel, text="x"):
        p = self.root / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text, encoding="utf-8")
        return p


class Text(unittest.TestCase):
    def test_years_in_the_document(self):
        text = "Geboren 1.2.1985, Brief vom 3. November 2026, Jahresabrechnung 2025, Zeitraum 2024-10-01"
        self.assertEqual(folders.years_in(text, TODAY), {1985, 2026, 2025, 2024})
        self.assertEqual(folders.years_in("Stand 31.12.25", TODAY), {2025})
        self.assertEqual(folders.years_in("Rechnung Nr. 4711, Betrag 1.234,56, 2.019,00 €, 2019,50 €", TODAY), set())

    def test_checked_year(self):
        self.assertEqual(folders.checked_year(2025, "Auszug für die Steuererklärung 2025, 12.01.2026", TODAY), 2025)
        self.assertEqual(folders.checked_year(2027, "Beitragsrechnung 2027", TODAY), 2027)     # next year's premium
        self.assertEqual(folders.checked_year(2027, "Prämie gültig ab 01.01.2027", TODAY), 2027)  # a date to come
        for year, text, msg in ((None, "2025", "no year from the model"),
                                (2028, "Beitrag 2028", "implausible"),
                                (1949, "seit 1949", "implausible"),
                                (2024, "Jahresabrechnung 2025", "year 2024 from the model is not in the document")):
            with self.subTest(year=year), self.assertRaises(folders.NoYear) as e:
                folders.checked_year(year, text, TODAY)
            self.assertIn(msg, str(e.exception))


FOLDERS_TOML = """
review = "_Prüfen"

[[folder]]
path = "Bank/{year}"
description = "Kontoauszüge und Dividenden der DKB"

[[folder]]
path = "Versicherung"

[[folder]]
path = "/Steuer/{year}/"
description = "Steuerbescheide"
copy_when = "Jahresrechnungen von Versicherungen, Dividendenabrechnungen"
"""


class Archive(Tmp):
    """An archive with the folders of FOLDERS_TOML."""
    def setUp(self):
        super().setUp()
        for d in ("Bank", "Versicherung", "Steuer"): (self.root / d).mkdir()

    def cfg(self, text):
        self.put("Inbox/.ordnig/folders.toml", text)
        return folders.load(self.root / "Inbox/.ordnig/folders.toml", self.root)


class Load(Archive):
    def test_reads_folders(self):
        cfg = self.cfg(FOLDERS_TOML)
        self.assertEqual(cfg.review, "_Prüfen")
        self.assertEqual([f.path for f in cfg.all], ["Bank/{year}", "Versicherung", "Steuer/{year}"])
        tax = cfg.all[2]
        self.assertEqual(tax.copy_when, "Jahresrechnungen von Versicherungen, Dividendenabrechnungen")
        self.assertEqual((cfg.all[1].description, cfg.all[1].copy_when), ("", ""))

    def test_review_folder_default(self):
        self.assertEqual(self.cfg('[[folder]]\npath = "Bank/{year}"\n').review, "_Review")

    def test_missing_file_and_old_rules_stop(self):
        with self.assertRaises(SystemExit) as e:
            folders.load(self.root / "Inbox/.ordnig/folders.toml", self.root)
        self.assertIn("folders.toml missing", str(e.exception))
        self.put("Inbox/.ordnig/rules.toml", "[[rule]]")
        with self.assertRaises(SystemExit) as e:
            self.cfg(FOLDERS_TOML)
        self.assertIn("rules.toml is no longer read", str(e.exception))

    def test_strict_errors_listed_together(self):
        with self.assertRaises(SystemExit) as e:
            self.cfg('typo = 1\nreview = "a/b"\n'
                     '[[folder]]\npath = "not/there"\n'
                     '[[folder]]\npath = "Bank"\nyear = \'(\\d{4})\'\ncolour = "red"\n'
                     '[[folder]]\npath = "Versicherung"\n[[folder]]\npath = "versicherung"\n'
                     '[[folder]]\npath = 2024\n'
                     '[[folder]]\npath = "Steuer/{year}"\ncopy_when = ""\n'
                     '[[folder]]\npath = "{year}/Bank"\n')
        msg = str(e.exception)
        for part in ("unknown keys: typo", "review:", "folder missing: not/there",
                     "folder 2 (Bank): year is no longer read (since 0.13): the model gives the year",
                     "unknown keys: colour", "listed twice", "path missing", "copy_when must be a text",
                     "{year} only possible as the last folder"):
            self.assertIn(part, msg)

    def test_duplicate_keys_broken_toml_and_no_folders_are_errors(self):
        with self.assertRaises(SystemExit) as e:
            self.cfg('[[folder]]\npath = "Bank"\npath = "Versicherung"\n')
        self.assertIn("folders.toml", str(e.exception))
        with self.assertRaises(SystemExit) as e:
            self.cfg('review = "_Review"\n')
        self.assertIn("[[folder]] tables expected", str(e.exception))
        with self.assertRaises(SystemExit):
            self.cfg("- just a list")
        with self.assertRaises(SystemExit) as e:
            self.cfg('folder = ["Bank"]\n')
        self.assertIn("[[folder]] table", str(e.exception))

    def test_old_folders_yaml_stops(self):
        self.put("Inbox/.ordnig/folders.yaml", "folders: []\n")
        with self.assertRaises(SystemExit) as e:
            self.cfg(FOLDERS_TOML)
        self.assertIn("folders.yaml is no longer read (since 0.11)", str(e.exception))


class Place(Archive):
    def setUp(self):
        super().setUp()
        self.cfg = self.cfg(FOLDERS_TOML)

    def test_the_models_year_fills_folder_and_copies(self):
        text = "Jahresabrechnung 2025 vom 05.01.2026"
        self.assertEqual(self.cfg.place("Versicherung", ("Steuer/{year}",), 2025, text, TODAY),
                         ("Versicherung", ["Steuer/2025"]))
        self.assertEqual(self.cfg.place("Bank/{year}", ("Steuer/{year}",), 2025, text, TODAY),
                         ("Bank/2025", ["Steuer/2025"]))

    def test_no_year_folder_needs_no_year(self):
        self.assertEqual(self.cfg.place("Versicherung", (), None, "ohne Datum", TODAY), ("Versicherung", []))

    def test_no_usable_year_stops_placing(self):
        for folder, copies in (("Bank/{year}", ()), ("Versicherung", ("Steuer/{year}",))):
            with self.subTest(folder=folder), self.assertRaises(folders.NoYear):
                self.cfg.place(folder, copies, None, "ohne Datum", TODAY)
        with self.assertRaises(folders.NoYear):
            self.cfg.place("Bank/{year}", (), 2024, "Auszug 2025", TODAY)

    def test_listing_for_the_model(self):
        lines, copies = self.cfg.listing()
        self.assertEqual(lines, ["- Bank/{year}: Kontoauszüge und Dividenden der DKB", "- Versicherung",
                                 "- Steuer/{year}: Steuerbescheide"])
        self.assertEqual(copies, ["- Steuer/{year}: Jahresrechnungen von Versicherungen, Dividendenabrechnungen"])
        self.assertEqual((self.cfg.paths, self.cfg.copy_paths), (["Bank/{year}", "Versicherung", "Steuer/{year}"], ["Steuer/{year}"]))


if __name__ == "__main__":
    unittest.main()
