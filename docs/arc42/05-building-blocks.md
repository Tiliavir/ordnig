# 5 Building blocks

```mermaid
flowchart TB
    E["ordnig (bash)\nentry point, commands"] --> C[check.py] & MG[migrate.py] & S[sort.py]
    E -- baseline --> ST
    S -- LibreOffice --> MG
    C & MG & S --> ST[state.py] & A[archive.py] & R[report.py]
    MG & S --> VS[versions.py]
    MG --> LO[LibreOffice] & OCR[OCRmyPDF / Tesseract] & V[veraPDF] & I[img2pdf]
    S --> GS[Ghostscript] & OCR
    S --> F[folders.py] & LLM[llm.py]
    LLM -- HTTP --> OL[Ollama]
```

The commands (`check`, `migrate`, `sort`) only orchestrate; what several of them need lives
in one module each, behind a small interface, and is tested there.

| Block | Responsibility |
| --- | --- |
| `src/ordnig` | Entry point: `preview` (default), `run`, `check`, `verify`, `sort`, `version`; passes exit codes on. |
| `check.py` | Read-only scan: format risk, structure checks, names, duplicates, checksums; `report.md`, `files.csv`, `duplicates.csv`, `manifest.sha256`; with `--verify` the bit-rot comparison. |
| `migrate.py` | Plans and runs conversions (preview unless `--apply`), validates with veraPDF. |
| `sort.py` | Reads the inbox files, asks the model, files them (`file_all`: moves, copies, review); `--eval` on filed documents. |
| `folders.py` | Owns `folders.yaml`: reads it strictly, gives the model the folder list, turns the chosen folder into a path with `{year}` filled in (`place`). |
| `llm.py` | The model behind one small interface (`Model.prepare`, `Model.ask` → answer or `LLMError`); Ollama's HTTP API, prompt, schema and the answer check stay inside. `sort`'s tests replace `Model` as a whole. |
| `state.py` | The only module that knows the files in `.ordnig`: finds the folder, opens it for writers (inbox present and writable, lock, format), reads and writes the conversion and filing logs, stores the checksum baseline, maps exit codes. |
| `archive.py` | What belongs to the archive: the one walk without system folders and inbox; extensions and temp files read the same way everywhere. |
| `versions.py` | The names `run` gives its copies and the way back from any name to its document (`--eval` asks once per document). |
| `report.py` | Output: console tables, the archive tree with notes and folder totals, the Markdown report. |
