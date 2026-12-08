"""Unit tests for src/sort.py (no external tools: text files only; the model is a stub)."""
import contextlib, csv, importlib.util, io, json, sys, tempfile, unittest
from datetime import date
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
spec = importlib.util.spec_from_file_location("sort", SRC / "sort.py")
sort = importlib.util.module_from_spec(spec); spec.loader.exec_module(sort)

TODAY = date(2026, 11, 16)
DKB = "Deutsche Kreditbank AG Kontoauszug Girokonto Buchungen Lastschrift Gutschrift Saldo Kontonummer 1234567"
Answer = sort.llm.Answer
RV = "R+V Versicherung Hausratversicherung Versicherungsschein Beitragsrechnung Versicherungsnummer 7766554 Ihre Police Schaden"


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.root = Path(self.dir.name)

    def tearDown(self):
        self.dir.cleanup()

    def put(self, rel, text="x"):
        p = self.root / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text, encoding="utf-8")
        return p


class Text(unittest.TestCase):
    def test_year_is_newest_date_not_in_future(self):
        text = "Geboren 1.2.1985, Brief vom 3. November 2026, fällig 01.12.2026, Zeitraum 2025-10-01"
        self.assertEqual(sort.year_of(text, TODAY), 2026)
        self.assertIsNone(sort.year_of("Rechnung Nr. 4711, Betrag 1.234,56", TODAY))
        self.assertEqual(sort.year_of("Stand 31.12.25", TODAY), 2025)

    def test_year_pattern_wins(self):
        rx = sort.re.compile(r"Veranlagungszeitraum\s+(\d{4})")
        self.assertEqual(sort.year_of("Bescheid vom 03.11.2026 Veranlagungszeitraum 2025", TODAY, rx), 2025)
        self.assertIsNone(sort.year_of("Bescheid vom 03.11.2026", TODAY, rx))


FOLDERS_YAML = """
review: _Prüfen
folders:
  - path: Bank/{year}
    description: Kontoauszüge und Dividenden der DKB
  - path: Versicherung
  - path: /Steuer/{year}/
    description: Steuerbescheide
    year: 'Veranlagungszeitraum (\\d{4})'
    copy_when: Jahresrechnungen von Versicherungen, Dividendenabrechnungen
"""


class Folders(Tmp):
    """An archive with the folders of FOLDERS_YAML."""
    def setUp(self):
        super().setUp()
        for d in ("Bank", "Versicherung", "Steuer"): (self.root / d).mkdir()

    def cfg(self, text):
        self.put("Inbox/.ordnig/folders.yaml", text)
        return sort.load_config(self.root / "Inbox/.ordnig/folders.yaml", self.root)


class Config(Folders):

    def test_reads_folders(self):
        cfg = self.cfg(FOLDERS_YAML)
        self.assertEqual(cfg["review"], "_Prüfen")
        self.assertEqual([f["path"] for f in cfg["folders"]], ["Bank/{year}", "Versicherung", "Steuer/{year}"])
        tax = cfg["folders"][2]
        self.assertEqual((tax["copy_when"], tax["year"].pattern),
                         ("Jahresrechnungen von Versicherungen, Dividendenabrechnungen", r"Veranlagungszeitraum (\d{4})"))
        self.assertEqual((cfg["folders"][1]["description"], cfg["folders"][1]["year"]), ("", None))

    def test_review_folder_default(self):
        self.assertEqual(self.cfg("folders:\n  - path: Bank/{year}\n")["review"], "_Review")

    def test_missing_file_and_old_rules_stop(self):
        with self.assertRaises(SystemExit) as e:
            sort.load_config(self.root / "Inbox/.ordnig/folders.yaml", self.root)
        self.assertIn("folders.yaml missing", str(e.exception))
        self.put("Inbox/.ordnig/rules.toml", "[[rule]]")
        with self.assertRaises(SystemExit) as e:
            self.cfg(FOLDERS_YAML)
        self.assertIn("rules.toml is no longer read", str(e.exception))

    def test_strict_errors_listed_together(self):
        with self.assertRaises(SystemExit) as e:
            self.cfg("typo: 1\nreview: a/b\nfolders:\n"
                     "  - path: not/there\n"
                     "  - path: Bank\n    year: '(\\d{4})'\n    colour: red\n"
                     "  - path: Versicherung\n  - path: versicherung\n"
                     "  - path: 2024\n"
                     "  - path: Steuer/{year}\n    year: 'no group'\n    copy_when: ''\n"
                     "  - path: '{year}/Bank'\n")
        msg = str(e.exception)
        for part in ("unknown keys: typo", "review:", "folder missing: not/there", "year set, but path contains no {year}",
                     "unknown keys: colour", "listed twice", "path missing", "needs a group", "copy_when must be a text",
                     "{year} only possible as the last folder"):
            self.assertIn(part, msg)

    def test_duplicate_keys_and_empty_list_are_errors(self):
        with self.assertRaises(SystemExit) as e:
            self.cfg("folders:\n  - path: Bank\n    path: Versicherung\n")
        self.assertIn("duplicate key 'path'", str(e.exception))
        with self.assertRaises(SystemExit) as e:
            self.cfg("folders: []\n")
        self.assertIn("list of folders expected", str(e.exception))
        with self.assertRaises(SystemExit):
            self.cfg("- just a list")


class Stub:
    """The classifier as decide sees it: answers or raises LLMError; records what it was asked."""
    def __init__(self, result):
        self.result, self.asked = result, []

    def ask(self, name, text):
        self.asked.append((name, text))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


class Decide(Folders):
    def setUp(self):
        super().setUp()
        self.config = self.cfg(FOLDERS_YAML)

    def decide(self, answer, text, name="neu.txt", confidence=0.7):
        f = self.put(f"Inbox/{name}", text)
        return sort.decide(f, self.config, Stub(answer), "deu", TODAY, confidence)

    def test_files_with_year_from_the_text(self):
        r = self.decide(Answer("Bank/{year}", (), 0.92, "Kontoauszug"), f"{DKB} Datum 03.11.2026")
        self.assertEqual((r["target"], r["copies"], r["reason"]), ("Bank/2026", [], ""))
        self.assertEqual(r["source"], "model 0.92: Kontoauszug")

    def test_copies_use_the_newest_date_target_its_year_pattern(self):
        ans = Answer("Steuer/{year}", (), 0.8, "Bescheid")
        r = self.decide(ans, f"Steuerbescheid vom 03.11.2026 Veranlagungszeitraum 2025 {RV}")
        self.assertEqual(r["target"], "Steuer/2025")
        r = self.decide(Answer("Versicherung", ("Steuer/{year}",), 0.8, "Jahresrechnung"), f"{RV} vom 05.01.2026")
        self.assertEqual((r["target"], r["copies"]), ("Versicherung", ["Steuer/2026"]))

    def test_year_from_the_file_name(self):
        r = self.decide(Answer("Bank/{year}", (), 0.9, "x"), f"{DKB} ohne Datum", name="auszug_2025-03-01.txt")
        self.assertEqual(r["target"], "Bank/2025")

    def test_below_threshold_goes_to_review_with_suggestion(self):
        r = self.decide(Answer("Versicherung", (), 0.55, "eher Versicherung"), RV)
        self.assertEqual((r["target"], r["reason"]), (None, "unsure (confidence 0.55 < 0.70)"))
        self.assertEqual(r["suggestion"], "Versicherung (0.55: eher Versicherung)")
        r = self.decide(Answer("Versicherung", (), 0.55, "eher Versicherung"), RV, confidence=0.5)
        self.assertEqual(r["target"], "Versicherung")
        r = self.decide(Answer("Versicherung", (), 0.7, "x"), RV)              # the threshold itself files
        self.assertEqual(r["target"], "Versicherung")

    def test_model_errors_go_to_review(self):
        for err in ("no answer within 120 s", "folder not in folders.yaml: 'Urlaub'", "http://ollama:11434 not reachable"):
            r = self.decide(sort.llm.LLMError(err), RV)
            self.assertEqual((r["target"], r["reason"], r["suggestion"]), (None, f"model: {err}", ""))

    def test_unreadable_empty_and_no_year_go_to_review_without_asking(self):
        stub = Stub(Answer("Versicherung", (), 0.9, "x"))
        r = sort.decide(self.put("Inbox/x.zip", "PK"), self.config, stub, "deu", TODAY, 0.7)
        self.assertIn("not readable", r["reason"])
        r = sort.decide(self.put("Inbox/kurz.txt", "Hallo"), self.config, stub, "deu", TODAY, 0.7)
        self.assertEqual(r["reason"], "no text found")
        self.assertEqual(stub.asked, [])
        r = self.decide(Answer("Bank/{year}", (), 0.9, "x"), f"{DKB} ohne Datum")
        self.assertEqual((r["target"], r["reason"]), (None, "no year found for Bank/{year}"))
        r = self.decide(Answer("Versicherung", ("Steuer/{year}",), 0.9, "x"), f"{RV} ohne Datum")
        self.assertEqual((r["target"], r["reason"]), (None, "no year found for the copy to Steuer/{year}"))


class Evaluate(Folders):
    def setUp(self):
        super().setUp()
        for i in range(3):
            self.put(f"Bank/{2024 + i % 2}/a{i}.txt", f"{DKB} Datum 0{i + 1}.03.{2024 + i % 2}")
            self.put(f"Versicherung/b{i}.txt", f"{RV} Schreiben {i}")
        self.put("Bank/2024/a0.pdf", "not a real PDF")              # version of a0: one document
        self.put("Bank/Archiv/alt.txt", DKB)                         # not a year folder, not described
        self.put("Versicherung/foto.jpg", "bild")                    # no text without OCR
        self.config = self.cfg(FOLDERS_YAML)

    def test_examples_one_per_document_from_described_folders(self):
        got = sorted((label, [p.name for p in paths]) for label, paths in sort.examples(self.root, self.config))
        self.assertEqual([g for g in got if g[0] == "Bank/{year}"],
                         [("Bank/{year}", ["a0.pdf", "a0.txt"]), ("Bank/{year}", ["a1.txt"]), ("Bank/{year}", ["a2.txt"])])
        self.assertEqual(len([g for g in got if g[0] == "Versicherung"]), 4)

    def test_measures_accuracy_per_confidence(self):
        class ByText:
            def ask(self, name, text):
                if "Kreditbank" in text:
                    return Answer("Bank/{year}", (), 0.95, "x")
                if "Schreiben 2" in text:
                    raise sort.llm.LLMError("no answer within 120 s")
                return Answer("Bank/{year}", (), 0.6, "x")              # wrong, but unsure
        ev = sort.evaluate(ByText(), self.root, self.config, 100, "deu", TODAY, sort.random.Random(1), 0.7)
        self.assertEqual((ev["n"], ev["no_text"], sum(ev["errors"].values())), (6, 1, 1))   # the photo has no text
        rows = {t: (auto, right) for t, auto, right in ev["rows"]}
        self.assertEqual((rows[0.5], rows[0.7]), ((5, 3), (3, 3)))
        self.assertEqual(ev["confusions"], {("Versicherung", "Bank/{year}"): 2})
        self.assertEqual(ev["years"], [(True, True)] * 3)

    def test_sample_limits_the_questions(self):
        stub = Stub(Answer("Versicherung", (), 0.9, "x"))
        ev = sort.evaluate(stub, self.root, self.config, 2, "deu", TODAY, sort.random.Random(1), 0.7)
        self.assertEqual((ev["n"], len(stub.asked)), (2, 2))


class FakeOllama:
    """Stands in for llm.Ollama in the command test (same methods, no HTTP)."""
    def __init__(self, url):
        self.url, self.chats = url, []

    def show(self, model):
        return {"capabilities": ["completion"]}

    def load(self, model, timeout):
        pass

    def chat(self, payload, timeout):
        self.chats.append(payload)
        text = payload["messages"][1]["content"]
        folder, conf = ("Bank/{year}", 0.9) if "Kreditbank" in text else ("Versicherung", 0.4)
        return {"message": {"content": json.dumps({"reason": "x", "folder": folder, "copies": [], "confidence": conf})},
                "done_reason": "stop"}


class Command(Folders):
    """sort as a command: preview (dry run) and --apply, with the model replaced."""
    def setUp(self):
        super().setUp()
        self.cfg(FOLDERS_YAML)
        self.put("Bank/2025/alt.txt", DKB)
        self.put("Inbox/auszug.txt", f"{DKB} Datum 03.11.2026")
        self.put("Inbox/police.txt", RV)
        self.fakes = []
        self.patches = [(sort.llm, "Ollama", lambda url: self.fakes.append(FakeOllama(url)) or self.fakes[-1]),
                        (sort.shutil, "which", lambda tool: "/usr/bin/" + tool)]
        self.saved = [(obj, name, getattr(obj, name)) for obj, name, _ in self.patches]
        for obj, name, new in self.patches:
            setattr(obj, name, new)

    def tearDown(self):
        for obj, name, old in self.saved:
            setattr(obj, name, old)
        super().tearDown()

    def run_sort(self, *args):
        out = io.StringIO()
        argv, sys.argv = sys.argv, ["sort.py", str(self.root), "--report", str(self.root / "r/sort.md"), *args]
        try:
            with contextlib.redirect_stdout(out):
                code = sort.main()
        finally:
            sys.argv = argv
        with open(self.root / "r/sort.csv", encoding="utf-8") as f:
            return code, {r["file"]: r for r in csv.DictReader(f)}, out.getvalue()

    def test_preview_logs_suggestions_and_moves_nothing(self):
        code, rows, out = self.run_sort("--ollama-url", "http://gpu:11434", "--model", "llama3.2:3b")
        self.assertEqual(code, sort.state.REVIEW)
        self.assertEqual((rows["auszug.txt"]["status"], rows["auszug.txt"]["to"]), ("filed", "Bank/2026/auszug.txt"))
        self.assertEqual((rows["police.txt"]["status"], rows["police.txt"]["suggestion"]),
                         ("review", "Versicherung (0.40: x)"))
        self.assertTrue((self.root / "Inbox/auszug.txt").exists() and not (self.root / "Bank/2026").exists())
        self.assertFalse((self.root / "Inbox/_Prüfen").exists())
        self.assertFalse((self.root / "Inbox/.ordnig/sort-log.csv").exists())
        self.assertEqual(self.fakes[0].url, "http://gpu:11434")
        self.assertEqual(self.fakes[0].chats[0]["model"], "llama3.2:3b")
        self.assertIn("Preview – nothing moved", out)

    def test_apply_files_and_parks_the_unsure(self):
        code, rows, _ = self.run_sort("--apply")
        self.assertEqual(code, sort.state.REVIEW)
        self.assertTrue((self.root / "Bank/2026/auszug.txt").exists())
        self.assertTrue((self.root / "Inbox/_Prüfen/police.txt").exists())

    def test_empty_inbox_does_not_load_the_model(self):
        for f in ("auszug.txt", "police.txt"):
            (self.root / "Inbox" / f).unlink()
        code, rows, _ = self.run_sort()
        self.assertEqual((code, rows, self.fakes[0].chats), (sort.state.OK, {}, []))

    def test_unreachable_ollama_stops_the_run(self):
        class Down(FakeOllama):
            def show(self, model):
                raise sort.llm.LLMError("http://ollama:11434 not reachable: refused")
        sort.llm.Ollama = Down
        with self.assertRaises(SystemExit) as e:
            self.run_sort("--apply")
        self.assertIn("not reachable", str(e.exception.code))
        self.assertTrue((self.root / "Inbox/auszug.txt").exists())


class MountGuard(Tmp):
    def test_empty_mount_point_stops(self):
        (self.root / "documents").mkdir()
        real = sort.os.path.ismount
        sort.os.path.ismount = lambda p: Path(p) == self.root / "documents"
        try:
            with self.assertRaises(SystemExit) as e:
                sort.check_mounts(self.root)
            self.assertIn("mounted", str(e.exception))
            self.put("documents/a.txt")
            sort.check_mounts(self.root)
        finally:
            sort.os.path.ismount = real



class Move(Tmp):
    def test_never_overwrites(self):
        a = self.put("in/a.txt", "neu"); self.put("out/a.txt", "alt")
        dst = sort.free_name(self.root / "out", "a.txt", set())
        self.assertEqual(dst.name, "a_2.txt")
        reserved = {str(dst).casefold()}
        self.assertEqual(sort.free_name(self.root / "out", "a.txt", reserved).name, "a_3.txt")
        sort.move_safely(a, dst)
        self.assertEqual(((self.root / "out/a.txt").read_text(), dst.read_text(), a.exists()), ("alt", "neu", False))
        with self.assertRaises(FileExistsError):
            sort.move_safely(self.put("in/b.txt"), self.root / "out/a.txt")

    def test_duplicate_detected_by_content(self):
        self.put("out/x.pdf", "same"); src = self.put("in/y.pdf", "same")
        self.assertEqual(sort.same_file_in(self.root / "out", src).name, "x.pdf")
        self.assertIsNone(sort.same_file_in(self.root / "missing", src))


class Filing(Tmp):
    """file_all: the data-safety rules of filing, tested without the command around them."""
    def setUp(self):
        super().setUp()
        for d in ("Bank/2026", "Tax"): (self.root / d).mkdir(parents=True)
        self.inbox = self.root / "Inbox"; self.inbox.mkdir()

    def decided(self, name, target=None, copies=(), text=None, reason=""):
        return {"file": self.put(f"Inbox/{name}", text or name), "target": target, "copies": list(copies),
                "source": "model 0.90: x" if target else "", "reason": reason, "suggestion": ""}

    def test_preview_plans_without_moving(self):
        rs = [self.decided("a.pdf", "Bank/2026", ["Tax"]), self.decided("b.pdf", reason="unsure")]
        self.put("Bank/2026/a.pdf", "older letter")                    # same name, other content
        counts = sort.file_all(rs, self.root, self.inbox, "_Review", apply=False)
        self.assertEqual(dict(counts), {"filed": 1, "copied": 1, "review": 1})
        self.assertEqual((rs[0]["to"], rs[0]["copied_to"], rs[1]["to"]), ("Bank/2026/a_2.pdf", ["Tax/a.pdf"], "_Review/b.pdf"))
        self.assertTrue((self.inbox / "a.pdf").exists() and not (self.inbox / "_Review").exists())

    def test_apply_moves_copies_and_hashes(self):
        rs = [self.decided("a.pdf", "Bank/2026", ["Tax"]), self.decided("b.pdf", reason="unsure")]
        counts = sort.file_all(rs, self.root, self.inbox, "_Review", apply=True)
        self.assertEqual(counts["error"], 0)
        self.assertEqual([(self.root / p).read_text() for p in ("Bank/2026/a.pdf", "Tax/a.pdf", "Inbox/_Review/b.pdf")],
                         ["a.pdf", "a.pdf", "b.pdf"])
        self.assertEqual(rs[0]["sha256"], sort.sha256(self.root / "Bank/2026/a.pdf"))
        self.assertNotIn("sha256", rs[1])
        self.assertFalse((self.inbox / "a.pdf").exists())

    def test_content_already_filed_goes_to_review(self):
        self.put("Bank/2026/old-name.pdf", "same")
        rs = [self.decided("a.pdf", "Bank/2026", text="same")]
        sort.file_all(rs, self.root, self.inbox, "_Review", apply=True)
        self.assertEqual((rs[0]["status"], rs[0]["reason"]), ("review", "already filed: Bank/2026/old-name.pdf"))

    def test_copy_already_there_and_failed_copy(self):
        self.put("Tax/a.pdf", "a.pdf")                                  # the copy exists already
        (self.root / "Blocked").write_text("a file, not a folder")
        rs = [self.decided("a.pdf", "Bank/2026", ["Tax", "Blocked/2026"])]
        counts = sort.file_all(rs, self.root, self.inbox, "_Review", apply=True)
        self.assertEqual(rs[0]["copied_to"][0], "Tax/a.pdf (already there)")
        self.assertEqual((rs[0]["status"], counts["error"]), ("filed", 1))   # original filed, copy is the error
        self.assertIn("copy missing (Blocked/2026/a.pdf)", rs[0]["reason"])
        self.assertEqual((self.root / "Bank/2026/a.pdf").read_text(), "a.pdf")


if __name__ == "__main__":
    unittest.main()
