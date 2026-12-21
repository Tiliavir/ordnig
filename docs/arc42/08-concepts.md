# 8 Crosscutting concepts

## No data loss

- Originals are never changed; copies go next to them (`x.odt`, `x_pdfa.pdf`).
- Nothing is overwritten: name collisions get a free name (`_2`, `x.rtf.odt`).
- Moves across file systems: copy → fsync → compare SHA-256 → delete original.
- `preview` and the read-only commands work with the archive mounted `:ro`.
- Unclear cases are parked (review folder `_Review/`, log status `error`), never guessed.

## State: one `.ordnig` folder

Location: always `<inbox>/.ordnig/`; the inbox is `<archive>/Inbox` or `--inbox`,
never searched for. Writers stop (exit 2) when the inbox is missing
([ADR](adr/ADR-20261125-defaults-no-searching.md)).

| File | Written by | Content |
| --- | --- | --- |
| `folders.toml` | owner | folders `sort` may file into: description, copy condition; review folder |
| `sort-log.csv` | `sort --apply` | every filed file (with SHA-256), copy and review decision |
| `run-log.csv` | `run` | every conversion; newest row per file wins |
| `manifest.sha256` | `run`, first `check` | checksum baseline for `verify` (`sha256sum` format) |
| `version.json` | all writers | format of the folder and the ordnig version that set it |
| `lock` | all writers | POSIX lock for the whole run; names the holder |

The checksum baseline lives in `.ordnig` ([ADR](adr/ADR-20261117-state-folder.md)).
An older ordnig refuses a newer format (exit 2). Before production nothing is
migrated: a state folder of an older format or with the German file names of
versions up to 0.9 is refused (exit 2) and has to be moved away
([ADR](adr/ADR-20261125-no-migrations-before-production.md)).

Paths in `run-log.csv` are relative to the archive root, so the log survives any
mount point ([ADR](adr/ADR-20261117-state-folder.md)).

<a id="exit-codes"></a>
## Exit codes

| Code | Meaning |
| ---: | --- |
| 0 | done |
| 1 | errors in single files (`sort`, `run`), changed or missing files (`verify`), crash |
| 2 | wrong call or setup: not mounted, inbox missing, read-only, tools missing, bad `folders.toml`, Ollama not reachable or model missing, state of another format |
| 3 | another run holds the lock |
| 4 | `sort` done, but files wait in the review folder |

<a id="mount-guard"></a>
## Mount guard

`sort` stops (exit 2) when the archive or a top-level mount point is empty: an unmounted
share looks like that. Every folder in `folders.toml` must exist, too.

## Classification (`sort`)

- Classes = the folders in `folders.toml` ([example](../folders.example.toml)), `{year}` as
  the last folder for year folders. The model sees only path and `description`.
- Model: Ollama `/api/chat`, temperature 0, answer forced into a JSON schema whose `folder`
  and `copies` are enums of the listed folders; `reason` comes first. `think: false` for
  thinking models. The answer is checked again; anything outside goes to review.
- Prompt: the folder list first (the same for every document, so Ollama reuses it), then
  file name and the first `--chars` characters. ordnig estimates the tokens against
  `--num-ctx` and stops instead of letting Ollama cut the prompt.
- Copies: `copy_when` per folder; the model lists the folders whose condition matches.
- Year: the model gives the year the document is about (`year`, an integer or `null`); folder
  and copies use it. Taken only if between 1950 and next year and found in the text or file name
  (four digits, or the year of a date such as `31.12.25`); otherwise the file goes to review.
- Sequential, one request per document, `--timeout` each (default 120 s); the model stays
  loaded (`keep_alive`) and is loaded once with a longer timeout before the first file.
- Reading: PDF text via Ghostscript (first 3 pages), OCR if there is none; images
  via OCR; ODF/OOXML from XML; legacy office via LibreOffice; `.eml` subject and
  body; text and HTML.

Default `--confidence` 0.7; the model rates itself, so each owner checks it with `sort --eval`.
`--eval` reads filed documents without OCR (ordnig's PDF/A copies carry the text).

## Format assessment (`check`)

Every extension is `ok` (open, widespread), `watch` (common but proprietary or
complex) or `risk` (outdated or proprietary, convert). Structure checks find
truncated PDF/JPEG/PNG, broken ZIP-based files, encryption, wrong extensions
(libmagic), bad file names (encoding, NFD, Windows-invalid, reserved names),
empty files and folders, duplicates (SHA-256).

Copies made by `sort` (`copy_when`) are intended duplicates: `sort` records the SHA-256 of
every filed document in `sort-log.csv`; `check` lists a duplicate group in its own
report section, not among the findings, when `sort` filed that content at least as
many times. Renaming or moving a copy keeps it intended; one more identical file is a
finding again ([ADR](adr/ADR-20261117-copies-only-through-rules.md)).

## Reports

Console: one summary table per step. Files in `/report` (Markdown): the
archive as a tree with every finding per file and folder totals, summary at the
end; plus CSVs and the conversion log of the run.
