# 5 Building blocks

```mermaid
flowchart TB
    E["ordnig (bash)\nentry point, commands"] --> C[check.py] & MG[migrate.py] & S[sort.py]
    E -- baseline --> ST
    C & MG & S --> ST[state.py] & A[archive.py] & R[report.py]
    MG & S --> VS[versions.py]
    MG --> LO[LibreOffice] & OCR[OCRmyPDF / Tesseract] & V[veraPDF] & I[img2pdf]
    S --> T[text.py] & F[folders.py] & LLM[llm.py]
    T -- LibreOffice --> MG
    T --> GS[Ghostscript] & OCR
    LLM -- HTTP --> OL[Ollama]
```

The commands (`check`, `migrate`, `sort`) only orchestrate; what several of them need lives
in one module each, behind a small interface, and is tested there.

| Block | Responsibility |
| --- | --- |
| `src/ordnig` | Entry point: `preview` (default), `run`, `check`, `verify`, `sort`, `version`; passes exit codes on. |
| `check.py` | Read-only scan: format risk, structure checks, names, duplicates, checksums; `report.md`, `files.csv`, `duplicates.csv`, `manifest.sha256`; with `--verify` the bit-rot comparison against the baseline in `<inbox>/.ordnig/manifest.sha256`. |
| `migrate.py` | Plans and runs conversions (preview unless `--apply`), validates with veraPDF. |
| `sort.py` | Gets each inbox file's text, asks the model, files them (`file_all`: moves, copies, review); `--eval` on filed documents. |
| `text.py` | The text of a document behind two calls: `read` (an inbox file, OCR for scans) and `best` (the first of a document's versions with text, no OCR); every failure is `Unreadable`, too little text `NoText`. The readers per format stay inside and are tested through these two calls. |
| `folders.py` | Owns `folders.toml`: reads it strictly, gives the model the folder list, turns the chosen folder into a path with `{year}` filled in from the model's year, checked against the document (`place`). |
| `llm.py` | The model behind one small interface (`Model.prepare`, `Model.ask` → answer or `LLMError`); Ollama's HTTP API, prompt, schema and the answer check stay inside. `sort`'s tests replace `Model` as a whole. |
| `state.py` | The only module that knows the files in `.ordnig`: finds the folder, opens it for writers (inbox present and writable, lock, format), reads and writes the conversion and filing logs, stores the checksum baseline, maps exit codes. |
| `archive.py` | What belongs to the archive: the one walk without system folders and inbox; extensions and temp files read the same way everywhere. |
| `versions.py` | The names `run` gives its copies and the way back from any name to its document (`--eval` asks once per document). |
| `report.py` | Output: console tables, the archive tree with notes and folder totals, the Markdown report. |
