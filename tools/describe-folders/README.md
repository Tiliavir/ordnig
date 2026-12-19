# describe-folders

One-off helper, **not part of ordnig**: drafts the `folders.toml` that `ordnig sort` needs. A
local language model (Ollama) writes one line per archive folder into
`<inbox>/.ordnig/folders.draft.toml`. You correct the draft and save it as `folders.toml`; the
tool never writes `folders.toml` itself. Build it, run it, throw the image away.

It uses the **same model as `sort`** (default `qwen3:4b`), so the descriptions are written in
words that model understands. A small model needs small questions, so the work is cut up:

1. **Folders** (no model): every folder with documents is an entry; year folders
   (`2019`, `2020` …) are merged into `<parent>/{year}`, as in `folders.toml`, together with
   everything below them (`Steuer/2025/Aktien` counts for `Steuer/{year}`: `sort` files only into
   the year folder, what lies below it is filed by hand). Folders that
   only hold subfolders are structure, not targets. Inbox and hidden folders are left out.
2. **Facts per document** (one short question each): for up to `--samples` documents per
   folder, spread over the years, the model reads the file name and the first `--chars`
   characters (as `sort` does) and answers only *kind · issuer · subject*.
3. **One line per folder** (one short question): the model gets the folder path, the folders
   next to it and the collected facts, never the documents, and writes the description. It
   first sees two worked examples: without them `qwen3:4b` repeated its instructions instead of
   answering. An answer that is too long or about the task is not taken; the line is then put
   together from the most frequent facts and marked in the draft for rewording.

Year patterns and `copy_when` stay your decision; the tool does not guess them. Entries already
in `folders.toml` are taken over unchanged and not described again, so the draft is always a
complete folder list. Folders with fewer documents with text than `--min-docs` (scans: run
`ordnig run` first, it adds OCR text) and empty ones are listed with a `# TODO` and no
description. **Document texts go only to the Ollama URL you give**; run Ollama on the same
machine.

## 1. Ollama (podman)

`qwen3:4b` (about 2.5 GB, 4 GB RAM) runs on the CPU; a GPU only makes it faster. Ollama
listens only on this machine (127.0.0.1), the models live in a volume that survives the
container.

```sh
podman run -d --name ollama -p 127.0.0.1:11434:11434 -v ollama-models:/root/.ollama \
  docker.io/ollama/ollama:0.40.22
podman exec ollama ollama pull qwen3:4b

podman exec ollama ollama run qwen3:4b 'Sag Hallo.' --verbose   # eval rate: tokens per second
podman exec ollama ollama ps             # PROCESSOR: 100% CPU
```

On a CPU every question takes a few seconds, and there are `--samples` + 1 per folder (facts
of each document read, then the line). Time `run --only` on a few folders first; with many
folders `--samples 4` halves the run. Interrupting costs nothing: start it again.

### With an Nvidia GPU (optional)

Only where `nvidia-smi` shows a card and `nvidia-ctk cdi list` lists `nvidia.com/gpu=all`
(if not: `sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml`). Start Ollama with
the GPU instead:

```sh
podman run -d --name ollama --device nvidia.com/gpu=all --security-opt label=disable \
  -p 127.0.0.1:11434:11434 -v ollama-models:/root/.ollama \
  docker.io/ollama/ollama:0.40.22
```

`ollama ps` then shows `100% GPU`. The tool warns when the model is split between GPU and CPU.
Pascal cards (GTX 10) need the Nvidia **580** driver branch (Bazzite: the image for GTX 9/10,
not `-open`); Ollama still ships a CUDA 12 runner for compute capability 6.1.

## 2. Build

```sh
git clone https://github.com/Tiliavir/ordnig && cd ordnig
podman build -t describe-folders tools/describe-folders
# other ordnig version (0.11.1 or newer): --build-arg ORDNIG_IMAGE=ghcr.io/tiliavir/ordnig:x.y.z
```

## 3. Run

Mount the archive as for `ordnig sort`, read-only; only the inbox is writable (it holds
`.ordnig/`). `--network host` lets the container reach Ollama on 127.0.0.1.

```sh
run() {
  podman run --rm -it --network host --userns keep-id --security-opt label=disable \
    -v /var/mnt/nas-home:/archive/home:ro \
    -v /var/mnt/nas-home/00_Eingang:/archive/home/00_Eingang \
    -v /var/mnt/nas-documents:/archive/documents:ro \
    describe-folders --inbox /archive/home/00_Eingang "$@"
}
run --only 'documents/20_*'     # try a few folders first
run                             # all folders
```

An interrupted run goes on where it stopped: start it again. Described folders are kept, and
the facts of documents already read are cached in `<inbox>/.ordnig/describe-folders.json`
(read again only if a file changed or another model is used). `--again` describes the selected
folders anew from the cached facts, e.g. after you renamed or moved folders.

It holds ordnig's lock, so `sort` cannot run at the same time. The draft is written after every
folder. Exit codes: 0 done · 1 some folders failed (`# TODO error` in the draft; run again) ·
2 setup (archive, inbox, Ollama, model, broken `folders.toml`) · 3 locked.

Options (`run --help`): `--samples 8`, `--min-docs 3`, `--chars 1500`, `--num-ctx 8192`,
`--timeout 120`, `--language German`, `--model qwen3:4b` (env `ORDNIG_MODEL`),
`--ollama-url http://localhost:11434` (env `ORDNIG_OLLAMA_URL`), `--only PATTERN`, `--again`,
`--out PATH`.

## 4. Review

Read `<inbox>/.ordnig/folders.draft.toml`. Above each entry a comment shows how many documents
the folder holds and what the model read in them. Then:

- correct the descriptions; keep them short, every line goes into each `sort` prompt (the
  summary shows how many tokens the folder list needs, the draft flags lines that are too long);
- describe the `# TODO` folders by hand, or delete those `sort` should not file into;
- add `year` patterns and `copy_when` ([example](../../docs/folders.example.toml));
- save it as `<inbox>/.ordnig/folders.toml`, then measure: `ordnig sort --eval`.

Later runs take every entry of `folders.toml` over as it is; they only add folders that are
not in it yet.

## 5. Clean up

```sh
podman rm -f ollama && podman rmi describe-folders
podman volume rm ollama-models        # only if you no longer want the models
rm <inbox>/.ordnig/describe-folders.json <inbox>/.ordnig/folders.draft.toml   # when done
```
