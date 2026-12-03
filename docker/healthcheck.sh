#!/bin/sh
# Docker health check of the Kraken-WebUI image.
#
# Django rejects requests whose Host header is not in DJANGO_ALLOWED_HOSTS, so the request is sent with the first
# allowed host name instead of "localhost". A leading dot (".example.com", which allows all subdomains) is removed and
# a wildcard ("*") falls back to localhost. The port follows UVICORN_PORT, the port uvicorn listens on.
set -eu

host="${DJANGO_ALLOWED_HOSTS:-localhost}"
host="${host%%,*}"
host="$(echo "${host}" | tr -d '[:space:]')"
host="${host#.}"
if [ -z "${host}" ] || [ "${host}" = "*" ]; then
    host="localhost"
fi

exec curl --fail --silent --show-error --output /dev/null --max-time 5 \
    --header "Host: ${host}" "http://127.0.0.1:${UVICORN_PORT:-8000}/health/"
