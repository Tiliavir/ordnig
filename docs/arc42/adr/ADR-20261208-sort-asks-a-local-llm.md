# `sort` asks a local language model

Status: Proposed (2026-12-08)

Supersedes [How `sort` decides](ADR-20261116-how-sort-decides.md) and point 1 of
[Copies only through rules](ADR-20261117-copies-only-through-rules.md).

## Decision

1. **The owner describes the folders:** `<inbox>/.ordnig/folders.toml` lists every folder
   `sort` may file into, each with an optional `description`, `year` pattern and `copy_when`
   (documents that need a copy there too). Required; the archive is no longer read to learn.
2. **A language model decides:** for each inbox file the model gets the file name, the first
   `--chars` characters (default 1500) and the folder list, and answers in a fixed JSON schema
   (Ollama `format`): `reason`, `folder`, `copies`, `confidence`. Temperature 0. No rules, no
   similarity search, no fallback to either.
3. **Local and replaceable:** the model runs in Ollama, by default `qwen3:4b` on the CPU next
   to ordnig ([`compose.yaml`](../../../compose.yaml)); URL and model are options, so a
   bigger model on another machine needs no code change. Only ordnig's own HTTP client
   (stdlib `urllib`) talks to it.
4. **Checked, not trusted:** a folder or copy outside `folders.toml`, a broken answer, an
   error, a timeout or a confidence below `--confidence` (default 0.7) sends the file to the
   review folder with the reason and the model's suggestion. Ollama unreachable or the model
   missing stops the run (exit 2) before the first file.
5. **Year stays deterministic:** `{year}` comes from the newest date in the text or the
   folder's `year` pattern, as before; copies use the newest date.
6. **`--eval` asks the model** about a sample of filed documents (default 300) and reports
   accuracy per confidence and seconds per document, so the owner picks the threshold.

## Why

1. A folder name alone does not say what belongs in it, and similarity needs many examples
   per folder: new senders, rare folders and short letters ended up in review. A sentence per
   folder is cheaper to keep right than regular expressions, and nothing has to read the whole
   archive (hours on a large archive, plus a cache and a guard for it). *Gall*: replace the part
   that does not work, keep the simple flow around it (preview, review folder, safe moves).
2. Which documents need a second copy ("annual bills", "dividends") is a question of meaning,
   which a model answers better than patterns; the owner still states the condition. One way
   to decide keeps the behaviour explainable: the report names the model's reason.
3. Documents are private: they never leave the owner's hardware unless the owner points the
   URL elsewhere. Ollama runs on CPUs and GPUs and serves many open models (*Lindy*: a
   widely used runtime, no own inference code). A 4-bit 4B model fits a 16 GB notebook.
4. Models ignore schemas now and then, and their confidence is self-rated, not calibrated.
   ordnig is strict about what it acts on (the opposite of *Postel*): a misfiled letter is
   worse than one to look at. Without Ollama every file would land in review silently; stopping says
   what is wrong.
5. Dates are found reliably by patterns; a model guessing a year adds an error source and
   tokens.
6. The threshold depends on model, archive and descriptions; only a measurement on the
   owner's own documents tells.

## Consequences

- The folder file is TOML (`folders.toml`, stdlib `tomllib`, like the rules file before it). 0.10
  read `folders.yaml`, which needed PyYAML for no gain; since 0.11 TOML.
- Speed is bounded by the model: a few seconds per document on a CPU, sequentially. The
  folder list goes first in every prompt, so Ollama reuses it between documents.
- A long folder list needs a larger `--num-ctx`; ordnig estimates the size and stops (exit 2)
  instead of letting Ollama cut the prompt.
- Results depend on the model version: pin model and Ollama, run `--eval` after a change.
