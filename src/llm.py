"""
llm.py – the language model `sort` asks where a document belongs (Ollama, local by default).

Interface: Model(...).prepare() once, then Model.ask(file name, text) -> Answer per document;
LLMError when there is no usable answer. Everything about Ollama stays in here: its HTTP API
(stdlib urllib), the request (folder list first, then the start of the document; temperature 0;
the answer forced into a JSON schema with the listed folders as the only choices, plus the year
the document is about) and checking the answer again, because a model may ignore the schema.
Tests check the protocol against a local HTTP server; `sort`'s tests replace Model as a whole.
"""
import json, urllib.error, urllib.request
from dataclasses import dataclass
from typing import Optional

URL, MODEL = "http://ollama:11434", "qwen3:4b"   # the service name in compose.yaml; any host works
DEFAULTS = {"chars": 1500, "confidence": 0.7, "timeout": 120, "num_ctx": 8192}
KEEP_ALIVE = "15m"        # the model stays loaded between the files of a run
LOAD_TIMEOUT = 600        # first load from disk, on a CPU machine
CHARS_PER_TOKEN = 3       # rough and on the safe side (German text, paths)
ANSWER_TOKENS = 300       # room for the JSON answer


class LLMError(Exception):
    """The model gave no usable answer; the reason is in the message."""


@dataclass(frozen=True)
class Answer:
    folder: str           # one of the listed folders, {year} not filled in
    copies: tuple         # folders with copy_when, without folder
    confidence: float     # 0–1, as the model rates itself
    reason: str
    year: Optional[int] = None   # the year the document is about; None if the model saw none


class Model:
    """Asks the model for one document at a time (sequentially: one model, one CPU)."""

    def __init__(self, url, name, folders, chars=DEFAULTS["chars"], timeout=DEFAULTS["timeout"],
                 num_ctx=DEFAULTS["num_ctx"]):
        self.url, self.name, self.chars, self.timeout, self.num_ctx = url.rstrip("/"), name, chars, timeout, num_ctx
        self.paths, self.copy_paths = folders.paths, folders.copy_paths
        self.system = system_prompt(*folders.listing())
        self.schema = schema(self.paths, self.copy_paths)
        self.thinks = False

    def prepare(self):
        """Before the first file: prompt fits the context, model pulled and loaded. LLMError if not."""
        need = (len(self.system) + self.chars + 200) // CHARS_PER_TOKEN + ANSWER_TOKENS
        if need > self.num_ctx:
            raise LLMError(f"folder list and {self.chars} characters need about {need} tokens, "
                           f"more than --num-ctx {self.num_ctx}: raise --num-ctx or shorten the descriptions")
        info = self._call("/api/show", {"model": self.name}, 30,
                          {404: f"model {self.name} not pulled (with compose: docker compose run --rm model)"})
        # think=false switches off the reasoning of thinking models (slow on a CPU); other models
        # refuse the field, so it is only sent to models that support it.
        self.thinks = "thinking" in (info.get("capabilities") or [])
        self._call("/api/generate", {"model": self.name, "keep_alive": KEEP_ALIVE}, max(self.timeout, LOAD_TIMEOUT))

    def ask(self, name, text):
        """-> Answer, or LLMError (no answer, timeout, answer outside the folder list)."""
        body = {"model": self.name, "stream": False, "keep_alive": KEEP_ALIVE, "format": self.schema,
                "options": {"temperature": 0, "num_ctx": self.num_ctx},
                "messages": [{"role": "system", "content": self.system},
                             {"role": "user", "content": f"File name: {name}\n\nStart of the document:\n"
                                                         f"{text[:self.chars]}"}]}
        if self.thinks:
            body["think"] = False
        resp = self._call("/api/chat", body, self.timeout)
        if not isinstance(resp.get("message"), dict):
            raise LLMError("response without message")
        if resp.get("done_reason") == "length":
            raise LLMError("answer cut off")
        return parse(resp["message"].get("content"), self.paths, self.copy_paths)

    def _call(self, path, body, timeout, meaning=None):
        """POST to Ollama -> JSON object; every failure is an LLMError. meaning: text per HTTP status."""
        req = urllib.request.Request(self.url + path, data=json.dumps(body).encode("utf-8"),
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=timeout) as r:
                data = json.load(r)
        except urllib.error.HTTPError as e:
            detail = e.read().decode("utf-8", "replace")
            try:
                detail = json.loads(detail).get("error", detail)
            except (ValueError, AttributeError):
                pass
            msg = f"HTTP {e.code}: {str(detail).strip()[:200]}"
            raise LLMError(f"{meaning[e.code]}: {msg}" if meaning and e.code in meaning else msg) from None
        except OSError as e:          # URLError (connect, timeout while connecting), TimeoutError (reading)
            reason = getattr(e, "reason", e)
            if isinstance(reason, TimeoutError):
                raise LLMError(f"no answer within {timeout} s") from None
            raise LLMError(f"{self.url} not reachable: {reason}") from None
        except ValueError as e:
            raise LLMError(f"broken response from {self.url}: {e}") from None
        if not isinstance(data, dict):
            raise LLMError(f"broken response from {self.url}: no JSON object")
        return data


def system_prompt(folder_lines, copy_lines):
    """The fixed part of every request: first in the prompt, so Ollama reuses it between files."""
    lines = ["You file incoming documents (letters, bills, statements, e-mails) into a personal archive.",
             "Pick the one folder from the list below where the document belongs.",
             '"{year}" in a folder stands for the year folder; it is filled in with "year", never choose a year folder.',
             "", "Folders:", *folder_lines, ""]
    if copy_lines:
        lines += ["Some documents are needed in a second place too. Add a folder to \"copies\" only",
                  "if the document matches the condition given for that folder:", *copy_lines]
    else:
        lines += ['"copies" is always empty.']
    lines += ["", "Answer with JSON:",
              "- reason: one short sentence why, in the language of the document",
              "- folder: exactly one folder from the list",
              "- year: the year the document is about: the billing period, tax year, contribution year or",
              "  statement date (an annual statement for 2025 sent in January 2026 is 2025); for documents",
              "  without such a period, the year of the document's date; null if the document shows no year",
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
                           "year": {"type": ["integer", "null"]},
                           "copies": copies,
                           "confidence": {"type": "number", "minimum": 0, "maximum": 1}},
            "required": ["reason", "folder", "year", "copies", "confidence"]}


def parse(content, paths, copy_paths):
    """The model's answer -> Answer. Anything outside the schema or the folder list: LLMError."""
    try:
        data = json.loads(content)
    except (TypeError, ValueError):
        raise LLMError(f"answer is not JSON: {str(content)[:80]!r}") from None
    if not isinstance(data, dict):
        raise LLMError("answer is not a JSON object")
    missing = [k for k in ("reason", "folder", "year", "copies", "confidence") if k not in data]
    if missing:
        raise LLMError(f"answer without {', '.join(missing)}")
    folder, copies, conf, reason = data["folder"], data["copies"], data["confidence"], data["reason"]
    if folder not in paths:
        raise LLMError(f"folder not in folders.toml: {folder!r}")
    if not isinstance(copies, list) or any(c not in copy_paths for c in copies):
        raise LLMError(f"copy to a folder without copy_when: {copies!r}")
    if isinstance(conf, bool) or not isinstance(conf, (int, float)) or not 0 <= conf <= 1:
        raise LLMError(f"confidence not between 0 and 1: {conf!r}")
    if not isinstance(reason, str):
        raise LLMError("reason is not a text")
    year = data["year"]
    if year is not None and (isinstance(year, bool) or not isinstance(year, int)):
        raise LLMError(f"year is not a whole number: {year!r}")
    return Answer(folder, tuple(dict.fromkeys(c for c in copies if c != folder)), float(conf),
                  " ".join(reason.split()), year)
