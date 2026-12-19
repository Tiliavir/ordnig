# describe-folders: one-off helper on top of the ordnig image (same reading code and Ollama
# client as sort). Not part of the ordnig release; build it locally, see README.md.
# Needs ordnig 0.11.1 or newer (text.py, folders.toml).
ARG ORDNIG_IMAGE=ghcr.io/tiliavir/ordnig:0.11.1
FROM ${ORDNIG_IMAGE}

COPY describe_folders.py /opt/ordnig/describe_folders.py
ENTRYPOINT ["tini", "--", "python3", "-I", "/opt/ordnig/describe_folders.py", "/archive"]
CMD ["--help"]
