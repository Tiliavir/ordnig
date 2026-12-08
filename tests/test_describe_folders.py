"""Unit tests for tools/describe-folders (dummy text documents, Ollama faked)."""
import contextlib, http.server, importlib.util, io, json, os, tempfile, threading, tomllib, unittest
from pathlib import Path
from unittest import mock

BASE = Path(__file__).resolve().parent.parent
os.environ["ORDNIG_LIB"] = str(BASE / "src")
spec = importlib.util.spec_from_file_location("describe_folders", BASE / "tools/describe-folders/describe_folders.py")
df = importlib.util.module_from_spec(spec); spec.loader.exec_module(df)

BANK = "Beispielbank AG Kontoauszug Girokonto Buchungen Lastschrift Gutschrift Saldo alter Kontostand neuer Kontostand"
INS = "Beispiel Versicherung Hausratversicherung Versicherungsschein Beitragsrechnung Ihre Police Schadenmeldung Deckung"
CAR = "Autohaus Muster Rechnung Inspektion Ölwechsel Bremsen Fahrzeug Kennzeichen Werkstatt Reifenwechsel Termin"
ANSWER = {"description": "Kontoauszüge der Beispielbank.", "typical_documents": ["Kontoauszug"],
          "not_here": "Keine Versicherungen."}


class FakeOllama:
    """Stands in for df.Ollama: records the calls, answers from a list (or ANSWER)."""
    def __init__(self, answers=None):
        self.calls, self.answers = [], list(answers or [])

    def check(self):
        pass

    def chat(self, system, user, temperature, num_ctx):
        self.calls.append({"system": system, "user": user, "temperature": temperature, "num_ctx": num_ctx})
        a = self.answers.pop(0) if self.answers else ANSWER
        if isinstance(a, Exception):
            raise a
        return a if isinstance(a, str) else json.dumps(a)

    def gpu_share(self):
        return 1.0


class Tmp(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.TemporaryDirectory(); self.root = Path(self.dir.name)
        (self.root / "Inbox").mkdir()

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
        self.put("home/Inbox-like/x.txt", CAR)
        self.put("Inbox/brief.txt", BANK)                             # inbox: never a folder

    def run_tool(self, *argv, fake=None):
        fake = fake or FakeOllama()
        out, err = io.StringIO(), io.StringIO()
        with mock.patch.object(df, "Ollama", lambda *a, **k: fake), \
                mock.patch("sys.argv", ["describe_folders.py", str(self.root), "-j", "1", *argv]), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            try:
                df.state.run(df.main)
                code = 0
            except SystemExit as e:
                code = e.code
        return code, fake, out.getvalue() + err.getvalue()

    @property
    def result_path(self):
        return self.root / "Inbox/.ordnig/folders.toml"

    def result(self):
        return tomllib.loads(self.result_path.read_text(encoding="utf-8"))["folder"]


class Describe(Tmp):
    def test_describes_sorts_classes_and_marks_the_rest(self):
        self.archive()
        code, fake, out = self.run_tool()
        self.assertEqual(code, 0, out)
        r = self.result()
        self.assertEqual(sorted(r), ["documents/Bank/{year}", "documents/Versicherung", "home/Auto",
                                     "home/Inbox-like", "home/Neu"])
        bank = r["documents/Bank/{year}"]
        self.assertEqual(bank["status"], "described")
        self.assertIs(bank["reviewed"], False)
        self.assertEqual(bank["description"], ANSWER["description"])
        self.assertEqual(bank["documents"], 8); self.assertEqual(bank["with_text"], 8)
        self.assertEqual(len(bank["examples"]), 8)
        self.assertIn("2022/auszug_2022_1.txt", bank["examples"])
        self.assertEqual(r["home/Auto"]["status"], "too_few")
        self.assertIn("1 of 1", r["home/Auto"]["note"])
        self.assertEqual(r["home/Neu"]["status"], "empty")
        self.assertEqual(len(fake.calls), 2)                            # only the described ones
        self.assertEqual(fake.calls[0]["temperature"], 0.1)

    def test_prompt_has_neighbours_years_and_excerpts_only(self):
        self.archive()
        self.put("documents/Bank/Depot/d1.txt", BANK)
        _, fake, _ = self.run_tool("--only", "documents/Bank/*", "--samples", "3")
        user = fake.calls[0]["user"]
        self.assertIn("Folder: documents/Bank/{year}", user)
        self.assertIn("documents from 2019, 2020, 2021, 2022", user)
        self.assertIn("Parent folder: documents\n", user)
        self.assertIn("Neighbour folders: documents/Versicherung\n", user)
        self.assertIn("Subfolders: documents/Bank/Depot\n", user)
        self.assertEqual(user.count("--- Example"), 3)
        self.assertIn("German", fake.calls[0]["system"])

    def test_excerpt_cut_and_file_name_not_repeated(self):
        doc = {"rel": "B/brief.pdf", "text": "brief " + "a" * 300 + "b" * 300}
        user = df.prompt("B", [doc], 1, 1, [], ("", [], []), 300)
        self.assertIn("--- Example 1: brief.pdf\n" + "a" * 300 + "\n", user)
        self.assertNotIn("ab", user)

    def test_samples_spread_over_years(self):
        docs = [{"rel": f"B/{y}/d{i}.txt", "text": "x"} for y in (2019, 2020, 2021) for i in range(5)]
        picked = df.pick(docs, 3, self.root, "B/{year}")
        self.assertEqual(sorted(Path(d["rel"]).parent.name for d in picked), ["2019", "2020", "2021"])
        self.assertEqual(picked, df.pick(docs, 3, self.root, "B/{year}"))   # repeatable

    def test_excerpts_shrink_to_fit_the_context(self):
        self.assertEqual(df.excerpt_chars(8, 1500, 8192), 1500)
        small = df.excerpt_chars(8, 1500, 2048)
        self.assertLess(small, 1500)
        self.assertLessEqual(8 * small, (2048 - df.RESERVED_TOKENS) * df.CHARS_PER_TOKEN)

    def test_parallel_readers(self):
        self.archive()
        code, fake, out = self.run_tool("-j", "2")
        self.assertEqual(code, 0, out)
        self.assertEqual(len(fake.calls), 2)

    def test_ignore_from_rules(self):
        self.archive()
        self.put("Inbox/.ordnig/rules.toml", 'ignore = ["documents/Versicherung"]\n')
        self.run_tool()
        self.assertNotIn("documents/Versicherung", self.result())


class Rerun(Tmp):
    def test_reviewed_entries_are_kept_others_regenerated(self):
        self.archive()
        self.run_tool()
        text = self.result_path.read_text(encoding="utf-8")
        text = text.replace('[folder."documents/Versicherung"]\nstatus = "described"\nreviewed = false',
                            '[folder."documents/Versicherung"]\nstatus = "described"\nreviewed = true\nmine = "hand"')
        text += '\n[folder."documents/Gone"]\nreviewed = true\ndescription = "alt"\n'
        text += '\n[folder."documents/GoneToo"]\nreviewed = false\ndescription = "alt"\n'
        self.result_path.write_text(text, encoding="utf-8")
        other = dict(ANSWER, description="Neu beschrieben.")
        code, fake, out = self.run_tool(fake=FakeOllama([other]))
        self.assertEqual(code, 0, out)
        r = self.result()
        self.assertEqual(r["documents/Versicherung"]["mine"], "hand")
        self.assertEqual(r["documents/Versicherung"]["description"], ANSWER["description"])
        self.assertEqual(r["documents/Bank/{year}"]["description"], "Neu beschrieben.")
        self.assertEqual(r["documents/Gone"]["description"], "alt")          # reviewed: kept although gone
        self.assertNotIn("documents/GoneToo", r)
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("folder is gone: documents/Gone", out)

    def test_missing_only_and_only_keep_the_rest(self):
        self.archive()
        self.run_tool()
        code, fake, _ = self.run_tool("--missing-only")
        self.assertEqual((code, len(fake.calls)), (0, 0))
        code, fake, _ = self.run_tool("--only", "documents/Versicherung")
        self.assertEqual(len(fake.calls), 1)
        self.assertIn("documents/Bank/{year}", self.result())

    def test_broken_file_is_not_overwritten(self):
        self.archive()
        (self.root / "Inbox/.ordnig").mkdir(parents=True)
        self.result_path.write_text('[folder."a"]\nreviewed = "yes"\n', encoding="utf-8")
        code, fake, out = self.run_tool()
        self.assertEqual(code, 2)
        self.assertIn("reviewed must be true or false", out)
        self.assertEqual(self.result_path.read_text(encoding="utf-8"), '[folder."a"]\nreviewed = "yes"\n')
        self.result_path.write_text("not toml =", encoding="utf-8")
        self.assertEqual(self.run_tool()[0], 2)


class Failures(Tmp):
    def test_bad_answers_retry_then_error_and_go_on(self):
        self.archive()
        fake = FakeOllama(["nonsense", '{"description": ""}', OSError("connection reset")])
        code, fake, out = self.run_tool(fake=fake)
        self.assertEqual(code, 1, out)
        r = self.result()
        self.assertEqual(r["documents/Bank/{year}"]["status"], "error")
        self.assertIn("description missing", r["documents/Bank/{year}"]["note"])
        self.assertEqual(r["documents/Versicherung"]["status"], "described")   # retry after the reset
        self.assertEqual(len(fake.calls), 4)

    def test_parse_answer(self):
        self.assertEqual(df.parse_answer(json.dumps(ANSWER)),
                         (ANSWER["description"], ["Kontoauszug"], "Keine Versicherungen."))
        for bad in ("[]", '{"description": "x", "typical_documents": [], "not_here": ""}',
                    '{"description": "x", "typical_documents": ["a"]}'):
            with self.assertRaises(df.Failed):
                df.parse_answer(bad)

    def test_bad_options_and_missing_inbox(self):
        self.archive()
        self.assertEqual(self.run_tool("--samples", "0")[0], 2)
        self.assertEqual(self.run_tool("--inbox", str(self.root / "nope"))[0], 2)


class Toml(unittest.TestCase):
    def test_round_trip_of_awkward_text(self):
        with tempfile.TemporaryDirectory() as d:
            p = Path(d) / "f.toml"
            data = {'a/"b"\\c/{year}': {"status": "described", "reviewed": False,
                                       "description": 'Zeile 1\nZeile "2"\t\\ Grüße \x01',
                                       "typical_documents": ["Ä", 'b"'], "documents": 3, "extra": 1.5}}
            df.write_folders(p, data)
            self.assertEqual(tomllib.loads(p.read_text(encoding="utf-8"))["folder"], data)
            self.assertFalse((Path(d) / "f.toml.tmp").exists())


class Handler(http.server.BaseHTTPRequestHandler):
    """A minimal Ollama: /api/tags, /api/chat, /api/ps."""
    requests = []

    def log_message(self, *a):
        pass

    def reply(self, obj):
        body = json.dumps(obj).encode()
        self.send_response(200); self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(body))); self.end_headers(); self.wfile.write(body)

    def do_GET(self):
        if self.path == "/api/tags":
            self.reply({"models": [{"name": "qwen3:14b", "model": "qwen3:14b"}]})
        elif self.path == "/api/ps":
            self.reply({"models": [{"name": "qwen3:14b", "size": 100, "size_vram": 100}]})
        else:
            self.send_error(404)

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        Handler.requests.append((self.path, payload))
        self.reply({"message": {"role": "assistant", "content": json.dumps(ANSWER)}})


class Http(unittest.TestCase):
    def setUp(self):
        Handler.requests = []
        self.server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def tearDown(self):
        self.server.shutdown(); self.server.server_close()

    def test_request_shape(self):
        c = df.Ollama(self.url, "qwen3:14b", 10)
        c.check()
        self.assertEqual(df.parse_answer(c.chat("sys", "user", 0.1, 4096))[0], ANSWER["description"])
        path, p = Handler.requests[0]
        self.assertEqual(path, "/api/chat")
        self.assertEqual((p["model"], p["stream"], p["think"]), ("qwen3:14b", False, False))
        self.assertEqual(p["format"], df.SCHEMA)
        self.assertEqual(p["options"], {"temperature": 0.1, "num_ctx": 4096})
        self.assertEqual([m["role"] for m in p["messages"]], ["system", "user"])
        self.assertEqual(c.gpu_share(), 1.0)

    def test_missing_model_and_no_server_stop(self):
        with self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()):
            df.Ollama(self.url, "qwen3:8b", 10).check()
        self.assertEqual(e.exception.code, 2)
        with self.assertRaises(SystemExit) as e, contextlib.redirect_stderr(io.StringIO()):
            df.Ollama("http://127.0.0.1:9", "qwen3:14b", 2).check()
        self.assertEqual(e.exception.code, 2)


if __name__ == "__main__":
    unittest.main()
