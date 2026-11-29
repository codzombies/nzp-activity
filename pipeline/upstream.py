"""
What the NZ:P team has published right now, and whether it differs from what a release was built from.

    python3 -I upstream.py state > upstream.json
        The newest vril-engine commit, the quakec and assets release files the build downloads, and a hash of this
        repository's own port/ and pipeline/ folders (a change to the adapter needs a new build too).

    python3 -I upstream.py changed upstream.json [release-manifest.json]
        Exit 0 when a new build is needed: the state differs from the manifest's "upstream", or there is no manifest
        (no release yet). Exit 1 when the release is current.

GITHUB_TOKEN, when set, raises GitHub's API rate limit. Uses only the standard library.
"""

import hashlib
import json
import os
import sys
import urllib.request
from pathlib import Path

ENGINE = ("nzp-team/vril-engine", os.environ.get("VRIL_REF", "main"))
QUAKEC = ("nzp-team/quakec", "bleeding-edge", "standard-nzp-qc.zip")
ASSETS = ("nzp-team/assets", "newest", "pc-nzp-assets.zip")
HERE = Path(__file__).resolve().parent
OWN = [HERE.parent / "port", HERE]


def api(path: str) -> dict:
    request = urllib.request.Request(
        f"https://api.github.com/{path}", headers={"Accept": "application/vnd.github+json"}
    )
    if os.environ.get("GITHUB_TOKEN"):
        request.add_header("Authorization", f"Bearer {os.environ['GITHUB_TOKEN']}")
    with urllib.request.urlopen(request, timeout=30) as response:
        return json.load(response)


def release_file(repo: str, tag: str, name: str) -> dict:
    release = api(f"repos/{repo}/releases/tags/{tag}")
    for asset in release.get("assets", []):
        if asset.get("name") == name:
            # The asset id changes whenever the file is uploaded again, even under the same tag
            return {"asset": asset["id"], "updated": asset["updated_at"], "url": asset["browser_download_url"]}
    raise SystemExit(f"{repo}'s {tag} release has no {name}")


def own_hash() -> str:
    digest = hashlib.sha256()
    for root in OWN:
        for path in sorted(p for p in root.rglob("*") if p.is_file() and "__pycache__" not in p.parts):
            digest.update(path.relative_to(HERE.parent).as_posix().encode() + b"\0")
            digest.update(hashlib.sha256(path.read_bytes()).digest())
    return digest.hexdigest()[:16]


def state() -> dict:
    repo, ref = ENGINE
    return {
        "vril-engine": {"commit": api(f"repos/{repo}/commits/{ref}")["sha"]},
        "quakec": release_file(*QUAKEC),
        "assets": release_file(*ASSETS),
        "activity": own_hash(),
    }


def comparable(upstream: dict) -> dict:
    """The parts that say what was built: download addresses can change without the files changing"""
    return {
        k: {kk: vv for kk, vv in v.items() if kk != "url"} if isinstance(v, dict) else v for k, v in upstream.items()
    }


def main() -> None:
    if len(sys.argv) >= 2 and sys.argv[1] == "state":
        json.dump(state(), sys.stdout, indent=2)
        print()
        return
    if len(sys.argv) in (3, 4) and sys.argv[1] == "changed":
        now = json.loads(Path(sys.argv[2]).read_text())
        if len(sys.argv) == 3 or not Path(sys.argv[3]).is_file():
            print("No release yet: build")
            sys.exit(0)
        built = json.loads(Path(sys.argv[3]).read_text()).get("upstream", {})
        changed = [k for k in comparable(now) if comparable(now).get(k) != comparable(built).get(k)]
        if changed:
            print(f"Changed since the last release: {', '.join(changed)}")
            sys.exit(0)
        print("The last release is current")
        sys.exit(1)
    raise SystemExit(__doc__)


if __name__ == "__main__":
    main()
