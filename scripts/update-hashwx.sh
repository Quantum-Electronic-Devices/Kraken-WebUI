#!/usr/bin/env bash
# Build static/vendor/hashwx/hashwx.wasm (HashWX, the hash function of the sign-in puzzles) from its source.
#
#   scripts/update-hashwx.sh              the release pinned in .hashwx_version
#   scripts/update-hashwx.sh --upgrade    move the pin to the newest release, if there is one
#
# The pin has the commit of the release and the SHA-256 of the file. The script fails, and changes nothing, if the tag of
# the pinned release has moved to another commit or if the build gives another file.
#
# HashWX has no package with the WebAssembly file, so it is built here, always with the same compiler. The "Update
# HashWX" workflow runs this with --upgrade. Needs git and Docker.
set -euo pipefail

cd "$(dirname "$0")/.."

REPOSITORY="https://github.com/tevador/hashwx.git"
COMPILER="emscripten/emsdk:7.0.5@sha256:b65cf3fb6a6737d45401458342164e1e5a1f20b5917bc4dc6c445bae6a0f10c1"
PIN=".hashwx_version"
TARGET="static/vendor/hashwx"

fail() {
    echo "$1" >&2
    exit 1
}

# The value of a line of the pin
pinned() {
    sed -n "s/^$1=//p" "${PIN}"
}

# The commit of a release. Of an annotated tag, the second line is the commit.
commit_of() {
    git ls-remote "${REPOSITORY}" "refs/tags/$1" "refs/tags/$1^{}" | tail -n 1 | cut -f 1
}

[[ $# -eq 0 || "$*" == "--upgrade" ]] || fail "Usage: $0 [--upgrade]"

release="$(pinned release)"
commit="$(pinned commit)"
found="$(commit_of "${release}")"
[[ "${found}" == "${commit}" ]] || fail "The tag ${release} of HashWX is at '${found}', but ${PIN} pins ${commit}"

is_new=false
if [[ $# -gt 0 ]]; then
    newest="$(git ls-remote --tags --refs "${REPOSITORY}" \
        | sed -nE 's|.*refs/tags/(v[0-9]+\.[0-9]+\.[0-9]+)$|\1|p' | sort -V | tail -n 1)"
    if [[ "${newest}" == "${release}" ]]; then
        echo "HashWX is already at ${release}"
        exit 0
    fi
    echo "Updating HashWX from ${release} to ${newest}"
    is_new=true
    release="${newest}"
    commit="$(commit_of "${release}")"
fi

source="$(mktemp -d)"
trap 'rm -rf "${source}"' EXIT
git init --quiet "${source}"
git -C "${source}" fetch --quiet --depth 1 "${REPOSITORY}" "${commit}"

# The source goes in and the file comes out through a pipe: the build sees neither the network nor this repository. It
# only counts if the tests of HashWX pass.
git -C "${source}" archive "${commit}" | docker run --rm --interactive --network none "${COMPILER}" bash -euc '
    {
        mkdir /tmp/hashwx && cd /tmp/hashwx && tar -x
        emcmake cmake -S . -B build
        cmake --build build --target hashwx hashwx-tests
        cd build && node hashwx-tests.js
    } >&2
    cat hashwx.wasm' > "${source}/hashwx.wasm"

checksum="$(sha256sum "${source}/hashwx.wasm" | cut -d ' ' -f 1)"
if [[ "${is_new}" == false && "${checksum}" != "$(pinned wasm_sha256)" ]]; then
    fail "The build has the SHA-256 ${checksum}, but ${PIN} pins $(pinned wasm_sha256)"
fi

git -C "${source}" show "${commit}:LICENSE" > "${TARGET}/LICENSE"
cp "${source}/hashwx.wasm" "${TARGET}/hashwx.wasm"
printf 'release=%s\ncommit=%s\nwasm_sha256=%s\n' "${release}" "${commit}" "${checksum}" > "${PIN}"
