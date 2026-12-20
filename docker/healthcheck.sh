#!/bin/sh
# Docker health check of the Kraken-WebUI image.
#
# Django rejects requests whose Host header is not in DJANGO_ALLOWED_HOSTS, so the request is sent with the first
# allowed host name instead of "localhost". A leading dot (".example.com", which allows all subdomains) is removed and
# a wildcard ("*") falls back to localhost. Like the settings (config/settings_sources.py), a readable
# DJANGO_ALLOWED_HOSTS_FILE wins over DJANGO_ALLOWED_HOSTS. The port follows UVICORN_PORT, the port uvicorn listens on.
set -eu

hosts="${DJANGO_ALLOWED_HOSTS:-}"
if [ -n "${DJANGO_ALLOWED_HOSTS_FILE:-}" ] && [ -r "${DJANGO_ALLOWED_HOSTS_FILE}" ]; then
    file_hosts="$(cat "${DJANGO_ALLOWED_HOSTS_FILE}")"
    if [ -n "$(echo "${file_hosts}" | tr -d '[:space:]')" ]; then
        hosts="${file_hosts}"
    fi
fi
host="${hosts:-localhost}"
host="${host%%,*}"
host="$(echo "${host}" | tr -d '[:space:]')"
host="${host#.}"
if [ -z "${host}" ] || [ "${host}" = "*" ]; then
    host="localhost"
fi

exec curl --fail --silent --show-error --output /dev/null --max-time 5 \
    --header "Host: ${host}" "http://127.0.0.1:${UVICORN_PORT:-8000}/health/"
