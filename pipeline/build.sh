#!/usr/bin/env bash
# Builds one complete release from what the NZ:P team has published right now: the browser engine, the co-op server
# and the game data, gathered with their manifest.json into <output folder>. Needs Docker, git, curl and Python 3.10+.
#
#   pipeline/build.sh <output folder> [upstream.json]
#
# upstream.json (from upstream.py state) pins what to build. Without it, the newest of everything is built.
# VERSION overrides the release version; WORK keeps the downloads and builds in a folder of your choice.
set -euo pipefail

HERE=$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)
OUT=$(mkdir -p "$1" && cd "$1" && pwd)
WORK=${WORK:-$(mktemp -d)}
mkdir -p "$WORK"
WORK=$(cd "$WORK" && pwd)

if [ -n "${2:-}" ]; then
	cp "$2" "$WORK/upstream.json"
else
	python3 -I "$HERE/upstream.py" state > "$WORK/upstream.json"
fi
field() { python3 -I -c "import json,sys; d=json.load(open(sys.argv[1])); print(d[sys.argv[2]][sys.argv[3]])" "$WORK/upstream.json" "$1" "$2"; }
COMMIT=$(field vril-engine commit)
VERSION=${VERSION:-$(date -u +%Y.%m.%d.%H%M)-${COMMIT:0:7}}
echo "Building release $VERSION (vril-engine ${COMMIT:0:7})"

# The engine at exactly the commit upstream.json names. Its build stamps git info, so it stays a git checkout
rm -rf "$WORK/vril-engine"
git init -q "$WORK/vril-engine"
git -C "$WORK/vril-engine" fetch -q --depth 1 https://github.com/nzp-team/vril-engine "$COMMIT"
git -C "$WORK/vril-engine" checkout -q FETCH_HEAD

curl -fsSL -o "$WORK/standard-nzp-qc.zip" "$(field quakec url)"
curl -fsSL -o "$WORK/pc-nzp-assets.zip" "$(field assets url)"

"$HERE/build-client.sh" "$WORK/vril-engine" "$WORK/client"
"$HERE/build-server.sh" "$WORK/vril-engine" "$WORK/server"
# The same files give the same archive: sorted, no times or owners
tar --sort=name --mtime=@0 --owner=0 --group=0 --numeric-owner -C "$WORK/server" -cf - . \
	| gzip -9n > "$WORK/nzp-server-linux-x86_64.tar.gz"

python3 -I "$HERE/pack_data.py" --assets "$WORK/pc-nzp-assets.zip" --quakec "$WORK/standard-nzp-qc.zip" --out "$WORK/data"
python3 -I "$HERE/manifest.py" --version "$VERSION" --upstream "$WORK/upstream.json" --client "$WORK/client" \
	--server "$WORK/nzp-server-linux-x86_64.tar.gz" --data "$WORK/data" --out "$OUT"
