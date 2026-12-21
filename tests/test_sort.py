"""Unit tests for src/sort.py (no external tools: text files only; the model is a stub)."""
import contextlib, csv, http.server, importlib.util, io, sys, tempfile, threading, unittest
from datetime import date
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
spec = importlib.util.spec_from_file_location("sort", SRC / "sort.py")
sort = importlib.util.module_from_spec(spec); spec.loader.exec_module(sort)
spec = importlib.util.spec_from_file_location("fake_ollama", Path(__file__).resolve().parent / "fake_ollama.py")
fake_ollama = importlib.util.module_from_spec(spec); spec.loader.exec_module(fake_ollama)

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


FOLDERS_TOML = """
review = "_Prüfen"
[[folder]]
path = "Bank/{year}"
[[folder]]
path = "Versicherung"
[[folder]]
path = "Steuer/{year}"
copy_when = "Jahresrechnungen"
"""


class Archive(Tmp):
    """An archive with the folders of FOLDERS_TOML (folders.toml itself: test_folders.py)."""
    def setUp(self):
        super().setUp()
        for d in ("Bank", "Versicherung", "Steuer"): (self.root / d).mkdir()
        self.put("Inbox/.ordnig/folders.toml", FOLDERS_TOML)
        self.config = sort.folders.load(self.root / "Inbox/.ordnig/folders.toml", self.root)


class Stub:
    """The model as sort sees it (prepare, ask). answer: an Answer, an LLMError, or text -> either."""
    def __init__(self, answer, prepare_error=None):
        self.answer, self.prepare_error, self.asked, self.prepared = answer, prepare_error, [], False

    def prepare(self):
        if self.prepare_error:
            raise self.prepare_error
        self.prepared = True

    def ask(self, name, text):
        self.asked.append((name, text))
        result = self.answer(text) if callable(self.answer) else self.answer
        if isinstance(result, Exception):
            raise result
        return result


class Decide(Archive):
    def decide(self, answer, text, name="neu.txt", confidence=0.7):
        f = self.put(f"Inbox/{name}", text)
        return sort.decide(f, self.config, Stub(answer), "deu", TODAY, confidence)

    def test_files_into_the_placed_folder_with_the_reference_year(self):
        r = self.decide(Answer("Versicherung", ("Steuer/{year}",), 0.92, "Jahresrechnung", 2025),
                        f"{RV} Jahresrechnung 2025 vom 05.01.2026")
        self.assertEqual((r["target"], r["copies"], r["reason"]), ("Versicherung", ["Steuer/2025"], ""))
        self.assertEqual(r["source"], "model 0.92: Jahresrechnung")
        self.assertEqual(r["suggestion"], "Versicherung, year 2025 (0.92: Jahresrechnung) + copies Steuer/{year}")

    def test_year_from_the_file_name_and_no_usable_year(self):
        r = self.decide(Answer("Bank/{year}", (), 0.9, "x", 2025), f"{DKB} ohne Datum", name="auszug_2025-03-01.txt")
        self.assertEqual(r["target"], "Bank/2025")
        r = self.decide(Answer("Bank/{year}", (), 0.9, "x"), f"{DKB} ohne Datum")
        self.assertEqual((r["target"], r["copies"], r["reason"]), (None, [], "no year from the model"))
        r = self.decide(Answer("Bank/{year}", (), 0.9, "x", 2024), f"{DKB} vom 03.11.2026")
        self.assertEqual((r["target"], r["reason"]), (None, "year 2024 from the model is not in the document"))

    def test_below_threshold_goes_to_review_with_suggestion(self):
        r = self.decide(Answer("Versicherung", (), 0.55, "eher Versicherung"), RV)
        self.assertEqual((r["target"], r["reason"]), (None, "unsure (confidence 0.55 < 0.70)"))
        self.assertEqual(r["suggestion"], "Versicherung (0.55: eher Versicherung)")
        r = self.decide(Answer("Versicherung", (), 0.55, "eher Versicherung"), RV, confidence=0.5)
        self.assertEqual(r["target"], "Versicherung")
        r = self.decide(Answer("Versicherung", (), 0.7, "x"), RV)              # the threshold itself files
        self.assertEqual(r["target"], "Versicherung")

    def test_model_errors_go_to_review(self):
        for err in ("no answer within 120 s", "folder not in folders.toml: 'Urlaub'", "http://ollama:11434 not reachable"):
            r = self.decide(sort.llm.LLMError(err), RV)
            self.assertEqual((r["target"], r["reason"], r["suggestion"]), (None, f"model: {err}", ""))

    def test_unreadable_and_empty_go_to_review_without_asking(self):
        stub = Stub(Answer("Versicherung", (), 0.9, "x"))
        r = sort.decide(self.put("Inbox/x.zip", "PK"), self.config, stub, "deu", TODAY, 0.7)
        self.assertIn("not readable", r["reason"])
        r = sort.decide(self.put("Inbox/kurz.txt", "Hallo"), self.config, stub, "deu", TODAY, 0.7)
        self.assertEqual(r["reason"], "no text found")
        self.assertEqual(stub.asked, [])


class Evaluate(Archive):
    def setUp(self):
        super().setUp()
        for i in range(3):
            self.put(f"Bank/{2024 + i % 2}/a{i}.txt", f"{DKB} Datum 0{i + 1}.03.{2024 + i % 2}")
            self.put(f"Versicherung/b{i}.txt", f"{RV} Schreiben {i}")
        self.put("Bank/2024/a0.pdf", "not a real PDF")              # version of a0: one document
        self.put("Bank/Archiv/alt.txt", DKB)                         # not a year folder, not described
        self.put("Versicherung/foto.jpg", "bild")                    # no text without OCR

    def test_examples_one_per_document_from_described_folders(self):
        got = sorted((label, [p.name for p in paths]) for label, paths in sort.examples(self.root, self.config))
        self.assertEqual([g for g in got if g[0] == "Bank/{year}"],
                         [("Bank/{year}", ["a0.pdf", "a0.txt"]), ("Bank/{year}", ["a1.txt"]), ("Bank/{year}", ["a2.txt"])])
        self.assertEqual(len([g for g in got if g[0] == "Versicherung"]), 4)

    def test_measures_accuracy_per_confidence(self):
        def by_text(text):
            if "Kreditbank" in text:
                return Answer("Bank/{year}", (), 0.95, "x", int(text[-4:]))        # the year of "Datum …"
            if "Schreiben 2" in text:
                return sort.llm.LLMError("no answer within 120 s")
            return Answer("Bank/{year}", (), 0.6, "x")                   # wrong, but unsure
        ev = sort.evaluate(Stub(by_text), self.root, self.config, 100, "deu", TODAY, sort.random.Random(1), 0.7)
        self.assertEqual((ev["n"], ev["no_text"], sum(ev["errors"].values())), (6, 1, 1))   # the photo has no text
        rows = {t: (auto, right) for t, auto, right in ev["rows"]}
        self.assertEqual((rows[0.5], rows[0.7]), ((5, 3), (3, 3)))
        self.assertEqual(ev["confusions"], {("Versicherung", "Bank/{year}"): 2})
        self.assertEqual(ev["years"], [(True, True)] * 3)

    def test_year_accuracy_compares_the_models_year_with_the_year_folder(self):
        ev = sort.evaluate(Stub(lambda text: Answer("Bank/{year}", (), 0.9, "x", 2024 if "Kreditbank" in text else None)),
                           self.root, self.config, 100, "deu", TODAY, sort.random.Random(1), 0.7)
        self.assertEqual(sorted(ev["years"]), [(False, False), (True, True), (True, True)])   # a1 is 2025

    def test_sample_limits_the_questions(self):
        stub = Stub(Answer("Versicherung", (), 0.9, "x"))
        ev = sort.evaluate(stub, self.root, self.config, 2, "deu", TODAY, sort.random.Random(1), 0.7)
        self.assertEqual((ev["n"], len(stub.asked)), (2, 2))


class SortRun(Archive):
    """Runs sort.main() as the command line does; the OCR tools count as installed."""
    def setUp(self):
        super().setUp()
        self.saved = [(sort.llm, "Model", sort.llm.Model), (sort.shutil, "which", sort.shutil.which)]
        sort.shutil.which = lambda tool: "/usr/bin/" + tool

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


class Command(SortRun):
    """sort as a command: preview (dry run) and --apply, with llm.Model replaced by a Stub."""
    def setUp(self):
        super().setUp()
        self.put("Bank/2025/alt.txt", DKB)
        self.put("Inbox/auszug.txt", f"{DKB} Datum 03.11.2026")
        self.put("Inbox/police.txt", RV)
        self.stub = Stub(lambda text: Answer("Bank/{year}", (), 0.9, "x", 2026) if "Kreditbank" in text
                         else Answer("Versicherung", (), 0.4, "x"))
        self.created = []

        def model(*args, **kw):
            self.created.append((args, kw))
            return self.stub
        sort.llm.Model = model

    def test_preview_logs_suggestions_and_moves_nothing(self):
        code, rows, out = self.run_sort("--ollama-url", "http://gpu:11434", "--model", "llama3.2:3b", "--chars", "900")
        self.assertEqual(code, sort.state.REVIEW)
        self.assertEqual((rows["auszug.txt"]["status"], rows["auszug.txt"]["to"]), ("filed", "Bank/2026/auszug.txt"))
        self.assertEqual((rows["police.txt"]["status"], rows["police.txt"]["suggestion"]),
                         ("review", "Versicherung (0.40: x)"))
        self.assertTrue((self.root / "Inbox/auszug.txt").exists() and not (self.root / "Bank/2026").exists())
        self.assertFalse((self.root / "Inbox/_Prüfen").exists())
        self.assertFalse((self.root / "Inbox/.ordnig/sort-log.csv").exists())
        (url, name, cfg), kw = self.created[0]
        self.assertEqual((url, name, cfg.paths, kw["chars"]), ("http://gpu:11434", "llama3.2:3b", self.config.paths, 900))
        self.assertIn("Preview – nothing moved", out)

    def test_apply_files_and_parks_the_unsure(self):
        code, rows, _ = self.run_sort("--apply")
        self.assertEqual(code, sort.state.REVIEW)
        self.assertTrue((self.root / "Bank/2026/auszug.txt").exists())
        self.assertTrue((self.root / "Inbox/_Prüfen/police.txt").exists())

    def test_subfolders_of_the_inbox_are_sorted_too(self):
        self.put("Inbox/Scans/Bank/scan.txt", f"{DKB} Datum 05.11.2026")
        self.put("Inbox/Scans/Bank/.DS_Store", "x")
        self.put("Inbox/_Später/warte.txt", DKB)                      # parked by hand: left alone
        self.put("Inbox/.ordnig/x.txt", DKB)
        code, rows, _ = self.run_sort("--apply")
        self.assertEqual(rows["Scans/Bank/scan.txt"]["to"], "Bank/2026/scan.txt")
        self.assertTrue((self.root / "Bank/2026/scan.txt").exists())
        self.assertNotIn("_Später/warte.txt", rows)
        self.assertNotIn(".ordnig/x.txt", rows)
        self.assertTrue((self.root / "Inbox/Scans/Bank").exists())     # .DS_Store keeps it
        log = (self.root / "Inbox/.ordnig/sort-log.csv").read_text(encoding="utf-8")
        self.assertIn("Scans/Bank/scan.txt", log)

    def test_emptied_subfolders_go_review_folder_stays(self):
        self.put("Inbox/Post/Januar/brief.txt", f"{DKB} Datum 05.11.2026")
        self.put("Inbox/Post/Januar/police.txt", RV)                   # to review
        (self.root / "Inbox/Leer").mkdir()
        self.run_sort("--apply")
        self.assertFalse((self.root / "Inbox/Post").exists())
        self.assertTrue((self.root / "Inbox/Leer").exists())           # was empty before: not ours
        self.assertTrue((self.root / "Inbox/_Prüfen/police_2.txt").exists())
        code, rows, _ = self.run_sort("--apply")                       # review folder is not read again
        self.assertEqual(rows, {})
        self.assertTrue((self.root / "Inbox/_Prüfen").exists())

    def test_same_name_in_two_subfolders(self):
        self.put("Inbox/A/scan.txt", f"{DKB} Datum 05.11.2026 eins")
        self.put("Inbox/B/scan.txt", f"{DKB} Datum 05.11.2026 zwei")
        self.run_sort("--apply")
        self.assertEqual(sorted(p.name for p in (self.root / "Bank/2026").iterdir()), ["auszug.txt", "scan.txt", "scan_2.txt"])

    def test_preview_moves_and_removes_nothing(self):
        self.put("Inbox/Post/brief.txt", f"{DKB} Datum 05.11.2026")
        code, rows, _ = self.run_sort()
        self.assertEqual(rows["Post/brief.txt"]["status"], "filed")
        self.assertTrue((self.root / "Inbox/Post/brief.txt").exists())

    def test_empty_inbox_does_not_load_the_model(self):
        for f in ("auszug.txt", "police.txt"):
            (self.root / "Inbox" / f).unlink()
        code, rows, _ = self.run_sort()
        self.assertEqual((code, rows, self.stub.prepared), (sort.state.OK, {}, False))

    def test_unreachable_ollama_stops_the_run(self):
        self.stub.prepare_error = sort.llm.LLMError("http://ollama:11434 not reachable: refused")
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
        b = self.put("in/b.txt")
        with self.assertRaises(FileExistsError):
            sort.move_safely(b, self.root / "out/a.txt")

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



class AgainstFakeOllama(SortRun):
    """The smoke test's sort scenario with text files: the real llm.Model over HTTP against
    tests/fake_ollama.py, so prompt, schema, answer check, year and copies run together without
    the OCR tools the smoke test needs. Keep it in step with the sort part of smoke.sh."""
    def setUp(self):
        super().setUp()
        self.put("Bank/2025/alt.txt", DKB)
        self.put("Inbox/auszug.txt", f"{DKB}\nDatum 03.11.2026\n")
        self.put("Inbox/beitrag.txt", f"{RV}\nJahresbeitrag 2025 Datum 05.01.2026\n")   # reference year 2025
        self.put("Inbox/unklar.txt", f"{RV}\nSchreiben\n")
        self.server = http.server.HTTPServer(("127.0.0.1", 0), fake_ollama.Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}"

    def tearDown(self):
        self.server.shutdown(); self.server.server_close()
        super().tearDown()

    def test_files_by_reference_year_with_copy(self):
        code, rows, _ = self.run_sort("--apply", "--ollama-url", self.url)
        self.assertEqual(code, sort.state.REVIEW)
        self.assertEqual({f: (r["status"], r["to"]) for f, r in rows.items()},
                         {"auszug.txt": ("filed", "Bank/2026/auszug.txt"),
                          "beitrag.txt": ("filed", "Versicherung/beitrag.txt"),
                          "unklar.txt": ("review", "_Prüfen/unklar.txt")})
        for f in ("Bank/2026/auszug.txt", "Versicherung/beitrag.txt", "Steuer/2025/beitrag.txt", "Inbox/_Prüfen/unklar.txt"):
            self.assertTrue((self.root / f).exists(), f)
        _, _, out = self.run_sort("--eval", "--ollama-url", self.url)
        self.assertIn("Year right", out)

if __name__ == "__main__":
    unittest.main()
