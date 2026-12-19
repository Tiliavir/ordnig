# 7 Deployment

```mermaid
flowchart LR
    subgraph Host["Docker host (NAS or workstation)"]
        O[ordnig container]
        R[(report folder)]
    end
    subgraph Storage["Storage"]
        A1[(share 1, e.g. with inbox)]
        A2[(share 2)]
    end
    A1 -- "→ /archive/share1" --> O
    A2 -- "→ /archive/share2" --> O
    R -- "→ /report" --> O
    O -- "HTTP :11434" --> L[Ollama container\nmodel in volume]
```

| Variant | When | Note |
| --- | --- | --- |
| On the NAS | Enough CPU and RAM; simplest | Task scheduler of the NAS starts it. |
| On a workstation, storage mounted | Faster CPU for OCR and conversions | Shares mounted on the host; runs only while it is on. |
| One archive mount | Archive in one share | `-v <archive>:/archive` |
| With `compose.yaml` | Default for `sort` | Starts Ollama, pulls the model once, runs ordnig with `docker compose run --rm ordnig …`; more mounts in `compose.override.yaml`. |
| Ollama elsewhere | A machine with a GPU, a larger model | `ORDNIG_OLLAMA_URL`, `ORDNIG_MODEL`; the documents' text travels there over the network. |
| Several mounts | Archive spread over shares | `-v <share>:/archive/<name>` each, always with the same names; pass the inbox with `--inbox /archive/<name>/<folder>` (default `/archive/Inbox`). |

```sh
docker run --rm --user "$(id -u):$(id -g)" \
  -v /mnt/nas/share1:/archive/share1 -v /mnt/nas/share2:/archive/share2 \
  -v "$PWD/report:/report" ghcr.io/tiliavir/ordnig:<version> sort --apply
```

Requirements:

- **Locks across machines:** the storage must support POSIX locks (local disk,
  NFS with lockd, SMB/cifs without `nobrl`); otherwise two hosts may run at once.
  ordnig warns when its state folder lies on a cifs mount with `nobrl`.
- **Versioned backup of the archive:** it also holds `.ordnig` with the checksum
  baseline. `verify` finds damage; repairing it needs a backup version older than the damage.
- **Same mount names every run:** the mount point may change, the names below it may not ([ADR](adr/ADR-20261117-state-folder.md)).
- **Unmounted storage:** Docker creates an empty folder for a missing host path;
  the mount guard stops `sort` then ([8](08-concepts.md#mount-guard)).
- Pin the image, Ollama and model versions; after a change of any of them run `sort --eval` before `--apply`.
- **Model on a CPU:** `qwen3:4b` (4-bit) needs about 4 GB RAM and takes a few seconds per
  document; `llama3.2:3b` and `gemma3:4b` are alternatives of the same size.

OCR (Tesseract) uses the CPU only; a GPU does not speed it up. A GPU does speed up the model.
