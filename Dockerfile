# WebDAQ as one container: the DAQ server, serving its own pages.
#
#   git submodule update --init server/native/caendaq server/native/sis3316daq
#   docker build -t webdaq --build-arg WEBDAQ_VERSION="$(git describe --always --tags)" .
#   docker run -d --restart unless-stopped --stop-timeout 90 -p 5001:5001 \
#       -v webdaq-home:/var/lib/webdaq -v webdaq-experiment:/experiment webdaq --test
#
# --stop-timeout 90 (docker-compose.yml: stop_grace_period): "docker stop"
# otherwise kills the server after 10 s, before it has closed a run in progress.
#
# --restart unless-stopped (docker-compose.yml sets it): the container starts
# with the computer. Inside it the server runs under its supervisor, which
# starts it again when it fails, is asked to restart from the page, or stops
# answering.
#
# (another port: -e WEBDAQ_PORT=8080 -p 8080:8080, so that the health check follows it)
#
# What this image is for: trying WebDAQ, simulated set-ups, and instruments
# reached over the network (Struck SIS3316, a TetrAMM, a monitored Graphite
# value). It is built without CAEN's libraries, which cannot be redistributed,
# so CAEN boards are simulated only; and without ROOT, so runs are not
# converted to ROOT files here. A DAQ computer with CAEN boards on USB or
# optical link is installed with install.sh instead (doc/installation.md).

# ── The pages ────────────────────────────────────────────────────────────────
FROM node:20-slim AS pages
WORKDIR /src/frontend
COPY frontend/package.json frontend/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY frontend/ ./
# The manual the Help page shows (frontend/scripts/build-help.mjs reads ../doc).
COPY doc/ /src/doc/
RUN npm run build:static

# ── The native modules, as wheels (the compilers stay in this stage) ─────────
FROM python:3.12-slim AS wheels
RUN apt-get update \
 && apt-get install -y --no-install-recommends build-essential cmake git \
 && rm -rf /var/lib/apt/lists/*
COPY server/native/ /src/native/
RUN pip wheel --no-cache-dir --no-deps -w /wheels /src/native/caendaq /src/native/sis3316daq

# ── The server ───────────────────────────────────────────────────────────────
FROM python:3.12-slim
ARG WEBDAQ_VERSION=unknown
ENV WEBDAQ_VERSION=${WEBDAQ_VERSION} \
    # The accounts and the session key: keep this on a volume.
    WEBDAQ_HOME=/var/lib/webdaq \
    WEBDAQ_UI_DIR=/opt/webdaq/pages \
    # Says to the Updates page that the update is another image, not a download.
    WEBDAQ_CONTAINER=1 \
    PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1

COPY server/requirements.txt /opt/webdaq/server/requirements.txt
COPY --from=wheels /wheels /tmp/wheels
RUN pip install --no-cache-dir -r /opt/webdaq/server/requirements.txt /tmp/wheels/*.whl \
 && rm -rf /tmp/wheels

COPY server/ /opt/webdaq/server/
# The supervisor that keeps the server running (scripts/webdaq_deploy.py supervise).
COPY scripts/webdaq_deploy.py /opt/webdaq/scripts/webdaq_deploy.py
COPY --from=pages /src/frontend/out/ /opt/webdaq/pages/

# Not root: the server needs to write only its working directory, its
# installation directory and its pid file.
RUN useradd --create-home --uid 1000 webdaq \
 && mkdir -p /experiment /experiments /var/lib/webdaq /opt/webdaq/server/cache \
 && chown -R webdaq:webdaq /experiment /experiments /var/lib/webdaq /opt/webdaq/server/cache
USER webdaq
# /experiments: where "New experiment" on the page makes further ones.
ENV WEBDAQ_EXPERIMENTS_DIR=/experiments
VOLUME ["/var/lib/webdaq", "/experiment", "/experiments"]
EXPOSE 5001

HEALTHCHECK --interval=30s --timeout=5s --start-period=40s --retries=3 \
  CMD python -c "import os, urllib.request; urllib.request.urlopen('http://127.0.0.1:%s/healthz' % (os.environ.get('WEBDAQ_PORT') or 5001), timeout=4)"

# Options of server/main.py follow the image name: --test, --port …
# --default-dir: /experiment until another experiment is opened from the page
# (Settings, Installation). Others must be on a volume too, or they are lost
# with the container: mount one and make it the folder for new experiments.
# Not the server itself but its supervisor: as process 1 it passes the stop of
# "docker stop" on to the server, which closes a run in progress first.
ENTRYPOINT ["python", "/opt/webdaq/scripts/webdaq_deploy.py", "supervise", "--as", "container", \
            "/opt/webdaq/server/main.py", "--default-dir", "/experiment"]
