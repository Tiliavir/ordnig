"""
llm.py – asks a local language model (Ollama) where an incoming document belongs.

The model gets the start of the document and the fixed folder list of folders.yaml. Ollama's
structured output (format = JSON schema) restricts the answer to those folders; the answer is
still checked here, because a model may ignore the schema. A folder outside the list, a broken
answer, an HTTP error or a timeout is an LLMError: sort then puts the file into the review folder.

`Ollama` is the only part that talks HTTP (stdlib urllib); tests replace it with a fake that has
the same three methods (show, load, chat).
"""
import json, urllib.error, urllib.request
from dataclasses import dataclass

URL, MODEL = "http://ollama:11434", "qwen3:4b"   # the service name in compose.yaml; any host works
DEFAULTS = {"chars": 1500, "confidence": 0.7, "timeout": 120, "num_ctx": 8192}
KEEP_ALIVE = "15m"        # the model stays loaded between the files of a run
LOAD_TIMEOUT = 600        # first load from disk, on a CPU machine
CHARS_PER_TOKEN = 3       # rough and on the safe side (German text, paths)
ANSWER_TOKENS = 300       # room for the JSON answer


class LLMError(Exception):
    """The model gave no usable answer; the reason is in the message, status for HTTP errors."""

    def __init__(self, msg, status=None):
        super().__init__(msg)
        self.status = status


@dataclass(frozen=True)
class Answer:
    folder: str           # one of the folder paths, {year} not filled in
    copies: tuple         # folder paths with a copy condition, without folder
    confidence: float     # 0–1, as the model rates itself
    reason: str


class Ollama:
    """Ollama's HTTP API: https://docs.ollama.com/api"""

    def __init__(self, url: str):
        self.url = url.rstrip("/")

    def _call(self, path, body, timeout):
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            try:
                detail = json.loads(detail).get("error", detail)
            except (ValueError, AttributeError):
                pass
            raise LLMError(f"HTTP {e.code}: {str(detail).strip()[:200]}", e.code) from None
        except urllib.error.URLError as e:
            if isinstance(e.reason, TimeoutError):
                raise LLMError(f"no answer within {timeout} s") from None
            raise LLMError(f"{self.url} not reachable: {e.reason}") from None
        except TimeoutError:
            raise LLMError(f"no answer within {timeout} s") from None
        except OSError as e:
            raise LLMError(f"{self.url}: {e}") from None
        except ValueError as e:
            raise LLMError(f"broken response from {self.url}: {e}") from None

    def show(self, model):
        """Model details; HTTP 404 when the model is not pulled."""
        return self._call("/api/show", {"model": model}, 30)

    def load(self, model, timeout):
        """A request without prompt loads the model into memory."""
        self._call("/api/generate", {"model": model, "keep_alive": KEEP_ALIVE}, timeout)

    def chat(self, payload, timeout):
        return self._call("/api/chat", payload, timeout)


def system_prompt(folders):
    """The fixed part of every request: first in the prompt, so Ollama reuses it between files."""
    lines = ["You file incoming documents (letters, bills, statements, e-mails) into a personal archive.",
             "Pick the one folder from the list below where the document belongs.",
             '"{year}" in a folder stands for the year folder; it is filled in later, never choose a year.',
             "", "Folders:"]
    lines += [f"- {f['path']}" + (f": {f['description']}" if f.get("description") else "") for f in folders]
    copies = [f for f in folders if f.get("copy_when")]
    if copies:
        lines += ["", "Some documents are needed in a second place too. Add a folder to \"copies\" only",
                  "if the document matches the condition given for that folder:"]
        lines += [f"- {f['path']}: {f['copy_when']}" for f in copies]
    else:
        lines += ["", '"copies" is always empty.']
    lines += ["", "Answer with JSON:",
              "- reason: one short sentence why, in the language of the document",
              "- folder: exactly one folder from the list",
              "- copies: folders from the copy list the document also belongs in, else []",
              "- confidence: 0 to 1, how sure you are that the folder is right; low if no folder fits well"]
    return "\n".join(lines)


def schema(paths, copy_paths):
    """JSON schema for Ollama's format parameter. reason comes first: the model writes why
    before it picks the folder."""
    copies = {"type": "array", "items": {"type": "string", "enum": list(copy_paths)}} if copy_paths \
        else {"type": "array", "maxItems": 0}
    return {"type": "object",
            "properties": {"reason": {"type": "string"},
                           "folder": {"type": "string", "enum": list(paths)},
                           "copies": copies,
                           "confidence": {"type": "number", "minimum": 0, "maximum": 1}},
            "required": ["reason", "folder", "copies", "confidence"]}


def parse(content, paths, copy_paths):
    """The model's answer -> Answer. Anything outside the schema or the folder list: LLMError."""
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        raise LLMError(f"answer is not JSON: {str(content)[:80]!r}") from None
    if not isinstance(data, dict):
        raise LLMError("answer is not a JSON object")
    missing = [k for k in ("reason", "folder", "copies", "confidence") if k not in data]
    if missing:
        raise LLMError(f"answer without {', '.join(missing)}")
    folder, copies, conf, reason = data["folder"], data["copies"], data["confidence"], data["reason"]
    if folder not in paths:
        raise LLMError(f"folder not in folders.yaml: {folder!r}")
    if not isinstance(copies, list) or any(c not in copy_paths for c in copies):
        raise LLMError(f"copy to a folder without copy_when: {copies!r}")
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
        raise LLMError(f"confidence not between 0 and 1: {conf!r}")
    if not isinstance(reason, str):
        raise LLMError("reason is not a text")
    return Answer(folder, tuple(dict.fromkeys(c for c in copies if c != folder)), float(conf),
                  " ".join(reason.split()))


class Classifier:
    """Asks the model for one document at a time (sequentially: one model, one CPU)."""

    def __init__(self, client, model, folders, chars=DEFAULTS["chars"], timeout=DEFAULTS["timeout"],
                 num_ctx=DEFAULTS["num_ctx"]):
        self.client, self.model, self.chars, self.timeout, self.num_ctx = client, model, chars, timeout, num_ctx
        self.paths = [f["path"] for f in folders]
        self.copy_paths = [f["path"] for f in folders if f.get("copy_when")]
        self.system = system_prompt(folders)
        self.schema = schema(self.paths, self.copy_paths)
        self.thinks = False

    def prepare(self):
        """Before the first file: model pulled, prompt fits its context, model loaded. LLMError if not."""
        need = (len(self.system) + self.chars + 200) // CHARS_PER_TOKEN + ANSWER_TOKENS
        if need > self.num_ctx:
            raise LLMError(f"folder list and {self.chars} characters need about {need} tokens, "
                           f"more than --num-ctx {self.num_ctx}: raise --num-ctx or shorten the descriptions")
        try:
            info = self.client.show(self.model)
        except LLMError as e:
            if e.status == 404:
                raise LLMError(f"model {self.model} not pulled: {e} (with compose: docker compose run --rm model)") from None
            raise
        # think=false switches off the reasoning of thinking models (slow on a CPU); other models
        # refuse the field, so it is only sent to models that support it.
        self.thinks = "thinking" in (info.get("capabilities") or [])
        self.client.load(self.model, max(self.timeout, LOAD_TIMEOUT))

    def payload(self, name, text):
        p = {"model": self.model, "stream": False, "keep_alive": KEEP_ALIVE, "format": self.schema,
             "options": {"temperature": 0, "num_ctx": self.num_ctx},
             "messages": [{"role": "system", "content": self.system},
                          {"role": "user", "content": f"File name: {name}\n\nStart of the document:\n"
                                                      f"{text[:self.chars]}"}]}
        if self.thinks:
            p["think"] = False
        return p

    def ask(self, name, text):
        """-> Answer, or LLMError (no answer, timeout, answer outside the folder list)."""
        resp = self.client.chat(self.payload(name, text), self.timeout)
        if not isinstance(resp, dict) or not isinstance(resp.get("message"), dict):
            raise LLMError("response without message")
        if resp.get("done_reason") == "length":
            raise LLMError("answer cut off")
        return parse(resp["message"].get("content"), self.paths, self.copy_paths)
