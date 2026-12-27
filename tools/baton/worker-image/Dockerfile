ARG BASE
FROM ${BASE}
USER root
# Native toolchain (owner rulings 2026-12-23, probes 00D/00E; v8 = v6/v7 + pkg-config, on the 12.14.5 base images):
# - Debian clang 19 stays as `clang` (what the tree uses until Job 00G names clang-23), now with its ASAN runtime;
# - clang-23 from apt.llvm.org (/usr/lib/llvm-23), with lld, llvm tools and its sanitizer runtimes;
# - the stdlib always links -lz; libdw/libunwind/libelf are the debug-lane backtrace libraries; valgrind for memcheck.
ARG LLVM_MAJOR=23
ARG LLVM_KEY_FPR=6084F3CF814B57C1CF12EFD515CF4D18AF4F7421
RUN set -e; apt-get update; \
    apt-get install --no-install-recommends -y ca-certificates curl gnupg; \
    install -d -m 0755 /etc/apt/keyrings; \
    curl -fsSL https://apt.llvm.org/llvm-snapshot.gpg.key -o /tmp/llvm.asc; \
    fpr=$(gpg --with-colons --show-keys /tmp/llvm.asc | awk -F: '$1=="fpr"{print $10; exit}'); \
    [ "$fpr" = "$LLVM_KEY_FPR" ] || { echo "apt.llvm.org key fingerprint $fpr != $LLVM_KEY_FPR" >&2; exit 1; }; \
    mv /tmp/llvm.asc /etc/apt/keyrings/apt.llvm.org.asc; \
    codename=$(. /etc/os-release; echo "$VERSION_CODENAME"); \
    echo "deb [signed-by=/etc/apt/keyrings/apt.llvm.org.asc] http://apt.llvm.org/$codename/ llvm-toolchain-$codename-$LLVM_MAJOR main" \
      > /etc/apt/sources.list.d/apt.llvm.org.list; \
    apt-get update; \
    apt-get install --no-install-recommends -y build-essential pkg-config binutils-gold clang libclang-rt-19-dev lld zlib1g-dev \
      libdw-dev libunwind-dev libelf-dev valgrind \
      clang-$LLVM_MAJOR lld-$LLVM_MAJOR llvm-$LLVM_MAJOR libclang-rt-$LLVM_MAJOR-dev; \
    rm -rf /var/lib/apt/lists/*
# CPython 3.15.3 from python-build-standalone (same build the driftc scie bundles), sha256-pinned.
ARG PBS_TAG=20261215
ARG PY_VERSION=3.15.3
ARG PBS_SHA256=77d546b24ce1aa47a12680ce41ed6daab65f55777fe56de6592a1bab71dbe49f
RUN set -e; f=cpython-$PY_VERSION+$PBS_TAG-x86_64-unknown-linux-gnu-install_only.tar.gz; \
    curl -fsSL -o "/tmp/$f" \
      "https://github.com/astral-sh/python-build-standalone/releases/download/$PBS_TAG/cpython-$PY_VERSION%2B$PBS_TAG-x86_64-unknown-linux-gnu-install_only.tar.gz"; \
    echo "$PBS_SHA256  /tmp/$f" | sha256sum -c -; \
    mkdir -p /opt/python/$PY_VERSION; tar -C /opt/python/$PY_VERSION --strip-components=1 -xzf "/tmp/$f"; rm -f "/tmp/$f"; \
    /opt/python/$PY_VERSION/bin/python3 -c "import sys; assert sys.version.split()[0] == '$PY_VERSION', sys.version"
# Project Python environment (drift-lang requirements.txt, pex pinned there).
COPY requirements.txt /opt/drift-venv/requirements.txt
RUN /opt/python/$PY_VERSION/bin/python3 -m venv /opt/drift-venv \
    && /opt/drift-venv/bin/pip install --no-cache-dir -r /opt/drift-venv/requirements.txt
# Warm pex: one throwaway --scie eager build per deploy PEX (driftc: lark, cryptography, zstandard; drift:
# cryptography, zstandard), same pins and flags, so the gate reuses science, the CPython build and the wheels.
ENV PEX_ROOT=/opt/drift-pex-root
RUN set -e; mkdir -p "$PEX_ROOT"; d=$(mktemp -d); printf 'def main():\n\tprint("warm")\n' > "$d/warm_entry.py"; \
    r=/opt/drift-venv/requirements.txt; pin() { grep -i "^$1==" "$r"; }; \
    pyv=$(/opt/drift-venv/bin/python3 -c 'import sys; print(f"{sys.version_info.major}.{sys.version_info.minor}")'); \
    /opt/drift-venv/bin/pex "$(pin lark)" "$(pin cryptography)" "$(pin zstandard)" \
      -D "$d" -e warm_entry:main --scie eager --scie-python-version "$pyv" \
      --python /opt/drift-venv/bin/python3 -o "$d/warm"; \
    /opt/drift-venv/bin/pex "$(pin cryptography)" "$(pin zstandard)" \
      -D "$d" -e warm_entry:main --scie eager --scie-python-version "$pyv" \
      --python /opt/drift-venv/bin/python3 -o "$d/warm2"; \
    SCIE_BASE="$d/nce" "$d/warm"; rm -rf "$d"; \
    chown -R 65532:65532 "$PEX_ROOT"; chmod -R a+rX "$PEX_ROOT"
ARG REQ_COMMIT=unknown
USER 65532:65532
LABEL org.opencontainers.image.title="drift-lang-worker" \
      org.opencontainers.image.source="drift-lang" \
      drift.requirements.commit="${REQ_COMMIT}" \
      drift.pex.version="2.109.4" \
      drift.python="3.15.3+20261215" \
      drift.llvm="clang-23-apt.llvm.org" \
      drift.clang="debian-clang-19"
