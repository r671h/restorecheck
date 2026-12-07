# syntax=docker/dockerfile:1

# Both stages start from the same image, so the virtual environment built in the first one runs on
# the interpreter of the second. Digests pin the exact images; Dependabot proposes updates.
ARG PYTHON_IMAGE=python:3.13-slim-trixie@sha256:168d3a5d10f2152f8e8d77b6843ac82c22a846cfefeef7afdf9aa630404e82a7
ARG UV_IMAGE=ghcr.io/astral-sh/uv:0.13.12@sha256:9a080616fc96583cc7014041433121eec66b0e00d255a25b4d9ba81397716fbb

FROM ${UV_IMAGE} AS uv

# --- build: the application and its dependencies in /opt/restorecheck --------------------------
FROM ${PYTHON_IMAGE} AS build

COPY --from=uv /uv /usr/local/bin/uv
ENV UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    UV_PYTHON_DOWNLOADS=never \
    UV_PROJECT_ENVIRONMENT=/opt/restorecheck
WORKDIR /src

# Dependencies first: this layer is reused until uv.lock changes.
COPY pyproject.toml uv.lock ./
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-install-project

COPY README.md LICENSE ./
COPY src ./src
RUN --mount=type=cache,target=/root/.cache/uv \
    uv sync --frozen --no-dev --no-editable

# --- runtime -------------------------------------------------------------------------------------
FROM ${PYTHON_IMAGE} AS runtime

# pg_restore and psql for the external engine come from the PostgreSQL project's Debian repository
# (PGDG): signed packages linked against this system's libraries and patched through apt. Copying
# binaries out of the official postgres image would tie them to that image's libraries instead.
# The repository key is part of the source tree, so the build downloads no key; CI checks its
# fingerprint (B97B 0AFC AA1A 47F0 44F2  44A0 7FCC 7D46 ACCC 4CF8).
ARG POSTGRES_MAJOR=19
SHELL ["/bin/bash", "-o", "pipefail", "-c"]
COPY docker/pgdg.asc /usr/share/keyrings/pgdg.asc
# The upgrade applies Debian security fixes released after the base image was built, which the
# release's vulnerability scan would otherwise reject. pip is removed: nothing installs packages at
# run time, and its vendored libraries only add vulnerabilities to the image.
RUN . /etc/os-release \
 && printf 'Types: deb\nURIs: https://apt.postgresql.org/pub/repos/apt\nSuites: %s-pgdg\nComponents: main\nSigned-By: /usr/share/keyrings/pgdg.asc\n' \
      "${VERSION_CODENAME}" > /etc/apt/sources.list.d/pgdg.sources \
 && apt-get update \
 && apt-get upgrade -y \
 && apt-get install -y --no-install-recommends "postgresql-client-${POSTGRES_MAJOR}" tini \
 && rm -rf /var/lib/apt/lists/* \
 && python -m pip uninstall --yes --quiet pip

# /var/lib/restorecheck is meant for a volume with the state file and the report; a named volume
# takes over the owner of this directory when it is first mounted.
RUN groupadd --system --gid 10001 restorecheck \
 && useradd --system --uid 10001 --gid 10001 --home-dir /home/restorecheck --create-home \
      --shell /usr/sbin/nologin restorecheck \
 && install -d -o 10001 -g 10001 -m 0750 /var/lib/restorecheck

COPY --from=build /opt/restorecheck /opt/restorecheck

# The PostgreSQL bin directory comes before /usr/bin, whose psql and pg_restore are wrapper scripts.
ENV PATH="/opt/restorecheck/bin:/usr/lib/postgresql/${POSTGRES_MAJOR}/bin:${PATH}" \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1 \
    RESTORECHECK_CONFIG=/etc/restorecheck/restorecheck.yaml

ARG VERSION=""
ARG REVISION=""
ARG CREATED=""
LABEL org.opencontainers.image.title="restorecheck" \
      org.opencontainers.image.description="Prove that database backups can be restored: restore the latest backup into a throwaway PostgreSQL, check it and report." \
      org.opencontainers.image.url="https://github.com/r671h/restorecheck" \
      org.opencontainers.image.source="https://github.com/r671h/restorecheck" \
      org.opencontainers.image.documentation="https://github.com/r671h/restorecheck#readme" \
      org.opencontainers.image.licenses="Apache-2.0" \
      org.opencontainers.image.authors="Ruslan Hryshchenko" \
      org.opencontainers.image.version="${VERSION}" \
      org.opencontainers.image.revision="${REVISION}" \
      org.opencontainers.image.created="${CREATED}"

# Nothing is written to the image at run time: state, reports and downloads go to volumes or /tmp,
# so the container works with a read-only root filesystem.
USER 10001:10001
WORKDIR /home/restorecheck
EXPOSE 9187

# Only `serve` answers; a one-shot `run` container can be started with --no-healthcheck.
HEALTHCHECK --interval=30s --timeout=5s --start-period=30s --retries=3 \
  CMD ["python", "-c", "import os, urllib.request; urllib.request.urlopen(os.environ.get('RESTORECHECK_HEALTHCHECK_URL', 'http://127.0.0.1:9187/healthz'), timeout=3)"]

# tini reaps child processes (pg_restore, psql) and passes signals on; restorecheck handles
# SIGTERM itself and shuts down gracefully.
ENTRYPOINT ["tini", "--", "restorecheck"]
CMD ["serve"]
