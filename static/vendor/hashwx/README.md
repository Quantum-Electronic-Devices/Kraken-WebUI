# HashWX

`hashwx.wasm` is the unmodified reference build of [HashWX](https://github.com/tevador/hashwx) by tevador, licensed
under the LGPL-3.0 (see `LICENSE`). The browser and the server both run this file.

It was built from commit `74b567a31276a4c5d7cb232a5b7639467f49f961` with Emscripten 7.0.5:

```sh
git clone https://github.com/tevador/hashwx.git && cd hashwx
git checkout 74b567a31276a4c5d7cb232a5b7639467f49f961
docker run --rm -v "$PWD:/src" -w /src \
    emscripten/emsdk@sha256:b65cf3fb6a6737d45401458342164e1e5a1f20b5917bc4dc6c445bae6a0f10c1 \
    bash -c "emcmake cmake -S . -B build && cmake --build build"
sha256sum build/hashwx.wasm # bbcbc11976751a4b977f0822d4870d22c9b12e8cf4cb64d4b7b2a3b6e625f983
```
