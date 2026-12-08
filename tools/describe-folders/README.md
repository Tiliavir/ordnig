# describe-folders

One-off helper, **not part of ordnig**: a local LLM (Ollama) writes a short description of
every folder of the archive into `<inbox>/.ordnig/folders.toml`. You read and correct it;
entries with `reviewed = true` are never overwritten. Build it, run it, throw the image away.

The folders are exactly `sort`'s classes: year folders merged into `{year}`, `ignore` from
`rules.toml`, inbox and hidden folders left out. Texts come from `sort`'s cache
(`.ordnig/texts.json.gz`), so documents `sort` already read are not read again. Per folder it
sends the folder path, the neighbour folders and a few documents (spread over the years:
file name plus the beginning of the text) to Ollama. **Document texts go only to the Ollama
URL you give**; run Ollama on the same machine.

Folders with fewer documents with text than `--min-docs` get `status = "too_few"`, empty
ones `"empty"`; nothing is invented for them. Scans without text become usable after `ordnig run`.

## 1. Ollama with an Nvidia GPU (Bazzite, podman)

Written for a GTX 1080 Ti (Pascal, 11 GB); not yet run on that hardware. Pascal needs the Nvidia **580** driver
branch (the last one for GTX 10) and Bazzite's Nvidia image for GTX 9/10, not the
`-open` one. Ollama still ships a CUDA 12 runner for compute capability 6.1.

```sh
nvidia-smi                               # GTX 1080 Ti, driver 580.x
nvidia-ctk cdi list                      # must list nvidia.com/gpu=all
# if not: sudo nvidia-ctk cdi generate --output=/etc/cdi/nvidia.yaml

# GPU visible in a container?
podman run --rm --device nvidia.com/gpu=all --security-opt label=disable \
  --entrypoint nvidia-smi docker.io/ollama/ollama:0.40.19 -L

# Ollama: only on this machine (127.0.0.1), models in a volume that survives the container
podman run -d --name ollama --device nvidia.com/gpu=all --security-opt label=disable \
  -p 127.0.0.1:11434:11434 -v ollama-models:/root/.ollama \
  docker.io/ollama/ollama:0.40.19
podman exec ollama ollama pull qwen3:14b          # about 9 GB
```

Check that the GPU really does the work:

```sh
podman logs ollama 2>&1 | grep -iE 'compute|gpu'   # 1080 Ti, compute 6.1, ~11 GiB
podman exec ollama ollama run qwen3:14b 'Sag Hallo.' --verbose
podman exec ollama ollama ps                        # PROCESSOR: 100% GPU
nvidia-smi                                          # ~10 GB used by ollama
```

`ollama ps` shows e.g. `25%/75% CPU/GPU` when the model plus context does not fit: run the
tool with `--num-ctx 4096`, or use `qwen3:8b` (`ollama pull qwen3:8b`, then `--model qwen3:8b`).
The tool warns as well when less than the whole model is on the GPU. If the logs show
no GPU at all, check the driver and CDI steps above.

## 2. Build

```sh
git clone https://github.com/Tiliavir/ordnig && cd ordnig
podman build -t describe-folders tools/describe-folders
# other ordnig version: --build-arg ORDNIG_IMAGE=ghcr.io/tiliavir/ordnig:x.y.z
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
run                             # all folders (estimate: 10–30 s per folder on a 1080 Ti)
run --missing-only              # continue after an interruption
```

It holds ordnig's lock, so `sort` cannot run at the same time. The file is written after
every folder. Exit codes: 0 done · 1 some folders failed (`status = "error"`, see `note`) ·
2 setup (archive, inbox, Ollama, model, broken `folders.toml`) · 3 locked.

Options (`run --help`): `--samples 8`, `--min-docs 3`, `--chars 1500` (shortened
automatically to fit `--num-ctx 8192`), `--temperature 0.1`, `--language German`,
`--model qwen3:14b`, `--ollama http://localhost:11434`, `--out PATH`.

## 4. Review

Read `<inbox>/.ordnig/folders.toml`, correct `description`, `typical_documents` and
`not_here`, then set `reviewed = true`. Later runs keep reviewed entries as they are (also
keys you add), even when the folder is gone; unreviewed ones are written again. Comments
you add to the file are not kept.

## 5. Clean up

```sh
podman rm -f ollama && podman rmi describe-folders
podman volume rm ollama-models        # only if you no longer want the models
```
