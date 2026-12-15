#!/usr/bin/env bash
# Move kraken-config-models (the models of the configuration database, published by the sensor daemon) to a release
# of the daemon and regenerate the hash-pinned requirements.txt.
#
#   scripts/update-config-models.sh          the latest release of the daemon
#   scripts/update-config-models.sh 5.4.0    a given release (git tag)
#
# The package is pinned to the release tarball of the daemon in pyproject.toml and in the mypy hook of
# .pre-commit-config.yaml. Dependabot does not update URL dependencies, so the "Update config models" workflow runs this.
# Needs uv (https://docs.astral.sh/uv/): python -m pip install --group lock
set -euo pipefail

cd "$(dirname "$0")/.."

REPOSITORY="PatrickBaus/sensorDaemon"
FILES=(pyproject.toml .pre-commit-config.yaml)
# The tag in https://github.com/PatrickBaus/sensorDaemon/archive/refs/tags/<tag>.tar.gz#subdirectory=models
PATTERN="(${REPOSITORY}/archive/refs/tags/)([^/\"]+)(\.tar\.gz#subdirectory=models)"

if [[ $# -gt 0 ]]; then
    tag="$1"
else
    tag="$(python3 - "${REPOSITORY}" <<'PYTHON'
import json
import sys
import urllib.request

with urllib.request.urlopen(f"https://api.github.com/repos/{sys.argv[1]}/releases/latest", timeout=30) as response:
    print(json.load(response)["tag_name"])
PYTHON
)"
fi
if [[ ! "${tag}" =~ ^[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Not a release tag of the daemon: '${tag}'" >&2
    exit 1
fi

current="$(grep -ohE "${PATTERN}" pyproject.toml | sed -E "s|${PATTERN}|\2|" | sort -u)"
if [[ -z "${current}" || "${current}" == *$'\n'* ]]; then
    echo "Cannot find the one pinned release of kraken-config-models in pyproject.toml" >&2
    exit 1
fi
if [[ "${current}" == "${tag}" ]]; then
    echo "kraken-config-models is already at ${tag}"
    exit 0
fi

echo "Updating kraken-config-models from ${current} to ${tag}"
sed -i -E "s|${PATTERN}|\1${tag}\3|g" "${FILES[@]}"
# Keep the other pins, only the URL of kraken-config-models changed
scripts/update-requirements.sh
