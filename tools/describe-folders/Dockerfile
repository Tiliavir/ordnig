# describe-folders: one-off helper on top of the ordnig image (same reading code, same folders
# as sort). Not part of the ordnig release; build it locally, see README.md.
ARG ORDNIG_IMAGE=ghcr.io/tiliavir/ordnig:0.9.0
FROM ${ORDNIG_IMAGE}

COPY describe_folders.py /opt/ordnig/describe_folders.py
ENTRYPOINT ["tini", "--", "python3", "-I", "/opt/ordnig/describe_folders.py", "/archive"]
CMD ["--help"]
