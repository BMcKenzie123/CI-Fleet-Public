# github-runner-exporter container image.
#
# Mirrors auth-helper's two-stage layout: builder installs deps into a
# venv, runtime stage copies just the venv + source. Same base image
# (python:3.12-slim) for layer-cache reuse with auth-helper.

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY pyproject.toml README.md ./
COPY runner_exporter ./runner_exporter

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir .


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

RUN mkdir -p /app/keys

COPY --from=builder /opt/venv /opt/venv
COPY runner_exporter /app/runner_exporter
COPY README.md /app/README.md

WORKDIR /app

# Same root-inside-container rationale as auth-helper: the host's App
# private key is bind-mounted root:root 0600, and the LXC sets
# raw.idmap "both 0 0" so root in the container maps to host UID 0.
# Defense-in-depth lives in the surrounding LXC + nftables, not in
# attempting a non-root UID with a shifted user namespace.

EXPOSE 9200
ENTRYPOINT ["github-runner-exporter"]
