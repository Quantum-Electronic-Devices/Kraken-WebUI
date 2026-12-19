# syntax=docker/dockerfile:1
# The tag is pinned by digest, so a build always starts from the reviewed base image. Dependabot (docker ecosystem)
# opens a pull request for a new Alpine release or a rebuilt image.
FROM alpine:3.25.1@sha256:deacde40308b959536d03736c06b3d40e090189155a25fe244ec5c606cf9dc2e AS base
ENV APP_USER=appuser \
    APP_USER_ID=5556 \
    WORK_DIR=/app \
    DATA_DIR=/data \
    VIRTUAL_ENV=/opt/venv \
    PYTHON_VERSION=3.14.11 \
    PYTHONDONTWRITEBYTECODE=1 \
    PYTHONUNBUFFERED=1
ENV PATH="$VIRTUAL_ENV/bin:$PATH"

# Minimal Python from Alpine's repos (shared by all stages), frozen to the
# PYTHON_VERSION minor series ("~=" is apk's fuzzy match, so 3.14 -> 3.14.x).
# PYTHON_VERSION is bumped to the latest patch by the "Update Python version" workflow.
# The venv symlinks to /usr/bin/python3, so every stage needs this same package.
# tzdata: the time zone database, for TZ (Django converts the times shown on the pages with zoneinfo, even for UTC).
RUN apk --no-cache add "python3~=${PYTHON_VERSION}" tzdata

# ============================================
# Stage 1: Build stage
# ============================================
FROM base AS builder

# Install build dependencies
RUN apk --no-cache upgrade \
    && apk add --no-cache py3-pip

# Create virtual environment WITHOUT pip/setuptools. Packages are installed from
# the builder's system pip via `pip --python`, so the venv never contains pip.
RUN python3 -m venv --without-pip $VIRTUAL_ENV

# Install the runtime dependencies first, so this layer stays cached as long as requirements.txt does not change.
# They come from the hash-pinned requirements.txt (including the "prod" extra, uvicorn), so a build installs exactly
# the reviewed files.
COPY requirements.txt ${WORK_DIR}/
WORKDIR ${WORK_DIR}
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    pip --python $VIRTUAL_ENV/bin/python install --require-hashes -r requirements.txt

# Application code. The project itself is installed without resolving dependencies, and `pip check` fails the build
# if requirements.txt no longer satisfies the ranges in pyproject.toml.
# The build context has no .git, so the version (the git tag, see [tool.setuptools_scm] in pyproject.toml) is passed as
# build argument, e.g. --build-arg VERSION=0.2.0. Without it the version is the fallback 0.0.0+unknown.
ARG VERSION=""
COPY . ${WORK_DIR}
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    SETUPTOOLS_SCM_PRETEND_VERSION_FOR_KRAKEN_WEBUI="${VERSION}" \
    pip --python $VIRTUAL_ENV/bin/python install --no-deps . \
    && pip --python $VIRTUAL_ENV/bin/python check

# The QED logos are downloaded from the Logos release pinned in .logos_version (the "Update statics" workflow bumps it).
# The token is only mounted for this step, so the third-party build code installed above can never read it.
RUN --mount=type=secret,id=GITHUB_TOKEN,required=false \
    GITHUB_TOKEN="$(cat /run/secrets/GITHUB_TOKEN 2>/dev/null || true)" sync-git-assets

# ============================================
# Stage 2: Production builder stage
# ============================================
FROM builder AS builder_prod

RUN python manage.py collectstatic --noinput

# ============================================
# Stage 3: Test stage
# ============================================
FROM builder_prod AS test

# Test the code against a copy of the venv, so the test dependencies (coverage, mongomock, ...) never land in the
# production image. pyproject.toml enforces 100 % test coverage. Runs once per target platform.
RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    cp -a $VIRTUAL_ENV /tmp/venv-test \
    && pip --python /tmp/venv-test/bin/python install --group test \
    && /tmp/venv-test/bin/python -m coverage run manage.py test \
    && /tmp/venv-test/bin/python -m coverage report \
    && touch /tmp/tests-passed

# ============================================
# Stage 4: Production stage
# ============================================
FROM base AS prod
LABEL description="Kraken-WebUI: web interface for the LabKraken sensor daemon."

# The port uvicorn listens on. Change it with -e UVICORN_PORT=...; EXPOSE only documents the default.
ENV UVICORN_HOST=0.0.0.0 \
    UVICORN_PORT=8000
EXPOSE 8000

# The SQLite database of the web interface (user accounts and sessions) lives on a volume.
ENV DJANGO_DEBUG=false \
    DJANGO_DATABASE_PATH=/data/webui.sqlite3

# Install runtime deps. The unprivileged user has a fixed UID/GID, so that mounted volumes and secrets can be given
# the right owner on the host.
RUN apk --no-cache upgrade \
    && apk add --no-cache curl \
    && addgroup -g ${APP_USER_ID} ${APP_USER} \
    && adduser -D -u ${APP_USER_ID} -G ${APP_USER} ${APP_USER} \
    && install -d -o ${APP_USER} -g ${APP_USER} ${DATA_DIR}

# Only build the production image if the tests passed
COPY --from=test /tmp/tests-passed /tmp/tests-passed
# Copy virtual environment from builder
COPY --from=builder_prod $VIRTUAL_ENV $VIRTUAL_ENV
# Copy application code (without tests and build leftovers). It stays owned by root, so the unprivileged runtime user
# can read but not modify it.
COPY --from=builder_prod \
     --exclude=**/tests --exclude=build --exclude=*.egg-info --exclude=docker \
     ${WORK_DIR} ${WORK_DIR}
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/docker-entrypoint.sh
COPY --chmod=755 docker/healthcheck.sh /usr/local/bin/docker-healthcheck.sh
WORKDIR ${WORK_DIR}

VOLUME ["/data"]

# Switch to non-root user
USER ${APP_USER}

HEALTHCHECK --interval=30s --timeout=10s --start-period=30s --start-interval=2s --retries=3 \
    CMD ["docker-healthcheck.sh"]

# The entrypoint applies the database migrations, then starts the command.
ENTRYPOINT ["docker-entrypoint.sh"]
# Exactly one worker: the live data hub (MQTT subscription and history buffer) lives in the process. On a shutdown,
# uvicorn closes the WebSockets of the pages at once and waits at most 5 s for the other open requests.
# Behind a reverse proxy, set FORWARDED_ALLOW_IPS to the address of the proxy (read by uvicorn).
# The address and port come from UVICORN_HOST and UVICORN_PORT (set above, read by uvicorn), so they can be changed
# with environment variables. Command line flags would take precedence over them, so they are not passed here.
# The log config gives uvicorn's lines the time and format of the application (see core/logformat.py).
CMD ["uvicorn", "config.asgi:application", \
     "--log-config", "config/uvicorn_logging.json", \
     "--workers", "1", \
     "--proxy-headers", \
     "--no-server-header", \
     "--timeout-graceful-shutdown", "5"]

# ============================================
# Stage 5: Development builder stage
# ============================================
FROM builder AS builder_dev

RUN --mount=type=cache,target=/root/.cache/pip,sharing=locked \
    pip --python $VIRTUAL_ENV/bin/python install --group dev

# ============================================
# Stage 6: Development stage
# ============================================
FROM base AS dev
# The port uvicorn listens on. Change it with -e UVICORN_PORT=...; EXPOSE only documents the default.
ENV UVICORN_HOST=0.0.0.0 \
    UVICORN_PORT=8000
EXPOSE 8000

ENV DJANGO_DEBUG=true \
    DJANGO_SECURE_COOKIES=false \
    DJANGO_DATABASE_PATH=/data/webui.sqlite3

RUN apk --no-cache upgrade \
    && apk add --no-cache curl git \
    && addgroup -g ${APP_USER_ID} ${APP_USER} \
    && adduser -D -u ${APP_USER_ID} -G ${APP_USER} ${APP_USER} \
    && install -d -o ${APP_USER} -g ${APP_USER} ${DATA_DIR}

# Copy virtual environment from builder
COPY --from=builder_dev $VIRTUAL_ENV $VIRTUAL_ENV
# Copy application code
COPY --chown=${APP_USER}:${APP_USER} --from=builder_dev ${WORK_DIR} ${WORK_DIR}
COPY --chmod=755 docker/entrypoint.sh /usr/local/bin/docker-entrypoint.sh
WORKDIR ${WORK_DIR}

VOLUME ["/data"]

# Switch to non-root user
USER ${APP_USER}

ENTRYPOINT ["docker-entrypoint.sh"]
# serve runs uvicorn instead of runserver, as the live data is served via ASGI. It takes UVICORN_HOST and UVICORN_PORT
# from the container environment or from a .env file in the mounted source tree, like a local run. ServeStatic serves
# the static files from the source tree in debug mode.
CMD ["python", "manage.py", "serve", "--reload"]

# ============================================
# Default target: production
# ============================================
FROM prod
