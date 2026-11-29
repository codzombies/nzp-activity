#!/usr/bin/env bash
# Builds the browser engine (nzportable.mjs + nzportable.wasm) from a vril-engine checkout, with Emscripten.
#
#   pipeline/build-client.sh <vril-engine checkout> <output folder>
#
# port/Makefile.web includes upstream's Makefile.sdl and swaps in the browser's network, music and GL glue
# (port/src, port/js). The checkout is only read: the build runs on a copy inside the container, with port/patches
# applied to it. EMSDK_IMAGE picks the Emscripten release; the default is the one this port is tested with.
set -euo pipefail

VRIL=$(cd "$1" && pwd)
OUT=$(mkdir -p "$2" && cd "$2" && pwd)
PORT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../port" && pwd)
IMAGE=${EMSDK_IMAGE:-emscripten/emsdk:7.0.1}

docker run --rm -v "$VRIL:/vril:ro" -v "$PORT:/port:ro" -v "$OUT:/out" -u "$(id -u):$(id -g)" -e HOME=/tmp \
	"$IMAGE" bash -euo pipefail -c '
cp -a /vril /tmp/src && rm -rf /tmp/src/build
cd /tmp/src
git config --global --add safe.directory /tmp/src
for patch in /port/patches/*.patch; do git apply "$patch"; done
emmake make -f /port/Makefile.web -j"$(nproc)" BUILD=build/web >/dev/null
cp build/web/nzportable.mjs build/web/nzportable.wasm /out/
'
echo "Client built in $OUT: $(du -sh "$OUT" | cut -f1)"
