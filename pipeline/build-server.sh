#!/usr/bin/env bash
# Builds the co-op (dedicated) server for Linux x86_64 from a vril-engine checkout, inside Ubuntu 22.04 so the
# result runs on any distribution with glibc 2.35 or newer (Ubuntu 22.04+, Debian 12+).
#
#   pipeline/build-server.sh <vril-engine checkout> <output folder>
#
# Upstream's SDL build already runs as a headless dedicated server (-dedicated N -renderer headless). Its shared
# libraries (SDL2, SDL2_mixer, GL and theirs) go in lib/ beside it with an $ORIGIN rpath, so the bot's machine needs
# none of them installed. libbindlocal.so (port/server/bindlocal.c) keeps the server on 127.0.0.1.
#
# The checkout is only read: the build runs on a copy inside the container, with port/patches applied to it.
set -euo pipefail

VRIL=$(cd "$1" && pwd)
OUT=$(mkdir -p "$2" && cd "$2" && pwd)
PORT=$(cd "$(dirname "${BASH_SOURCE[0]}")/../port" && pwd)
IMAGE=${SERVER_IMAGE:-ubuntu:22.04}

docker run --rm -v "$VRIL:/vril:ro" -v "$PORT:/port:ro" -v "$OUT:/out" -e HOST_UID="$(id -u)" -e HOST_GID="$(id -g)" \
	"$IMAGE" bash -euo pipefail -c '
apt-get update -qq
DEBIAN_FRONTEND=noninteractive apt-get install -y -qq --no-install-recommends \
	build-essential git pkg-config patchelf libsdl2-dev libsdl2-mixer-dev libgl-dev libglu1-mesa-dev >/dev/null
cp -a /vril /src && rm -rf /src/build
cd /src
git config --global --add safe.directory /src
for patch in /port/patches/*.patch; do git apply "$patch"; done
# Makefile.sdl makes the window icon with ffmpeg and xxd. A headless server has no window, so a blank icon written
# first (newer than the PNG, so make keeps it) saves installing ffmpeg
mkdir -p build/server
echo "static const unsigned char nzportable_icon_rgba[128 * 128 * 4];" > build/server/nzportable_icon.h
CFLAGS="-O2" make -f Makefile.sdl -j"$(nproc)" BUILD=build/server >/dev/null
mkdir -p /out/lib
cp build/server/nzportable /out/nzportable
cc -shared -fPIC -O2 -o /out/libbindlocal.so /port/server/bindlocal.c -ldl
# Bundle every library the binary loads except glibc itself and the dynamic loader
ldd /out/nzportable | awk "/=> \\// { print \$3 }" | while read -r lib; do
	case "$(basename "$lib")" in
		libc.so*|libm.so*|libdl.so*|libpthread.so*|librt.so*|ld-linux*|libresolv.so*) ;;
		*) cp -L "$lib" /out/lib/ ;;
	esac
done
patchelf --set-rpath "\$ORIGIN/lib" /out/nzportable
for lib in /out/lib/*.so*; do patchelf --set-rpath "\$ORIGIN" "$lib"; done
strip /out/nzportable
chown -R "$HOST_UID:$HOST_GID" /out
'
echo "Server built in $OUT: $(du -sh "$OUT" | cut -f1)"
