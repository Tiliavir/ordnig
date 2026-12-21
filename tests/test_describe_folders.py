"""Unit tests for tools/describe-folders (dummy text documents, Ollama faked)."""
import contextlib, http.server, importlib.util, io, json, os, tempfile, threading, tomllib, unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
os.environ["ORDNIG_LIB"] = str(BASE / "src")
spec = importlib.util.spec_from_file_location("describe_folders", BASE / "tools/describe-folders/describe_folders.py")
df = importlib.util.module_from_spec(spec); spec.loader.exec_module(df)
llm, folders = df.llm, df.folders

BANK = "Beispielbank AG Kontoauszug Girokonto Buchungen Lastschrift Gutschrift Saldo alter Kontostand neuer Kontostand"
INS = "Beispiel Versicherung Hausratversicherung Versicherungsschein Beitragsrechnung Ihre Police Schadenmeldung Deckung"
CAR = "Autohaus Muster Rechnung Inspektion Ölwechsel Bremsen Fahrzeug Kennzeichen Werkstatt Reifenwechsel Termin"
FACT = {"kind": "Kontoauszug", "issuer": "Beispielbank", "subject": "Girokonto"}
DESC = {"line": "Kontoauszüge der Beispielbank."}


class FakeOllama:
    """Stands in for df.Ollama: records the calls; facts and descriptions from lists (or defaults)."""
    def __init__(self, facts=None, descs=None, *_):
        self.calls, self.facts, self.descs = [], list(facts or []), list(descs or [])

    def prepare(self):
        pass

    def ask(self, system, user, schema, examples=()):
        kind = "fact" if schema is df.FACT_SCHEMA else "desc"
        self.calls.append({"kind": kind, "system": system, "user": user, "examples": examples})
        queue = self.facts if kind == "fact" else self.descs
        a = queue.pop(0) if queue else (FACT if kind == "fact" else DESC)
        if isinstance(a, Exception):
            raise a
        return a

    def gpu_share(self):
        return 1.0


class Tmp:
    """Mixin: a temporary archive and running the tool against FakeOllama."""
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.root = Path(self.dir.name)
        (self.root / "Inbox").mkdir()
        self.state = self.root / "Inbox/.ordnig"

    def tearDown(self):
        self.dir.cleanup()

    def put(self, rel, text):
        p = self.root / rel; p.parent.mkdir(parents=True, exist_ok=True); p.write_text(text, encoding="utf-8")
        return p

    def archive(self):
        for y in (2019, 2020, 2021, 2022):
            for m in (1, 2):
                self.put(f"documents/Bank/{y}/auszug_{y}_{m}.txt", f"{BANK} Monat {m} {y}")
        for n in range(4):
            self.put(f"documents/Versicherung/police_{n}.txt", f"{INS} Nummer {n}")
        self.put("home/Auto/rechnung.txt", CAR)                       # too few
        (self.root / "home/Neu").mkdir(parents=True)                  # empty leaf
        self.put("Inbox/brief.txt", BANK)                             # inbox: never a folder

    def run_tool(self, *argv, fake=None):
        fake = fake or FakeOllama()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(df, "Ollama", return_value=fake), \
             mock.patch.object(df.sort, "check_mounts", return_value=None), \
             mock.patch("sys.argv", ["describe_folders.py", str(self.root), *argv]), \
             contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                code = df.main()
            except SystemExit as e:
                code = e.code
        self.out, self.err = out.getvalue(), err.getvalue()
        return code, fake

    def draft(self):
        return tomllib.loads((self.state / df.DRAFT).read_text(encoding="utf-8"))

    def draft_text(self):
        return (self.state / df.DRAFT).read_text(encoding="utf-8")

    def entries(self):
        return {e["path"]: e for e in self.draft()["folder"]}


class Describe(Tmp, unittest.TestCase):
    def test_draft_lists_targets_like_folders_toml(self):
        self.archive()
        code, fake = self.run_tool()
        self.assertEqual(code, 0, self.out + self.err)
        e = self.entries()
        self.assertEqual(set(e), {"documents/Bank/{year}", "documents/Versicherung", "home/Auto", "home/Neu"})
        self.assertEqual(e["documents/Bank/{year}"]["description"], "Kontoauszüge der Beispielbank")  # full stop gone
        self.assertNotIn("description", e["home/Auto"])
        self.assertNotIn("description", e["home/Neu"])
        text = self.draft_text()
        self.assertIn("# TODO too_few", text)
        self.assertIn("# TODO empty", text)
        self.assertNotIn("Inbox", "".join(e))
        self.assertNotIn("documents", [p for p in e if "/" not in p])     # structure folders are no targets

    def test_draft_loads_as_folders_toml(self):
        self.archive()
        self.run_tool()
        (self.state / df.DRAFT).rename(self.state / "folders.toml")
        cfg = folders.load(self.state / "folders.toml", self.root)
        self.assertIn("documents/Bank/{year}", cfg.paths)

    def test_small_steps_facts_per_document_then_one_line(self):
        self.archive()
        _, fake = self.run_tool("--samples", "3")
        facts = [c for c in fake.calls if c["kind"] == "fact"]
        descs = [c for c in fake.calls if c["kind"] == "desc"]
        self.assertEqual(len(descs), 2)                        # Bank, Versicherung
        self.assertEqual(len(facts), 3 + 3 + 1)                # Auto read too, then too_few
        self.assertTrue(all(len(c["user"]) < 2000 for c in facts))
        bank = next(c["user"] for c in descs if "Bank" in c["user"])
        self.assertIn("Kontoauszug · Beispielbank · Girokonto (3×)", bank)
        self.assertIn("2019, 2020, 2021, 2022", bank)
        self.assertIn("Next to it: Versicherung", bank)         # neighbour
        self.assertNotIn("Lastschrift", bank)                  # no document text in the folder step

    def test_samples_spread_over_years(self):
        self.archive()
        _, fake = self.run_tool("--samples", "4", "--only", "documents/Bank/*")
        read = [c["user"] for c in fake.calls if c["kind"] == "fact"]
        self.assertEqual({next(y for y in ("2019", "2020", "2021", "2022") if f"auszug_{y}" in u) for u in read},
                         {"2019", "2020", "2021", "2022"})

    def test_text_is_cut_to_chars(self):
        self.put("A/x1.txt", "Wort " * 1000); self.put("A/x2.txt", BANK); self.put("A/x3.txt", BANK)
        _, fake = self.run_tool("--chars", "200")
        self.assertTrue(all(len(c["user"]) < 300 for c in fake.calls if c["kind"] == "fact"))

    def test_folders_toml_entries_kept_and_not_described(self):
        self.archive()
        self.state.mkdir()
        (self.state / "folders.toml").write_text(
            'review = "_Prüfen"\n[[folder]]\npath = "documents/Versicherung"\ndescription = "Meine Zeile"\n'
            'copy_when = "Jahresrechnungen"\nyear = \'Jahr (\\d{4})\'\n'
            '[[folder]]\npath = "Weg/Ordner"\ndescription = "alt"\n', encoding="utf-8")
        _, fake = self.run_tool()
        d = self.draft()
        self.assertEqual(d["review"], "_Prüfen")
        e = self.entries()
        self.assertEqual(e["documents/Versicherung"], {"path": "documents/Versicherung", "description": "Meine Zeile",
                                                       "copy_when": "Jahresrechnungen", "year": r"Jahr (\d{4})"})
        self.assertIn("year = 'Jahr (\\d{4})'", self.draft_text())                 # literal string, readable
        self.assertIn("Weg/Ordner", e)
        self.assertIn("folder not found", self.draft_text())
        self.assertFalse(any("police_" in c["user"] or c["user"].startswith("Folder: documents/Versicherung")
                             for c in fake.calls))
        self.assertEqual((self.state / "folders.toml").read_text(encoding="utf-8").count("Meine Zeile"), 1)

    def test_long_description_flagged_and_budget_shown(self):
        self.archive()
        self.run_tool("--only", "documents/Versicherung",
                      fake=FakeOllama(descs=[{"line": " ".join(["Wort"] * 30)}]))
        self.assertIn("put together from the facts", self.draft_text())
        self.assertIn("Sort prompt with this draft", self.out)

    def test_quotes_and_colons_survive(self):
        self.put("A/x1.txt", BANK); self.put("A/x2.txt", BANK); self.put("A/x3.txt", BANK)
        self.run_tool(fake=FakeOllama(descs=[{"line": 'Bank: "Auszüge" # nicht kommentiert'}]))
        self.assertEqual(self.entries()["A"]["description"], 'Bank: "Auszüge" # nicht kommentiert')


    def test_cpu_only_is_no_warning_split_is(self):
        self.archive()
        cpu = FakeOllama(); cpu.gpu_share = lambda: 0.0
        self.run_tool(fake=cpu)
        self.assertNotIn("Warning", self.err)
        self.assertIn("on the CPU", self.out)
        split = FakeOllama(); split.gpu_share = lambda: 0.5
        self.run_tool("--again", fake=split)
        self.assertIn("only 50% of qwen3:4b is on the GPU", self.err)


class Answers(Tmp, unittest.TestCase):
    def test_task_repeated_gives_line_from_facts(self):
        self.archive()
        echo = {"line": "The task is to write a one-line description in German for a folder"}
        self.run_tool("--only", "documents/Versicherung", fake=FakeOllama(descs=[echo]))
        e = self.entries()["documents/Versicherung"]
        self.assertEqual(e["description"], "Kontoauszug · Beispielbank · Girokonto")
        self.assertIn("put together from the facts", self.draft_text())

    def test_examples_go_with_the_question(self):
        self.archive()
        _, fake = self.run_tool("--only", "documents/Versicherung")
        desc = [c for c in fake.calls if c["kind"] == "desc"]
        self.assertEqual(desc[0]["examples"], df.DESC_EXAMPLES)
        self.assertNotIn("Inbox", desc[0]["user"])

    def test_example_questions_look_like_real_ones(self):
        q = df.desc_prompt("home/Auto", ("home", []), 3, [FACT, FACT], [])
        self.assertTrue(q.startswith("Folder: home/Auto\nFacts"))
        for question, answer in df.DESC_EXAMPLES:
            self.assertTrue(df.usable(answer["line"]))


class Years(Tmp, unittest.TestCase):
    def test_below_a_year_folder_counts_for_the_year_folder(self):
        for y in (2024, 2025):
            self.put(f"documents/Steuer/{y}/bescheid.txt", BANK)
            self.put(f"documents/Steuer/{y}/Markus/Aktien/depot.txt", BANK)
            (self.root / f"documents/Steuer/{y}/Markus/Leer").mkdir(parents=True)
        found = df.survey(self.root, self.root / "Inbox")
        self.assertEqual(sorted(found), ["documents/Steuer/{year}"])
        self.assertEqual(len(found["documents/Steuer/{year}"]), 4)

    def test_old_results_are_redone(self):
        self.archive()
        self.run_tool("--only", "documents/Versicherung")
        cache = self.state / df.CACHE
        data = json.loads(cache.read_text(encoding="utf-8"))
        for r in data["folders"].values():
            r.pop("v")
        cache.write_text(json.dumps(data), encoding="utf-8")
        _, fake = self.run_tool("--only", "documents/Versicherung")
        self.assertIn("desc", [c["kind"] for c in fake.calls])


class Rerun(Tmp, unittest.TestCase):
    def test_continues_and_reuses_facts(self):
        self.archive()
        self.run_tool()
        _, fake = self.run_tool()
        self.assertFalse([c for c in fake.calls if c["kind"] == "desc"])         # described: kept
        self.assertFalse([c for c in fake.calls if c["kind"] == "fact" and "auszug" in c["user"]])
        self.assertIn("already done", self.out)

    def test_again_describes_with_cached_facts(self):
        self.archive()
        self.run_tool()
        _, fake = self.run_tool("--again", "--only", "documents/Bank/*")
        self.assertEqual([c["kind"] for c in fake.calls], ["desc"])

    def test_other_model_describes_again(self):
        self.archive()
        self.run_tool("--only", "documents/Versicherung")
        _, fake = self.run_tool("--only", "documents/Versicherung", "--model", "other:1b")
        self.assertIn("desc", [c["kind"] for c in fake.calls])
        self.assertIn("other:1b", self.draft_text())

    def test_changed_document_is_read_again(self):
        self.archive()
        self.run_tool("--only", "documents/Versicherung")
        p = self.root / "documents/Versicherung/police_0.txt"
        p.write_text(INS + " neu und länger", encoding="utf-8")
        _, fake = self.run_tool("--only", "documents/Versicherung", "--again")
        self.assertEqual(sum(c["kind"] == "fact" for c in fake.calls), 1)

    def test_broken_folders_toml_stops(self):
        self.archive()
        self.state.mkdir()
        (self.state / "folders.toml").write_text("[[folder]\npath = ", encoding="utf-8")
        code, _ = self.run_tool()
        self.assertEqual(code, 2)
        self.assertFalse((self.state / df.DRAFT).exists())


class Failures(Tmp, unittest.TestCase):
    def test_bad_answers_retry_then_error_and_go_on(self):
        self.archive()
        err = llm.LLMError("answer is not JSON")
        code, _ = self.run_tool("--only", "documents/*",
                                fake=FakeOllama(descs=[err, err, DESC]))
        self.assertEqual(code, 1)
        text = self.draft_text()
        self.assertIn("# TODO error", text)
        self.assertEqual(sum("description" in e for e in self.entries().values()), 1)
        code, _ = self.run_tool("--only", "documents/*")                 # errors are tried again
        self.assertEqual(code, 0)

    def test_ollama_missing_stops_before_reading(self):
        self.archive()
        fake = FakeOllama()
        fake.prepare = mock.Mock(side_effect=llm.LLMError("not reachable"))
        code, _ = self.run_tool(fake=fake)
        self.assertEqual(code, 2)
        self.assertFalse(fake.calls)


class Client(unittest.TestCase):
    """df.Ollama against a local HTTP server."""
    def serve(self, answers):
        calls = []
        class H(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])) or b"{}")
                calls.append((self.path, body))
                status, data = answers.get(self.path, (200, {}))
                raw = json.dumps(data).encode()
                self.send_response(status); self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(raw))); self.end_headers(); self.wfile.write(raw)
            def log_message(self, *a):
                pass
        srv = http.server.HTTPServer(("127.0.0.1", 0), H)
        threading.Thread(target=srv.serve_forever, daemon=True).start()
        self.addCleanup(srv.shutdown)
        return f"http://127.0.0.1:{srv.server_port}", calls

    def test_ask_sends_schema_temperature_0_and_no_thinking(self):
        url, calls = self.serve({"/api/show": (200, {"capabilities": ["completion", "thinking"]}),
                                 "/api/chat": (200, {"message": {"content": json.dumps(FACT)}})})
        c = df.Ollama(url, "qwen3:4b", 5, 4096)
        c.prepare()
        self.assertEqual(c.ask("s", "u", df.FACT_SCHEMA), FACT)
        body = calls[-1][1]
        self.assertEqual((body["format"], body["options"]["temperature"], body["think"]), (df.FACT_SCHEMA, 0, False))

    def test_missing_model_and_bad_answer_are_errors(self):
        url, _ = self.serve({"/api/show": (404, {"error": "not found"}),
                             "/api/chat": (200, {"message": {"content": '{"kind": 1}'}})})
        c = df.Ollama(url, "qwen3:4b", 5, 4096)
        with self.assertRaisesRegex(llm.LLMError, "not pulled"):
            c.prepare()
        with self.assertRaisesRegex(llm.LLMError, "answer without"):
            c.ask("s", "u", df.FACT_SCHEMA)


if __name__ == "__main__":
    unittest.main()
