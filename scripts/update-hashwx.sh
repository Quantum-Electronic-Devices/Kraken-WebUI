#!/usr/bin/env bash
# Move static/vendor/hashwx/hashwx.wasm (HashWX, the hash function of the sign-in puzzles) to a release of HashWX.
#
#   scripts/update-hashwx.sh           the latest release, does nothing if it is the current one
#   scripts/update-hashwx.sh v1.0.0    a given release (git tag), e.g. to check that the file is the build of its source
#
# HashWX has no package with the WebAssembly file, so it is built from the source, always with the same compiler. The
# "Update HashWX" workflow runs this. Needs git and Docker.
set -euo pipefail

cd "$(dirname "$0")/../static/vendor/hashwx"

REPOSITORY="https://github.com/tevador/hashwx.git"
COMPILER="emscripten/emsdk:7.0.5@sha256:b65cf3fb6a6737d45401458342164e1e5a1f20b5917bc4dc6c445bae6a0f10c1"

current="$(sed -n 's/^- Release: //p' README.md)"
if [[ $# -gt 0 ]]; then
    tag="$1"
else
    tag="$(git ls-remote --tags --refs "${REPOSITORY}" | sed -nE 's|.*refs/tags/(v[0-9]+\.[0-9]+\.[0-9]+)$|\1|p' \
        | sort -V | tail -n 1)"
    if [[ -n "${tag}" && "${tag}" == "${current}" ]]; then
        echo "HashWX is already at ${tag}"
        exit 0
    fi
fi
if [[ ! "${tag}" =~ ^v[0-9]+\.[0-9]+\.[0-9]+$ ]]; then
    echo "Not a release tag of HashWX: '${tag}'" >&2
    exit 1
fi

echo "Updating HashWX from ${current} to ${tag}"
source="$(mktemp -d)"
trap 'rm -rf "${source}"' EXIT
git -c advice.detachedHead=false clone --quiet --depth 1 --branch "${tag}" "${REPOSITORY}" "${source}"

# The source goes in and the file comes out through a pipe: the build sees neither the network nor this repository. It
# only counts if the tests of HashWX pass.
git -C "${source}" archive HEAD | docker run --rm --interactive --network none "${COMPILER}" bash -euc '
    {
        mkdir /tmp/hashwx && cd /tmp/hashwx && tar -x
        emcmake cmake -S . -B build
        cmake --build build --target hashwx hashwx-tests
        cd build && node hashwx-tests.js
    } >&2
    cat hashwx.wasm' > "${source}/hashwx.wasm"

cp "${source}/hashwx.wasm" "${source}/LICENSE" .
sed -i -E \
    -e "s|^- Release: .*|- Release: ${tag}|" \
    -e "s|^- Commit: .*|- Commit: $(git -C "${source}" rev-parse HEAD)|" \
    -e "s|^- SHA-256 of the file: .*|- SHA-256 of the file: $(sha256sum hashwx.wasm | cut -d ' ' -f 1)|" README.md
