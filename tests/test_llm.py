"""Unit tests for src/llm.py. Ollama is replaced by FakeOllama (same methods, no HTTP)."""
import http.server, importlib.util, json, threading, time, unittest
from pathlib import Path

SRC = Path(__file__).resolve().parent.parent / "src"
spec = importlib.util.spec_from_file_location("llm", SRC / "llm.py")
llm = importlib.util.module_from_spec(spec); spec.loader.exec_module(llm)

FOLDERS = [{"path": "Bank/{year}", "description": "Kontoauszüge", "copy_when": ""},
           {"path": "Versicherung", "description": "", "copy_when": ""},
           {"path": "Steuer/{year}", "description": "Steuerbescheide", "copy_when": "Jahresrechnungen, Dividenden"}]
PATHS, COPY = ["Bank/{year}", "Versicherung", "Steuer/{year}"], ["Steuer/{year}"]


def answer(**kw):
    a = {"reason": "Kontoauszug der Bank", "folder": "Bank/{year}", "copies": [], "confidence": 0.9}
    return json.dumps({**a, **kw})


class FakeOllama:
    """Records the requests; replies with `reply` (a dict, or an exception to raise)."""
    def __init__(self, reply=None, capabilities=("completion",), show_error=None):
        self.reply, self.capabilities, self.show_error = reply, list(capabilities), show_error
        self.calls = []

    def show(self, model):
        self.calls.append(("show", model))
        if self.show_error:
            raise self.show_error
        return {"capabilities": self.capabilities}

    def load(self, model, timeout):
        self.calls.append(("load", model, timeout))

    def chat(self, payload, timeout):
        self.calls.append(("chat", payload, timeout))
        if isinstance(self.reply, Exception):
            raise self.reply
        return self.reply


def reply(content, **kw):
    return {"message": {"role": "assistant", "content": content}, "done": True, "done_reason": "stop", **kw}


class Parse(unittest.TestCase):
    def test_valid_answer(self):
        a = llm.parse(answer(copies=["Steuer/{year}"], reason="  Jahres-\n abrechnung "), PATHS, COPY)
        self.assertEqual(a, llm.Answer("Bank/{year}", ("Steuer/{year}",), 0.9, "Jahres- abrechnung"))

    def test_copy_equal_to_folder_and_duplicates_are_dropped(self):
        a = llm.parse(answer(folder="Steuer/{year}", copies=["Steuer/{year}", "Steuer/{year}"]), PATHS, COPY)
        self.assertEqual(a.copies, ())

    def test_invalid_answers(self):
        cases = {"not json": "not JSON", "[1]": "not a JSON object",
                 json.dumps({"folder": "Bank/{year}"}): "without reason, copies, confidence",
                 answer(folder="Urlaub"): "folder not in folders.yaml",
                 answer(folder="Bank/2026"): "folder not in folders.yaml",       # a year is not a folder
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
        p = llm.system_prompt(FOLDERS)
        for line in ("- Bank/{year}: Kontoauszüge", "- Versicherung\n", "- Steuer/{year}: Jahresrechnungen, Dividenden"):
            self.assertIn(line, p)
        self.assertIn('"copies" is always empty', llm.system_prompt(FOLDERS[:2]))

    def test_schema_restricts_folders_and_copies(self):
        s = llm.schema(PATHS, COPY)
        self.assertEqual(s["properties"]["folder"]["enum"], PATHS)
        self.assertEqual(s["properties"]["copies"]["items"]["enum"], COPY)
        self.assertEqual(list(s["properties"])[0], "reason")              # why first, then the folder
        self.assertEqual(llm.schema(PATHS, [])["properties"]["copies"]["maxItems"], 0)


class Classify(unittest.TestCase):
    def test_payload_sends_start_of_text_schema_and_low_temperature(self):
        fake = FakeOllama(reply(answer()))
        c = llm.Classifier(fake, "qwen3:4b", FOLDERS, chars=10, timeout=7)
        c.prepare()
        self.assertEqual(c.ask("auszug.pdf", "0123456789ABCDEF").folder, "Bank/{year}")
        _, payload, timeout = fake.calls[-1]
        self.assertEqual(timeout, 7)
        self.assertEqual((payload["model"], payload["stream"], payload["options"]["temperature"]), ("qwen3:4b", False, 0))
        self.assertEqual(payload["format"], c.schema)
        self.assertEqual(payload["messages"][0]["content"], c.system)     # same prefix for every file
        self.assertTrue(payload["messages"][1]["content"].endswith("\n0123456789"))
        self.assertIn("auszug.pdf", payload["messages"][1]["content"])
        self.assertNotIn("think", payload)                                # model cannot think

    def test_thinking_switched_off_for_thinking_models(self):
        fake = FakeOllama(reply(answer()), capabilities=("completion", "thinking"))
        c = llm.Classifier(fake, "qwen3:4b", FOLDERS)
        c.prepare()
        c.ask("a.pdf", "text")
        self.assertIs(fake.calls[-1][1]["think"], False)

    def test_prepare_loads_the_model_with_a_long_timeout(self):
        fake = FakeOllama()
        llm.Classifier(fake, "m", FOLDERS, timeout=5).prepare()
        self.assertEqual(fake.calls, [("show", "m"), ("load", "m", llm.LOAD_TIMEOUT)])

    def test_prepare_fails_without_model_or_too_small_context(self):
        fake = FakeOllama(show_error=llm.LLMError("HTTP 404: model 'm' not found", 404))
        with self.assertRaises(llm.LLMError) as e:
            llm.Classifier(fake, "m", FOLDERS).prepare()
        self.assertIn("model m not pulled", str(e.exception))
        fake = FakeOllama(show_error=llm.LLMError("http://x not reachable: refused"))
        with self.assertRaises(llm.LLMError) as e:
            llm.Classifier(fake, "m", FOLDERS).prepare()
        self.assertEqual(str(e.exception), "http://x not reachable: refused")
        with self.assertRaises(llm.LLMError) as e:
            llm.Classifier(FakeOllama(), "m", FOLDERS, chars=5000, num_ctx=1024).prepare()
        self.assertIn("--num-ctx", str(e.exception))

    def test_errors_of_a_single_document(self):
        for rep, msg in ((llm.LLMError("no answer within 1 s"), "no answer"),
                         ({"error": "x"}, "without message"),
                         (reply(answer(), done_reason="length"), "cut off"),
                         (reply(answer(folder="Urlaub")), "not in folders.yaml")):
            with self.subTest(msg=msg), self.assertRaises(llm.LLMError) as e:
                llm.Classifier(FakeOllama(rep), "m", FOLDERS).ask("a.pdf", "text")
            self.assertIn(msg, str(e.exception))


class Http(unittest.TestCase):
    """The real client against a tiny local server: errors become LLMError."""
    def setUp(self):
        test = self
        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                test.seen.append((self.path, body))
                status, data = test.respond(self.path, body)
                raw = data if isinstance(data, bytes) else json.dumps(data).encode()
                try:
                    self.send_response(status); self.send_header("Content-Length", str(len(raw))); self.end_headers()
                    self.wfile.write(raw)
                except (BrokenPipeError, ConnectionResetError):
                    pass                                     # the client gave up (timeout test)
            def log_message(self, *a): pass
        self.seen = []
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        self.client = llm.Ollama(f"http://127.0.0.1:{self.server.server_port}/")

    def tearDown(self):
        self.server.shutdown(); self.server.server_close()

    def test_chat_round_trip(self):
        self.respond = lambda path, body: (200, reply(answer()))
        self.assertEqual(self.client.chat({"model": "m"}, 5)["message"]["content"], answer())
        self.assertEqual(self.seen, [("/api/chat", {"model": "m"})])

    def test_http_error_carries_ollamas_message(self):
        self.respond = lambda path, body: (404, {"error": "model 'm' not found"})
        with self.assertRaises(llm.LLMError) as e:
            self.client.show("m")
        self.assertEqual((str(e.exception), e.exception.status), ("HTTP 404: model 'm' not found", 404))

    def test_broken_response(self):
        self.respond = lambda path, body: (200, b"<html>proxy</html>")
        with self.assertRaises(llm.LLMError) as e:
            self.client.chat({}, 5)
        self.assertIn("broken response", str(e.exception))

    def test_timeout(self):
        def slow(path, body):
            time.sleep(1.5); return 200, reply(answer())
        self.respond = slow
        with self.assertRaises(llm.LLMError) as e:
            self.client.chat({}, 0.3)
        self.assertEqual(str(e.exception), "no answer within 0.3 s")

    def test_unreachable(self):
        self.tearDown()
        with self.assertRaises(llm.LLMError) as e:
            self.client.chat({}, 2)
        self.assertIn("not reachable", str(e.exception))
        self.setUp()


if __name__ == "__main__":
    unittest.main()
