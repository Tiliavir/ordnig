# 10 Quality requirements

| Scenario | Expected |
| --- | --- |
| `run` is interrupted (power, Ctrl+C) | Next `run` continues; no original changed, no half copy taken as done. |
| Storage not mounted when the scheduler fires | `sort` exits 2, nothing moved. |
| Ollama down or model not pulled | `sort` exits 2 before the first file, nothing moved. |
| Model answers a folder not in `folders.toml`, garbage, or too slowly | That file goes to the review folder with the reason; the run goes on. |
| `sort` started twice, also from two machines | Second exits 3. |
| Older image started after a newer one wrote the state | Exits 2 instead of misreading it. |
| Another archive: different folders, one share, other languages | Works with configuration only (mounts, inbox, `folders.toml`, `--lang`, model); no code change. |
| Document fits two folders | Model is unsure: review folder with reason and suggestion, not filed. |
| PDF that does not pass 2u | Declared and kept as 2b, reason in the log. |

## Quality gates

Unit tests (stdlib `unittest`, Ollama replaced by a fake; the smoke test's `sort` scenario also runs as a unit test
with text files against `tests/fake_ollama.py`), shellcheck, smoke test of the real image on amd64
and arm64 (veraPDF must confirm 2u; `sort` against a fake Ollama over HTTP; exit codes 2, 3 and 4), Trivy (fails on fixable
critical findings), image size compared with the latest release.
