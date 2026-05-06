# auth-helper container image.
#
# Multi-stage: a builder stage installs deps into a venv, the runtime
# stage copies just the venv + source. Keeps the final image small and
# leaves no pip cache or build tools behind.

FROM python:3.12-slim AS builder

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PIP_NO_CACHE_DIR=1 \
    PIP_DISABLE_PIP_VERSION_CHECK=1

WORKDIR /build
COPY pyproject.toml README.md ./
COPY auth_helper ./auth_helper

RUN python -m venv /opt/venv \
    && /opt/venv/bin/pip install --no-cache-dir .


FROM python:3.12-slim AS runtime

ENV PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    PATH=/opt/venv/bin:$PATH

RUN mkdir -p /app/keys

COPY --from=builder /opt/venv /opt/venv
COPY auth_helper /app/auth_helper
COPY README.md /app/README.md

WORKDIR /app

# Run as root inside the container. The host's App private key is
# bind-mounted root:root 0600 from /etc/ci-fleet/gh-app.pem; switching
# to a non-root UID inside the container would mean either making the
# host file world-readable (worse) or coordinating a stable UID/GID
# across host, LXC, and container (brittle). The auth-helper LXC sets
# raw.idmap "both 0 0" (see SECURITY.md), so root in the container
# maps to host UID 0 — the user-namespace boundary is intentionally
# flat for this one LXC. Defense-in-depth here is the unprivileged LXC
# (no security.privileged), the read-only key mount at every layer,
# the lxdbr-ci-only network reachability, and the App's narrow org-
# runners + actions:read permission scope.

EXPOSE 8080
ENTRYPOINT ["auth-helper"]
