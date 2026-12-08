# 4 Solution strategy

| Goal | Approach |
| --- | --- |
| No data loss | Copies next to the original, never in place; moves only after a SHA-256 check; `preview` is the default. |
| Long-lasting formats | ODF for office files, PDF/A-2u with OCR text layer for everything readable as a page. |
| Honest results | veraPDF decides between 2u and 2b; `sort` files only what the model answers within `folders.yaml` and above `--confidence`, else the review folder with a reason. |
| Filing by meaning, privately | The owner describes the folders in words; a local language model picks one per document ([ADR](adr/ADR-20261208-sort-asks-a-local-llm.md)). |
| Adaptable | Every installation-specific choice is configuration: mounts, inbox, review folder, `folders.yaml`, languages, model and its URL, confidence. |
| Unattended runs | State on the NAS, lock, format version, mount guard, exit codes. |
| Low maintenance | Stdlib Python (+ PyYAML), distribution packages, one image, Ollama as the model runtime, CI smoke test on both architectures. |

Order of decisions for incoming documents: **read text → model picks a folder from `folders.yaml` → checked and above the confidence? → file, else review folder**.
