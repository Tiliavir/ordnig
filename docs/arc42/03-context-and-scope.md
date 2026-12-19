# 3 Context and scope

```mermaid
flowchart LR
    U([Owner]) -- "docker run …" --> O[ordnig container]
    O -- "read, add copies, move documents" --> A[(Archive\none or more mounts\nincl. inbox)]
    O -- "reports" --> R[(Report folder)]
    U -- "drops documents" --> A
    U -- "reads" --> R
    S[Scheduler] -. "starts, reads exit code" .-> O
    REG[(ghcr.io)] -- "image" --> O
    O -- "sort: start of a document,\nfolder list" --> L[Ollama\nlocal language model]
```

| Neighbour | Interface |
| --- | --- |
| Archive | Mounted at `/archive` (one mount, or several below it); read-only for `preview`, `check`, `verify`; writable for `run` and `sort --apply`. |
| Inbox | Folder in the archive (`Inbox` or `--inbox`); documents of any format; holds the state. |
| Report folder | Mounted at `/report`, outside the archive: Markdown reports and CSVs per run. |
| Ollama | HTTP API (`--ollama-url`, default `http://ollama:11434`), only for `sort`; runs next to ordnig ([`compose.yaml`](../../compose.yaml)) or on any machine the owner chooses. Gets the file name, the start of the document and the folder list. |
| Scheduler (optional) | systemd timer, cron, NAS task scheduler; acts on the exit code ([8](08-concepts.md#exit-codes)). Notifying the owner is its job. |

**Out of scope:** backup and restore (`verify` detects damage, a versioned backup
repairs it), editing documents, renaming files, fetching documents from elsewhere
(portal logins and credentials stay out of ordnig; any tool or person can drop files
into the inbox).

Not read yet: HEIC photos ([#13](https://github.com/Tiliavir/ordnig/issues/13)) and
Outlook `.msg` ([#14](https://github.com/Tiliavir/ordnig/issues/14)); both need a new
package and go to the review folder until then.

