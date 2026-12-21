"""
fake_ollama.py – stands in for Ollama in the smoke test (CI has no model).

Speaks the three endpoints sort uses and checks each chat request the way Ollama would rely on it
(format schema, temperature 0). Answers by keywords in the document:
  Kreditbank   -> Bank/{year}, year of the date after "Datum"
  Jahresbeitrag -> Versicherung, copy to Steuer/{year}, year after "Jahresbeitrag" (the reference year)
  otherwise    -> Versicherung, but unsure, no year
Usage: python3 fake_ollama.py PORTFILE   (binds a free port, writes it to PORTFILE)
"""
import http.server, json, re, sys


class BadRequest(Exception):
    """A request sort would not send to Ollama."""


def expect(condition, what):
    if not condition:
        raise BadRequest(what)


def year_after(word, text):
    m = re.search(word + r"[^\n]*?(?<!\d)(\d{4})(?!\d)", text)        # "Datum 03.11.2026" -> 2026
    return int(m.group(1)) if m else None


def answer(body):
    expect(body["format"]["properties"]["folder"]["enum"], "no folder list")
    expect(body["options"]["temperature"] == 0, "temperature")
    expect(body["stream"] is False, "stream")
    expect("year" in body["format"]["required"], "no year in the schema")
    text = body["messages"][-1]["content"]
    if "Kreditbank" in text:
        a = {"reason": "Kontoauszug", "folder": "Bank/{year}", "year": year_after("Datum", text),
             "copies": [], "confidence": 0.93}
    elif "Jahresbeitrag" in text:
        a = {"reason": "Jahresrechnung", "folder": "Versicherung", "year": year_after("Jahresbeitrag", text),
             "copies": ["Steuer/{year}"], "confidence": 0.88}
    else:
        a = {"reason": "unklar", "folder": "Versicherung", "year": None, "copies": [], "confidence": 0.3}
    expect(a["folder"] in body["format"]["properties"]["folder"]["enum"], "folder not offered")
    return {"message": {"role": "assistant", "content": json.dumps(a)}, "done": True, "done_reason": "stop"}


class Handler(http.server.BaseHTTPRequestHandler):
    def do_POST(self):
        body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/show":
            status, data = 200, {"capabilities": ["completion", "thinking"]}
        elif self.path == "/api/generate":
            status, data = 200, {"done": True}
        elif self.path == "/api/chat":
            try:
                expect(body.get("think") is False, "think not switched off")
                status, data = 200, answer(body)
            except (BadRequest, KeyError, TypeError) as e:
                status, data = 400, {"error": f"fake ollama: bad request: {e}"}
        else:
            status, data = 404, {"error": "not found"}
        raw = json.dumps(data).encode()
        self.send_response(status)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def log_message(self, *args):
        pass


if __name__ == "__main__":
    server = http.server.HTTPServer(("127.0.0.1", 0), Handler)
    with open(sys.argv[1], "w") as f:
        f.write(str(server.server_port))
    server.serve_forever()
