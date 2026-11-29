"""
Pack upstream's game data into one archive for the browser client and the co-op server.

    python3 -I pack_data.py --assets pc-nzp-assets.zip --quakec standard-nzp-qc.zip --out dist/

Writes dist/nzp-data-<hash>.tar.gz and dist/data.json (the archive's name, hash, size and the playable maps).

The tar inside is deterministic: the same upstream data gives the same bytes, and so the same hash, which names the
archive. The browser keeps the data in IndexedDB under that hash, so an update that only changes the engine doesn't
make players download the game data again. (The gzip around it can differ between zlib builds, like zlib and
zlib-ng, so the name comes from the tar, not from the .gz file.)
"""

import argparse
import gzip
import hashlib
import io
import json
import sys
import tarfile
import zipfile
from pathlib import Path, PurePosixPath

# version.txt is the build string the main menu shows. It changes with every build, so it doesn't go in the
# archive (that would change its hash every time): the client and server write it themselves at start
VOLATILE = {"nzp/version.txt"}


def read_zip(path: Path, prefix: str) -> dict[str, bytes]:
    files = {}
    with zipfile.ZipFile(path) as archive:
        for info in archive.infolist():
            if info.is_dir():
                continue
            name = PurePosixPath(prefix, info.filename).as_posix()
            # Refuse anything that would land outside the game folder when unpacked
            if name.startswith("/") or ".." in PurePosixPath(name).parts:
                raise SystemExit(f"Refusing unsafe path in {path.name}: {info.filename}")
            files[name] = archive.read(info)
    return files


def map_info(files: dict[str, bytes]) -> list[dict]:
    """Playable maps: a .bsp with a .txt beside it, whose first line is the title and tenth the author"""
    maps = []
    for name in sorted(files):
        path = PurePosixPath(name)
        if path.parent.as_posix() != "nzp/maps" or path.suffix != ".bsp":
            continue
        info = files.get(path.with_suffix(".txt").as_posix())
        if info is None:
            continue
        lines = info.decode("utf-8", "replace").splitlines()
        title = lines[0].strip() if lines else path.stem
        author = lines[9].strip() if len(lines) > 9 else ""
        maps.append({"name": path.stem, "title": title or path.stem, "author": author})
    return maps


def build_tar(files: dict[str, bytes]) -> tuple[bytes, int, str]:
    """
    The gzipped tar, and the length and sha256 of the tar inside it (what a browser receives once it unpacks the gzip)
    """
    raw = io.BytesIO()
    with tarfile.open(fileobj=raw, mode="w", format=tarfile.USTAR_FORMAT) as tar:
        for name in sorted(files):
            info = tarfile.TarInfo(name)
            info.size = len(files[name])
            info.mtime = 0
            info.mode = 0o644
            tar.addfile(info, io.BytesIO(files[name]))
    packed = io.BytesIO()
    # mtime=0 keeps the gzip header the same between runs
    with gzip.GzipFile(fileobj=packed, mode="wb", compresslevel=9, mtime=0) as gz:
        gz.write(raw.getvalue())
    return packed.getvalue(), len(raw.getvalue()), hashlib.sha256(raw.getvalue()).hexdigest()


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--assets", type=Path, required=True, help="pc-nzp-assets.zip from nzp-team/assets")
    parser.add_argument("--quakec", type=Path, required=True, help="standard-nzp-qc.zip from nzp-team/quakec")
    parser.add_argument("--out", type=Path, required=True)
    args = parser.parse_args()

    files = read_zip(args.assets, "")
    qc = read_zip(args.quakec, "nzp")
    if "nzp/progs.dat" not in qc:
        raise SystemExit(f"{args.quakec.name} has no progs.dat")
    files.update(qc)
    for name in VOLATILE:
        files.pop(name, None)

    maps = map_info(files)
    if not maps:
        raise SystemExit("No playable maps found (a .bsp with a .txt beside it in nzp/maps)")

    data, tar_size, tar_sha256 = build_tar(files)
    digest = hashlib.sha256(data).hexdigest()
    args.out.mkdir(parents=True, exist_ok=True)
    name = f"nzp-data-{tar_sha256[:16]}.tar.gz"
    (args.out / name).write_bytes(data)
    unpacked = sum(len(v) for v in files.values())
    # tar_size is the byte count fetch() hands the page (the hub sends .gz with Content-Encoding)
    manifest = {
        "file": name,
        "sha256": digest,
        "size": len(data),
        "tar_size": tar_size,
        "tar_sha256": tar_sha256,
        "maps": maps,
    }
    (args.out / "data.json").write_text(json.dumps(manifest, indent=2) + "\n")
    print(
        f"{name}: {len(files)} files, {unpacked / 1e6:.1f} MB unpacked, {len(data) / 1e6:.1f} MB packed, "
        f"{len(maps)} maps",
        file=sys.stderr,
    )


if __name__ == "__main__":
    main()
