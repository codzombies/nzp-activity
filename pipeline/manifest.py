"""
Gather one release's files into a folder, with the manifest.json the cog installs from (see the cog's builds.py).

    python3 -I manifest.py --version 2026.11.29.1200-7b8aaea --upstream upstream.json \
        --client build/client --server build/nzp-server-linux-x86_64.tar.gz --data build/data --out release/

--client holds nzportable.mjs and nzportable.wasm (build-client.sh), --data what pack_data.py wrote.
"""

import argparse
import hashlib
import json
import shutil
from pathlib import Path

FORMAT = 1


def entry(path: Path) -> dict:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(1 << 20):
            digest.update(chunk)
    return {"name": path.name, "sha256": digest.hexdigest(), "size": path.stat().st_size}


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--version", required=True)
    parser.add_argument("--upstream", type=Path, required=True)
    parser.add_argument("--client", type=Path, required=True)
    parser.add_argument("--server", type=Path, required=True)
    parser.add_argument("--data", type=Path, required=True)
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    data_info = json.loads((args.data / "data.json").read_text())
    files = [
        args.client / "nzportable.mjs",
        args.client / "nzportable.wasm",
        args.server,
        args.data / data_info["file"],
    ]
    args.out.mkdir(parents=True, exist_ok=True)
    for path in files:
        shutil.copyfile(path, args.out / path.name)

    data = entry(args.out / data_info["file"])
    if data["sha256"] != data_info["sha256"]:
        raise SystemExit("The data archive doesn't match its data.json")
    manifest = {
        "format": FORMAT,
        "version": args.version,
        "upstream": json.loads(args.upstream.read_text()),
        "client": [entry(args.out / "nzportable.mjs"), entry(args.out / "nzportable.wasm")],
        "server": entry(args.out / args.server.name),
        "data": data
        | {"tar_size": data_info["tar_size"], "tar_sha256": data_info["tar_sha256"], "maps": data_info["maps"]},
    }
    (args.out / "manifest.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(f"Release {args.version} in {args.out}")


if __name__ == "__main__":
    main()
