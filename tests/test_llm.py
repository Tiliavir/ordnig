"""Unit tests for src/llm.py: the answer check, and Model against a local HTTP server that
speaks Ollama's API (no model needed)."""
import http.server, importlib.util, json, threading, time, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"

def _load(name):
    spec = importlib.util.spec_from_file_location(name, SRC / f"{name}.py")
    mod = importlib.util.module_from_spec(spec); spec.loader.exec_module(mod)
    return mod
llm, folders = _load("llm"), _load("folders")

FOLDERS = folders.Folders([folders.Folder("Bank/{year}", "Kontoauszüge"), folders.Folder("Versicherung"),
                           folders.Folder("Steuer/{year}", "Steuerbescheide", copy_when="Jahresrechnungen, Dividenden")])
PATHS, COPY = FOLDERS.paths, FOLDERS.copy_paths


def answer(**kw):
    a = {"reason": "Kontoauszug der Bank", "folder": "Bank/{year}", "year": 2025, "copies": [], "confidence": 0.9}
    return json.dumps({**a, **kw})


def reply(content, **kw):
    return {"message": {"role": "assistant", "content": content}, "done": True, "done_reason": "stop", **kw}


class Parse(unittest.TestCase):
    def test_valid_answer(self):
        a = llm.parse(answer(copies=["Steuer/{year}"], reason="  Jahres-\n abrechnung "), PATHS, COPY)
        self.assertEqual(a, llm.Answer("Bank/{year}", ("Steuer/{year}",), 0.9, "Jahres- abrechnung", 2025))
        self.assertIsNone(llm.parse(answer(year=None), PATHS, COPY).year)      # no year in the document

    def test_copy_equal_to_folder_and_duplicates_are_dropped(self):
        a = llm.parse(answer(folder="Steuer/{year}", copies=["Steuer/{year}", "Steuer/{year}"]), PATHS, COPY)
        self.assertEqual(a.copies, ())

    def test_invalid_answers(self):
        cases = {"not json": "not JSON", "[1]": "not a JSON object",
                 json.dumps({"folder": "Bank/{year}"}): "without reason, year, copies, confidence",
                 answer(year="2025"): "year is not a whole number",
                 answer(year=2025.5): "year is not a whole number",
                 answer(year=True): "year is not a whole number",
                 answer(folder="Urlaub"): "folder not in folders.toml",
                 answer(folder="Bank/2026"): "folder not in folders.toml",       # a year is not a folder
                 answer(copies=["Versicherung"]): "without copy_when",
                 answer(copies="Steuer/{year}"): "without copy_when",
                 answer(confidence=1.5): "confidence",
                 answer(confidence="hoch"): "confidence",
                 answer(confidence=True): "confidence",
                 answer(reason=3): "reason"}
        for content, msg in cases.items():
            with self.subTest(content=content), self.assertRaises(llm.LLMError) as e:
                llm.parse(content, PATHS, COPY)
            self.assertIn(msg, str(e.exception))
        with self.assertRaises(llm.LLMError):
            llm.parse(None, PATHS, COPY)


class Prompt(unittest.TestCase):
    def test_system_prompt_lists_folders_and_copy_conditions(self):
        p = llm.system_prompt(*FOLDERS.listing())
        for line in ("- Bank/{year}: Kontoauszüge\n", "- Versicherung\n", "- Steuer/{year}: Jahresrechnungen, Dividenden"):
            self.assertIn(line, p)
        self.assertIn('"copies" is always empty', llm.system_prompt(["- Bank/{year}"], []))

    def test_schema_restricts_folders_and_copies(self):
        s = llm.schema(PATHS, COPY)
        self.assertEqual(s["properties"]["folder"]["enum"], PATHS)
        self.assertEqual(s["properties"]["copies"]["items"]["enum"], COPY)
        self.assertEqual(list(s["properties"])[:3], ["reason", "folder", "year"])   # why first, then the folder
        self.assertEqual(s["properties"]["year"]["type"], ["integer", "null"])
        self.assertIn("year", s["required"])
        self.assertEqual(llm.schema(PATHS, [])["properties"]["copies"]["maxItems"], 0)


class Model(unittest.TestCase):
    """Model against a local server: respond[path] is (status, JSON or bytes) or a function of the body."""
    def setUp(self):
        test = self
        self.seen, self.respond = [], {"/api/show": (200, {"capabilities": ["completion"]}),
                                       "/api/generate": (200, {"done": True}),
                                       "/api/chat": (200, reply(answer()))}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.seen.append((self.path, body))
                r = test.respond[self.path]
                status, data = r(body) if callable(r) else r
                raw = data if isinstance(data, bytes) else json.dumps(data).encode()
                try:
                    self.send_response(status); self.send_header("Content-Length", str(len(raw))); self.end_headers()
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass                                     # the client gave up (timeout test)

            def log_message(self, *a):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_port}/"

    def tearDown(self):
        self.server.shutdown(); self.server.server_close()

    def model(self, **kw):
        return llm.Model(self.url, "qwen3:4b", FOLDERS, **kw)

    def error(self, call):
        with self.assertRaises(llm.LLMError) as e:
            call()
        return str(e.exception)

    def test_request_sends_start_of_text_schema_and_low_temperature(self):
        m = self.model(chars=10, timeout=7)
        m.prepare()
        self.assertEqual(m.ask("auszug.pdf", "0123456789ABCDEF").folder, "Bank/{year}")
        path, body = self.seen[-1]
        self.assertEqual((path, body["model"], body["stream"], body["options"]["temperature"]),
                         ("/api/chat", "qwen3:4b", False, 0))
        self.assertEqual(body["format"], m.schema)
        self.assertEqual(body["messages"][0]["content"], m.system)        # same prefix for every file
        self.assertTrue(body["messages"][1]["content"].endswith("\n0123456789"))
        self.assertIn("auszug.pdf", body["messages"][1]["content"])
        self.assertNotIn("think", body)                                   # model cannot think

    def test_prepare_checks_and_loads_the_model(self):
        self.model().prepare()
        self.assertEqual([(p, b["model"]) for p, b in self.seen], [("/api/show", "qwen3:4b"), ("/api/generate", "qwen3:4b")])

    def test_thinking_switched_off_for_thinking_models(self):
        self.respond["/api/show"] = (200, {"capabilities": ["completion", "thinking"]})
        m = self.model()
        m.prepare(); m.ask("a.pdf", "text")
        self.assertIs(self.seen[-1][1]["think"], False)

    def test_prepare_fails_without_model_or_too_small_context(self):
        self.respond["/api/show"] = (404, {"error": "model 'qwen3:4b' not found"})
        self.assertEqual(self.error(self.model().prepare),
                         "model qwen3:4b not pulled (with compose: docker compose run --rm model): "
                         "HTTP 404: model 'qwen3:4b' not found")
        self.assertIn("--num-ctx", self.error(self.model(chars=5000, num_ctx=1024).prepare))

    def test_errors_of_a_single_document(self):
        for rep, msg in (((500, {"error": "out of memory"}), "HTTP 500: out of memory"),
                         ((200, b"<html>proxy</html>"), "broken response"),
                         ((200, [1]), "no JSON object"),
                         ((200, {"error": "x"}), "response without message"),
                         ((200, reply(answer(), done_reason="length")), "answer cut off"),
                         ((200, reply(answer(folder="Urlaub"))), "not in folders.toml")):
            self.respond["/api/chat"] = rep
            with self.subTest(msg=msg):
                self.assertIn(msg, self.error(lambda: self.model().ask("a.pdf", "text")))

    def test_timeout(self):
        def slow(body):
            time.sleep(1.5); return 200, reply(answer())
        self.respond["/api/chat"] = slow
        self.assertEqual(self.error(lambda: self.model(timeout=0.3).ask("a.pdf", "text")), "no answer within 0.3 s")

    def test_unreachable(self):
        self.tearDown()
        self.assertIn("not reachable", self.error(self.model().prepare))
        self.setUp()


if __name__ == "__main__":
    unittest.main()
