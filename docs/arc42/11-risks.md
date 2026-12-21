# 11 Risks and technical debt

| Risk | Effect | Mitigation |
| --- | --- | --- |
| Base image reaches end of life | No security updates | Ubuntu LTS only; Dependabot proposes the next one ([ADR](adr/ADR-20261114-image-build-and-release.md)). |
| veraPDF ships only a "latest" installer | Build not reproducible | Versions recorded per build (`ordnig version`), smoke test requires 2u. |
| OCR quality of old scans | Wrong or missing text, misfiled documents | `--fix-scans`; review folder below the confidence; `--eval` before production. |
| Model confidence is self-rated | Wrong folder with high confidence | Answer limited to the listed folders; `--eval` per threshold before `--apply`; `sort-log.csv` names the reason. |
| Model or Ollama update changes answers | Different filing than measured | Pin Ollama and model; `--eval` after each change. |
| Ollama elsewhere in the network | Document text leaves the machine | Default is the local container; another URL is the owner's choice. |
| Lock on a mount without POSIX locks | Two runs at once | Documented requirement ([7](07-deployment.md)). |
| Shares mounted under other names | Repeated conversions | Log paths relative to the archive; names are part of the contract ([ADR](adr/ADR-20261117-state-folder.md)). |

## Known limits

- Handwriting (Kurrent, Sütterlin) is not recognised; Fraktur via `--lang deu+frk`.
- Spreadsheets as PDF are for reading; the ODS keeps formulas.
- Encrypted PDFs are skipped and listed in the log.
- Fonts without Unicode mapping (Symbol, Wingdings) can block 2u → stays 2b.
- `sort`: the reference year comes from the model; a wrong year that appears in the document is not caught
  (the report shows it). HEIC and `.msg` are not read.
- `sort` on a CPU: a few seconds per document; long folder lists need a larger `--num-ctx` and more time.
- `--eval` does not measure copies: the archive does not record which were intended.
- ordnig ≤ 0.7 ignores lock and `version.json`.
