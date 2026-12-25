# syntax=docker/dockerfile:1.7.1
# ROMarr -- the *arr for games.
# The build stage installs verified dependencies without shipping the toolchain.

FROM python:3.15.3-alpine3.24@sha256:6947c3eacf26112c4cfe9197abade4e09c985bf27213f8be46a86e0c7a51a71e AS builder

# Igir runs against container mounts. npm stays in the build stage.
RUN apk add --no-cache npm
COPY docker/igir/package.json docker/igir/package-lock.json /opt/romarr/igir/
RUN npm ci --prefix /opt/romarr/igir --omit=dev --ignore-scripts --engine-strict --no-audit --no-fund

# Select the complete runtime lock. Discord remains optional and unavailable on armv7.
ARG TARGETARCH
ARG ROMARR_WITH_DISCORD=0
# Database drivers (#752): PyMySQL everywhere; psycopg's binary wheel has no
# armv7 build, so PostgreSQL is amd64/arm64 only.
COPY locks/alpine-runtime.txt locks/alpine-discord.txt locks/oidc-runtime.txt locks/postgres-runtime.txt locks/mysql-runtime.txt /tmp/
RUN lock=/tmp/alpine-runtime.txt \
 && if [ "$ROMARR_WITH_DISCORD" = "1" ] && [ "$TARGETARCH" != "arm" ]; then lock=/tmp/alpine-discord.txt; fi \
 && set -- -r "$lock" -r /tmp/mysql-runtime.txt \
 && if [ "$TARGETARCH" != "arm" ]; then set -- "$@" -r /tmp/oidc-runtime.txt -r /tmp/postgres-runtime.txt; fi \
 && python -m pip install --isolated --no-cache-dir --index-url https://pypi.org/simple \
      --prefix=/install --only-binary=:all: --require-hashes "$@"

# Build the checksum-verified ROM Hub source using the pinned backend shared
# with the browser image, without contacting an index or resolving dependencies.
COPY locks/browser-build.txt /tmp/rom-hub-build.txt
RUN python -m venv /tmp/rom-hub-build \
 && /tmp/rom-hub-build/bin/python -m pip install --isolated --no-cache-dir \
      --index-url https://pypi.org/simple --only-binary=:all: --require-hashes -r /tmp/rom-hub-build.txt
ADD --checksum=sha256:b9729989e905826ae0ae3db6b0d38b6fc228d8ea806298757af42eb3875de3fb https://codeload.github.com/BlizzHacker/rom-hub/tar.gz/da5a1811bac2e477e87bdb026f311d3ff9cf834f /tmp/rom-hub.tar.gz
RUN --network=none /tmp/rom-hub-build/bin/python -m pip wheel --isolated \
      --no-cache-dir --no-index --no-deps --no-build-isolation \
      --wheel-dir /tmp/rom-hub-wheel /tmp/rom-hub.tar.gz \
 && wheel=/tmp/rom-hub-wheel/rom_hub-0.1.0rc1-py3-none-any.whl \
 && printf '%s --hash=sha256:%s\n' "$wheel" "$(sha256sum "$wheel" | cut -d ' ' -f 1)" > /tmp/rom-hub-local.txt \
 && python -m pip install --isolated --no-cache-dir --prefix=/install \
      --no-index --no-deps --only-binary=:all: --require-hashes -r /tmp/rom-hub-local.txt

# NOSONAR - docker/entrypoint.sh drops root privileges at startup via su-exec to PUID:PGID
FROM python:3.15.3-alpine3.24@sha256:6947c3eacf26112c4cfe9197abade4e09c985bf27213f8be46a86e0c7a51a71e

ARG TARGETARCH

# su-exec drops privileges in the entrypoint; it takes numeric ids, so no
# shadow package and no user has to exist in the image. tzdata makes TZ work.
#
# libarchive-tools provides bsdtar, which is what reads .7z and .rar. It is
# not optional cargo: the disc platforms this image now supports ship almost
# entirely as .7z, so without it every PlayStation, PS2 and Wii import fails
# on a format it cannot open. Alpine's busybox `tar` is not a substitute and
# is deliberately not accepted -- see romarr/library.py::_bsdtar.
# libseccomp is the runtime half of the sandbox pyseccomp was built against.
# ROM Hub installs catalogue plugins from pinned repository refs, so git is a
# runtime dependency rather than builder cargo.
# rclone is the cloud storage engine (romarr/cloud_rclone.py): Google Drive,
# OneDrive, Dropbox, MEGA, S3 and the rest. fuse3 lets it mount a cloud folder
# as a library root when the container is given /dev/fuse.
# innoextract (zlib licence) reads Inno Setup installers as data for the
# opt-in FitGirl/DODI repack unpacker (romarr/repack_unpack.py). It never
# runs an installer.
#
# ROMARR_PACKAGE_REFRESH changes daily in CI. Without it the build cache keeps
# this layer forever (its text never changes), so `apk upgrade` stops picking
# up Alpine security fixes. The floors below fail the build rather than ship a
# package with a known, fixed HIGH advisory (Trivy: busybox CVE-2026-38754,
# CVE-2026-124747; sqlite-libs CVE-2026-119586).
ARG ROMARR_PACKAGE_REFRESH=""
RUN echo "package refresh: ${ROMARR_PACKAGE_REFRESH:-local}" \
 && apk upgrade --no-cache \
 && apk add --no-cache su-exec tzdata libarchive-tools libseccomp git rclone fuse3 setpriv nodejs innoextract \
 && for floor in busybox=1.37.0-r35 busybox-binsh=1.37.0-r35 ssl_client=1.37.0-r35 sqlite-libs=3.54.1-r1; do \
      pkg="${floor%%=*}"; min="${floor#*=}"; \
      have="$(apk list --installed "$pkg" 2>/dev/null | sed -n "s/^$pkg-\([0-9][^ ]*\) .*/\1/p" | head -n 1)"; \
      [ -z "$have" ] && continue; \
      [ "$(apk version -t "$have" "$min")" != "<" ] || { echo "$pkg $have is below the security floor $min"; exit 1; }; \
    done
COPY --from=builder /opt/romarr/igir /opt/romarr/igir
RUN ln -s /opt/romarr/igir/node_modules/.bin/igir /usr/local/bin/igir \
 && version="$(node -p 'require("/opt/romarr/igir/node_modules/igir/package.json").version')" \
 && igir --help >/tmp/igir-help && grep -Fq "v$version" /tmp/igir-help && rm /tmp/igir-help

# "Let other users read it" on a cloud mount is rclone's --allow-other, which
# fusermount3 refuses to a non-root caller unless fuse.conf allows it. The
# container is the only thing this file governs.
RUN echo user_allow_other >> /etc/fuse.conf

# All ROM Hub plugins and downloaders are external and opt-in, sourced from
# self-hosted forges (git.romarr.app, git.moveweight.com, git.blizzhackers.net).
# Zero plugins are bundled in the ROMarr container image.

# bsdtar reads one RAR volume at a time, so a release split into
# .part1.rar/.r00/.001 volumes (the usual shape on usenet) could never import
# (#224). Alpine has no package that joins split RAR sets -- its 7zip is built
# without RAR -- so install 7-Zip's official static build, which reads RAR4
# and RAR5 and is what romarr/library.py::rar_tools looks for as `7zz`.
# Pinned by version and SHA-256 per architecture; the licence ships with it.
RUN set -eu; \
    case "$TARGETARCH" in \
      amd64) a=x64;   s=22cf82fcc6eb7474f1d5bb4f02c0f8ebd573a718089d6833dc30f8350a3b232e ;; \
      arm64) a=arm64; s=0b71f6cfc34669b3bf69f2347efd3429f77020665003a13b9cdc53b784270421 ;; \
      arm)   a=arm;   s=fcc6744c35f5af3dda0d57de379e885626b2c0fca2ac8a33410eba17d1d94954 ;; \
      *) echo "no 7-Zip build for $TARGETARCH; split RAR sets will not import"; exit 0 ;; \
    esac; \
    f="7z2605-linux-$a.tar.xz"; \
    apk add --no-cache --virtual .sevenzip-fetch xz curl; \
    curl --proto '=https' --proto-redir '=https' -fsSL -o "/tmp/$f" "https://github.com/ip7z/7zip/releases/download/26.05/$f"; \
    echo "$s  /tmp/$f" | sha256sum -c -; \
    mkdir /tmp/7z; \
    xz -dc "/tmp/$f" | tar -x -C /tmp/7z 7zzs License.txt; \
    install -m 755 /tmp/7z/7zzs /usr/local/bin/7zz; \
    install -D -m 644 /tmp/7z/License.txt /usr/share/licenses/7zip/License.txt; \
    rm -rf /tmp/7z "/tmp/$f"; \
    apk del .sevenzip-fetch; \
    7zz i | grep -q Rar5

COPY --from=builder /install /usr/local
# Alpine arm/v7 has no compatible wheels and fails closed for asymmetric OIDC.
RUN if [ "$TARGETARCH" != "arm" ]; then python -c 'from cryptography.hazmat.primitives.asymmetric import rsa, ec'; fi
# Prove the database drivers load (psycopg must use its bundled binary libpq).
RUN python -c 'import pymysql' \
 && if [ "$TARGETARCH" != "arm" ]; then python -c 'import psycopg; assert psycopg.pq.__impl__ == "binary", psycopg.pq.__impl__'; fi

# Remove base-image pip/ensurepip/setuptools/wheel from the runtime stage:
# builder already installed every runtime wheel into /usr/local, and pip's
# vendored urllib3/msgpack + ensurepip's bundled setuptools carry CVEs
# (CVE-2025-47273, CVE-2026-97687, CVE-2026-97689, CVE-2026-114613,
# GHSA-6v7p-g79w-8964) while adding unnecessary attack surface.
RUN rm -rf /usr/local/lib/python*/ensurepip \
           /usr/local/lib/python*/site-packages/pip \
           /usr/local/lib/python*/site-packages/pip-*.dist-info \
           /usr/local/lib/python*/site-packages/setuptools \
           /usr/local/lib/python*/site-packages/setuptools-*.dist-info \
           /usr/local/lib/python*/site-packages/pkg_resources \
           /usr/local/lib/python*/site-packages/wheel \
           /usr/local/lib/python*/site-packages/wheel-*.dist-info \
           /usr/local/bin/pip /usr/local/bin/pip3 /usr/local/bin/pip3.*

# pyseccomp asks ctypes.util.find_library("seccomp") before opening the C
# library. On Alpine that helper relies on linker/compiler discovery tools
# which belong in the builder, so it returns None even though the runtime
# package correctly installed /usr/lib/libseccomp.so.2. Give this binding the
# normal Alpine SONAME as its fallback. The assertion deliberately breaks the
# build if a future pyseccomp changes the line instead of silently publishing
# another unconstrained image.
RUN python -c "import pathlib,sysconfig; p=pathlib.Path(sysconfig.get_path('purelib'))/'pyseccomp.py'; s=p.read_text(); old='_libseccomp_path = ctypes.util.find_library(\"seccomp\")'; assert s.count(old)==1; p.write_text(s.replace(old, old+' or \"/usr/lib/libseccomp.so.2\"'))"

# Importing the packages is not enough: the broken image imported ROM Hub and
# only failed when the Plugins page asked pyseccomp to find its C library. Load
# a real restrictive filter during the build so that exact failure cannot be
# published again.
# The CI smoke image is native amd64. The multi-arch publish that follows runs
# arm64 under QEMU, where seccomp_load is canceled by the emulator (errno 125)
# even though the same filter loads on native Docker. Prove the actual image on
# the native leg and do not mistake QEMU's build environment for arm64 runtime.
RUN if [ "$TARGETARCH" = "amd64" ]; then \
      python -c "import rom_hub, pyseccomp; from rom_hub.sandbox import install; install()"; \
    fi

WORKDIR /app
COPY romarr/ /app/romarr/

# The version this build reports about itself, baked from the release tag by CI.
# An empty value means "unknown", which romarr/version.py turns into a sentinel
# that the update check refuses to compare against latest -- a build that cannot
# say what it is must not advertise somebody else's release number, and must not
# claim to be behind either. See romarr/version.py for the whole chain.
ARG ROMARR_VERSION=""
RUN printf '__version__ = "%s"\n' "${ROMARR_VERSION:-0.0.0+unknown}" \
    > /app/romarr/_version.py

# Diagnostic build provenance. Non-tag builds retain the unknown release
# version while carrying their exact source revision (no fabricated release).
ARG ROMARR_BUILD_KIND="unknown"
ARG ROMARR_SOURCE_REF=""
ARG ROMARR_SOURCE_REVISION=""
ARG ROMARR_SOURCE_REPOSITORY=""
ARG ROMARR_SOURCE_COMMITTED_AT=""
RUN python -c 'import os, pathlib; keys = ("ROMARR_BUILD_KIND", "ROMARR_SOURCE_REF", "ROMARR_SOURCE_REVISION", "ROMARR_SOURCE_REPOSITORY", "ROMARR_SOURCE_COMMITTED_AT"); values = {k.lower(): os.environ.get(k, "") for k in keys}; pathlib.Path("/app/romarr/_build_info.py").write_text("".join(k + " = " + repr(v) + "\n" for k, v in values.items()), encoding="utf-8")'
COPY docker/entrypoint.sh /entrypoint.sh
RUN chmod +x /entrypoint.sh && mkdir -p /config /roms

# Paths chosen for the container, not the host. ROMARR_DATA is a file, so its
# directory is what gets mounted.
#
# LIBRARY_PATH is deliberately NOT set here. It has an older alias,
# ROMM_LIBRARY, and an image ENV beats the application's fallback chain -- so
# setting it here would silently ignore the ROMM_LIBRARY an existing install
# brought with it. The entrypoint defaults it only when neither name is given.
# ROM_HUB_HOME lives under /config so installed plugins survive a container
# recreation the same way settings do. The application default is a path
# inside the container filesystem, which silently loses every plugin on
# `docker compose pull`.
ENV ROMARR_DATA=/config/romarr.json \
    ROM_HUB_HOME=/config/rom-hub \
    ROMARR_PORT=6868 \
    PUID=1000 \
    PGID=1000 \
    UMASK=002 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

VOLUME /config
EXPOSE 6868

# Python is already here, so the healthcheck needs no curl. A non-200 raises.
HEALTHCHECK --interval=30s --timeout=5s --start-period=10s --retries=3 \
    CMD python -c "import os,urllib.request;urllib.request.urlopen('http://127.0.0.1:'+os.environ.get('ROMARR_PORT','6868')+'/api/health',timeout=4)"

LABEL org.opencontainers.image.title="ROMarr" \
      org.opencontainers.image.description="The *arr for games: request a ROM, ROMarr finds it via Prowlarr, grabs it, and files it into your game library" \
      org.opencontainers.image.source="https://github.com/BlizzHacker/romarr" \
      org.opencontainers.image.licenses="MIT" \
      org.opencontainers.image.revision="${ROMARR_SOURCE_REVISION}"

ENTRYPOINT ["/entrypoint.sh"]
CMD ["python", "-m", "romarr"]
