#!/bin/sh
# Entrypoint of the Kraken-WebUI image: bring the SQLite database (user accounts and sessions) up to date, then start
# the command (uvicorn by default). `exec` replaces the shell, so the server receives the stop signal of Docker.
set -eu

python manage.py migrate --noinput

exec "$@"
