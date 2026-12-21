# Both stages pinned to the same digest; Dependabot proposes updates for both.

# --- veraPDF and a minimal Java runtime; unzip, JDK and binutils (objcopy
#     for jlink --strip-debug) stay here.
FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd AS java

ARG DEBIAN_FRONTEND=noninteractive
# veraPDF publishes only a "latest" installer; CI smoke-tests every build.
ARG VERAPDF_URL=https://software.verapdf.org/releases/verapdf-installer.zip

RUN apt-get update && apt-get install -y --no-install-recommends \
      binutils ca-certificates default-jdk-headless unzip \
 && rm -rf /var/lib/apt/lists/*

COPY docker/verapdf-auto-install.xml /tmp/auto-install.xml
ADD $VERAPDF_URL /tmp/vera.zip
RUN unzip -q /tmp/vera.zip -d /tmp/vera \
 && sh "$(find /tmp/vera -maxdepth 2 -type f -name '*install' | head -1)" /tmp/auto-install.xml

# Modules as in veraPDF's own Docker image (veraPDF-apps/Dockerfile).
RUN jlink --add-modules java.base,java.compiler,java.logging,java.xml,jdk.crypto.ec,java.desktop,jdk.management \
      --strip-debug --no-man-pages --no-header-files --compress=zip-6 --output /opt/java \
 && JAVA_HOME=/opt/java /opt/verapdf/verapdf --version

# --- Runtime image
FROM ubuntu:26.04@sha256:a8417def3fc37c2d8cf513fe69ef871d415a45a27847779fae461c5047710edd

ARG DEBIAN_FRONTEND=noninteractive
ARG ORDNIG_VERSION=dev

# Sorted; the lib* packages are the native libraries of the Java runtime (normally pulled in
# by the JRE package).
RUN apt-get update && apt-get -y upgrade && apt-get install -y --no-install-recommends \
      ca-certificates file \
      fonts-crosextra-caladea fonts-crosextra-carlito fonts-dejavu fonts-liberation \
      fonts-liberation2 fonts-noto-core ghostscript img2pdf \
      libfreetype6 libgif7 libharfbuzz0b libjpeg8 liblcms2-2 libpng16-16t64 \
      libreoffice-calc-nogui libreoffice-impress-nogui libreoffice-writer-nogui \
      ocrmypdf python3 \
      tesseract-ocr tesseract-ocr-deu tesseract-ocr-eng tesseract-ocr-fra tesseract-ocr-frk \
      tesseract-ocr-ita tini \
 && rm -rf /var/lib/apt/lists/*

ENV JAVA_HOME=/opt/java
COPY --from=java /opt/java /opt/java
COPY --from=java /opt/verapdf /opt/verapdf
# Fail the build if the Java runtime misses a system library (X11, JAWT and sound are unused).
RUN missing=$(find /opt/java/lib -name '*.so' ! -name libawt_xawt.so ! -name libjawt.so ! -name libjsound.so \
      -exec env LD_LIBRARY_PATH=/opt/java/lib/server ldd {} + | grep 'not found' | sort -u) \
 && { [ -z "$missing" ] || { echo "$missing"; exit 1; }; } \
 && printf '#!/bin/sh\nexec /opt/verapdf/verapdf "$@"\n' > /usr/local/bin/verapdf \
 && chmod +x /usr/local/bin/verapdf \
 && verapdf --version

COPY src/*.py LICENSE /opt/ordnig/
COPY src/ordnig /usr/local/bin/ordnig
RUN chmod +x /usr/local/bin/ordnig \
 && { echo "ordnig:      $ORDNIG_VERSION"; \
      echo "veraPDF:     $(verapdf --version | head -1)"; \
      echo "Java:        $(/opt/java/bin/java -version 2>&1 | head -1)"; \
      echo "OCRmyPDF:    $(ocrmypdf --version)"; \
      echo "Tesseract:   $(tesseract --version 2>&1 | head -1)"; \
      echo "LibreOffice: $(soffice --version | head -1)"; \
      echo "Ghostscript: $(gs --version)"; \
      echo "Python:      $(python3 --version)"; \
      echo "Base:        $(. /etc/os-release && echo "$PRETTY_NAME")"; } > /opt/ordnig/versions.txt

# Runs fine as any UID (docker run --user, compose: ORDNIG_USER); LibreOffice gets a temp profile
# per job. Without --user it runs as an unprivileged user, never as root.
ENV HOME=/tmp OMP_THREAD_LIMIT=1 PYTHONDONTWRITEBYTECODE=1
USER 65534:65534
VOLUME ["/archive", "/report"]
ENTRYPOINT ["tini", "--", "ordnig"]
CMD ["preview"]
