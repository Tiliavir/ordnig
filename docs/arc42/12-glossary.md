# 12 Glossary

| Term | Meaning |
| --- | --- |
| Archive | The owner's files: one or more mounts below `/archive`. |
| Inbox | Folder for new documents of any format; default `Inbox`, configurable (`--inbox`). |
| `_Review` | Folder in the inbox for files `sort` did not file, each with a reason in the report; configurable. |
| `.ordnig` | State folder in the inbox (`folders.toml`, logs, checksums, lock, version). |
| `folders.toml` | The owner's description of the folders `sort` may file into. |
| Ollama | Runtime for local language models; `sort` asks it over HTTP. |
| Confidence | The model's own rating (0–1) of its folder choice; below `--confidence` → review. |
| `{year}` | Placeholder for a year folder in a target path; filled with the year the document is about (from the model). |
| `copy_when` | Condition for an additional copy of a filed document, e.g. in a tax year folder. |
| PDF/A-2u / 2b | Archival PDF; 2u additionally guarantees Unicode text (searchable, copyable). |
| ODF | OpenDocument (`.odt`, `.ods`, `.odp`). |
| Bit rot | Silent change of stored data; found by comparing SHA-256 checksums. |
