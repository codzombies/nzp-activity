"""
Installs NZ:P releases: the browser engine, the game data and the co-op server, built together by the pipeline
(see the repository's pipeline/ folder) and published as one GitHub release with a manifest.json.

    manifest.json = {
        "format": 1,
        "version": "2026.11.29-7b8aaea",
        "upstream": {"vril-engine": "<commit>", "quakec": "<release id>", "assets": "<release id>"},
        "client": [{"name": "nzportable.mjs", "sha256": "...", "size": 123}, {"name": "nzportable.wasm", ...}],
        "server": {"name": "nzp-server-linux-x86_64.tar.gz", "sha256": "...", "size": 123},
        "data": {"name": "nzp-data-<hash>.tar.gz", "sha256": "...", "size": 123, "tar_size": 123, "tar_sha256": "...",
                 "maps": [{"name": "ndu", "title": "Nacht der Untoten", "author": "..."}]}
    }

Where a release goes, under the cog's data folder:

    web/builds/<version>/     the engine, which players download (web/ is the hub's web_dir)
    web/data/<data name>      the game data, which players download once per data version
    web/current.json          what the lobby page starts by default: the newest release
    releases/<version>/       manifest.json, and server/ with the co-op server
    game/<data hash>/         the game data unpacked, for the co-op servers

A release only counts as installed once every part is in place, so a failed download never leaves a broken one. The
previous release stays, along with any a running co-op server still uses: players in that game need its engine.
"""

from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import os
import re
import shutil
import stat
import tarfile
import typing as t
from dataclasses import dataclass
from pathlib import Path, PurePosixPath

import aiohttp

log = logging.getLogger("red.nzportable.builds")

FORMAT = 1
# Release and file names become paths and URLs: nothing but these characters
SAFE_NAME = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{0,99}$")
MAX_MANIFEST = 1024 * 1024
MAX_FILE = 1024 * 1024 * 1024
USER_AGENT = "nzportable-activity"
CHUNK = 1024 * 1024
# How many of the newest releases to look through. The pipeline keeps fewer than this
LISTED = 30


class InstallError(Exception):
    """Something the bot owner can read and act on"""


@dataclass(frozen=True)
class Release:
    version: str
    manifest: dict
    folder: Path

    @property
    def server_binary(self) -> Path:
        return self.folder / "server" / "nzportable"

    @property
    def bind_library(self) -> Path:
        return self.folder / "server" / "libbindlocal.so"

    @property
    def data(self) -> dict:
        return self.manifest["data"]

    @property
    def content_hash(self) -> str:
        """
        The hash of the data itself (the tar inside the .gz), which stays the same when only the gzip around it differs.
        Releases from before it was in the manifest use the .gz file's
        """
        return self.data.get("tar_sha256") or self.data["sha256"]

    @property
    def data_key(self) -> str:
        return self.content_hash[:16]

    @property
    def maps(self) -> list[dict]:
        return self.data.get("maps", [])

    def page_info(self) -> dict:
        """What the lobby page needs to start this release's engine"""
        return {
            "version": self.version,
            "build": f"builds/{self.version}/",
            "data": {
                "url": f"data/{self.data['name']}",
                # The key the page keeps the data under in the browser (engine.js)
                "sha256": self.content_hash,
                "tar_size": self.data["tar_size"],
            },
        }


def match_release(versions: list[str], wanted: str) -> str | None:
    """
    The version `wanted` names: a whole version (with or without the tag's "v"), or the vril-engine commit it was built
    from, which is the version's last part. `versions` is newest first, and so is the pick when a commit was built twice
    """
    wanted = wanted.strip().lower().removeprefix("v")
    for version in versions:
        if version.lower() == wanted:
            return version
    if not re.fullmatch(r"[0-9a-f]{7,40}", wanted):
        return None
    for version in versions:
        commit = version.rpartition("-")[2].lower()
        if len(commit) >= 7 and (wanted.startswith(commit) or commit.startswith(wanted)):
            return version
    return None


def _check_file_entry(entry: t.Any, what: str) -> None:
    if not isinstance(entry, dict):
        raise InstallError(f"The manifest's {what} isn't an object.")
    name, sha, size = entry.get("name"), entry.get("sha256"), entry.get("size")
    if not isinstance(name, str) or not SAFE_NAME.match(name):
        raise InstallError(f"The manifest's {what} has a bad file name: {name!r}")
    if not isinstance(sha, str) or not re.fullmatch(r"[0-9a-f]{64}", sha):
        raise InstallError(f"The manifest's {what} has a bad sha256.")
    if not isinstance(size, int) or not 0 < size <= MAX_FILE:
        raise InstallError(f"The manifest's {what} has a bad size.")


def check_manifest(manifest: t.Any) -> dict:
    """Refuse a manifest this cog can't install. Returns it"""
    if not isinstance(manifest, dict):
        raise InstallError("manifest.json isn't a JSON object.")
    if manifest.get("format") != FORMAT:
        raise InstallError(
            f"This release uses manifest format {manifest.get('format')!r}; this cog reads format {FORMAT}. "
            "Update the cog, or point it at a matching release repository."
        )
    version = manifest.get("version")
    if not isinstance(version, str) or not SAFE_NAME.match(version):
        raise InstallError(f"The manifest has a bad version: {version!r}")
    client = manifest.get("client")
    if not isinstance(client, list) or {f.get("name") for f in client if isinstance(f, dict)} != {
        "nzportable.mjs",
        "nzportable.wasm",
    }:
        raise InstallError("The manifest's client must list nzportable.mjs and nzportable.wasm.")
    for entry in client:
        _check_file_entry(entry, "client file")
    _check_file_entry(manifest.get("server"), "server")
    data = manifest.get("data")
    _check_file_entry(data, "data")
    if not isinstance(data.get("tar_size"), int) or data["tar_size"] <= 0:
        raise InstallError("The manifest's data has no tar_size.")
    tar_sha256 = data.get("tar_sha256")
    if tar_sha256 is not None and not (isinstance(tar_sha256, str) and re.fullmatch(r"[0-9a-f]{64}", tar_sha256)):
        raise InstallError("The manifest's data has a bad tar_sha256.")
    maps = data.get("maps")
    if not isinstance(maps, list) or not maps:
        raise InstallError("The manifest lists no maps.")
    for m in maps:
        if not isinstance(m, dict) or not isinstance(m.get("name"), str) or not SAFE_NAME.match(m["name"]):
            raise InstallError(f"The manifest has a bad map: {m!r}")
    return manifest


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(CHUNK):
            digest.update(chunk)
    return digest.hexdigest()


def _verify(path: Path, entry: dict) -> None:
    if not path.is_file():
        raise InstallError(f"{entry['name']} is missing.")
    if path.stat().st_size != entry["size"] or _sha256(path) != entry["sha256"]:
        raise InstallError(f"{entry['name']} doesn't match the manifest's size and sha256.")


def _unpack(archive: Path, dest: Path) -> None:
    """
    Unpack a .tar.gz into dest, which must not exist yet. Only plain files and folders, all inside dest: an archive
    with links, devices or paths that climb out is refused
    """
    partial = dest.with_name(dest.name + ".partial")
    shutil.rmtree(partial, ignore_errors=True)
    partial.mkdir(parents=True)
    try:
        with tarfile.open(archive, "r:gz") as tar:
            for member in tar:
                path = PurePosixPath(member.name)
                if path.is_absolute() or ".." in path.parts:
                    raise InstallError(f"{archive.name} holds a path outside its folder: {member.name}")
                if not path.parts or path.parts == (".",):
                    continue
                target = partial.joinpath(*path.parts)
                if member.isdir():
                    target.mkdir(parents=True, exist_ok=True)
                elif member.isfile():
                    target.parent.mkdir(parents=True, exist_ok=True)
                    source = tar.extractfile(member)
                    assert source is not None
                    with source, target.open("wb") as out:
                        shutil.copyfileobj(source, out, CHUNK)
                    target.chmod(0o755 if member.mode & stat.S_IXUSR else 0o644)
                else:
                    raise InstallError(f"{archive.name} holds something that isn't a file: {member.name}")
        partial.rename(dest)
    except BaseException:
        shutil.rmtree(partial, ignore_errors=True)
        raise


class Builds:
    def __init__(self, root: Path, web: Path):
        self.root = root
        self.web = web
        self.releases = root / "releases"
        self.game = root / "game"
        self.staging = root / "staging"
        self.lock = asyncio.Lock()
        self.current: Release | None = None
        self.progress = ""

    # ---- what is installed

    def load(self, version: str | None) -> Release | None:
        if not version:
            return None
        folder = self.releases / version
        try:
            manifest = check_manifest(json.loads((folder / "manifest.json").read_text()))
        except (OSError, ValueError, InstallError) as e:
            log.warning("The installed NZ:P release %s can't be read: %s", version, e)
            return None
        release = Release(version, manifest, folder)
        if not release.server_binary.is_file() or not (self.game / release.data_key).is_dir():
            log.warning("The installed NZ:P release %s is incomplete", version)
            return None
        return release

    def get(self, version: str) -> Release | None:
        if self.current is not None and self.current.version == version:
            return self.current
        return self.load(version)

    def game_dir(self, release: Release) -> Path:
        return self.game / release.data_key

    def write_current(self) -> None:
        """web/current.json: the release the lobby starts by default, also outside Discord (the hub's preview)"""
        target = self.web / "current.json"
        if self.current is None:
            target.unlink(missing_ok=True)
            return
        info = self.current.page_info() | {"maps": self.current.maps}
        tmp = target.with_suffix(".tmp")
        tmp.write_text(json.dumps(info, separators=(",", ":")))
        tmp.replace(target)

    # ---- installing

    def _install_folder(self, src: Path) -> Release:
        """Install the release whose files and manifest.json are in src. Blocking: run it in a thread"""
        manifest = check_manifest(json.loads((src / "manifest.json").read_text()))
        version = manifest["version"]
        for entry in [*manifest["client"], manifest["server"], manifest["data"]]:
            self.progress = f"Checking {entry['name']}"
            _verify(src / entry["name"], entry)

        # The engine, for players
        builds = self.web / "builds" / version
        if not builds.is_dir():
            partial = builds.with_name(version + ".partial")
            shutil.rmtree(partial, ignore_errors=True)
            partial.mkdir(parents=True)
            for entry in manifest["client"]:
                shutil.copyfile(src / entry["name"], partial / entry["name"])
            partial.rename(builds)

        # The game data: packed for players, unpacked for co-op servers
        data = manifest["data"]
        packed = self.web / "data" / data["name"]
        if not packed.is_file() or packed.stat().st_size != data["size"]:
            self.progress = "Copying the game data"
            packed.parent.mkdir(parents=True, exist_ok=True)
            tmp = packed.with_name(packed.name + ".partial")
            shutil.copyfile(src / data["name"], tmp)
            tmp.replace(packed)
        unpacked = self.game / (data.get("tar_sha256") or data["sha256"])[:16]
        if not unpacked.is_dir():
            self.progress = "Unpacking the game data for co-op servers"
            self.game.mkdir(parents=True, exist_ok=True)
            _unpack(src / data["name"], unpacked)

        # The co-op server, and the manifest last: a release folder with a manifest is a complete one
        folder = self.releases / version
        server = folder / "server"
        if not server.is_dir():
            self.progress = "Unpacking the co-op server"
            folder.mkdir(parents=True, exist_ok=True)
            _unpack(src / manifest["server"]["name"], server)
        if not (server / "nzportable").is_file() or not (server / "libbindlocal.so").is_file():
            shutil.rmtree(server, ignore_errors=True)
            raise InstallError("The server archive has no nzportable and libbindlocal.so.")
        (server / "nzportable").chmod(0o755)
        (folder / "manifest.json").write_text(json.dumps(manifest, indent=1))
        return Release(version, manifest, folder)

    async def install_folder(self, src: Path) -> Release:
        async with self.lock:
            try:
                return await asyncio.to_thread(self._install_folder, src)
            except OSError as e:
                raise InstallError(f"Couldn't install: {e}") from e
            finally:
                self.progress = ""

    async def _download(self, session: aiohttp.ClientSession, url: str, dest: Path, entry: dict | None) -> None:
        limit = entry["size"] if entry else MAX_MANIFEST
        digest = hashlib.sha256()
        got = 0
        tmp = dest.with_name(dest.name + ".partial")
        async with session.get(url, headers={"Accept": "application/octet-stream"}) as resp:
            if resp.status != 200:
                raise InstallError(f"Downloading {dest.name} failed: HTTP {resp.status}.")
            with tmp.open("wb") as out:
                async for chunk in resp.content.iter_chunked(CHUNK):
                    got += len(chunk)
                    if got > limit:
                        raise InstallError(f"{dest.name} is bigger than the manifest says.")
                    digest.update(chunk)
                    await asyncio.to_thread(out.write, chunk)
                    if entry:
                        self.progress = f"Downloading {dest.name}: {got * 100 // limit}%"
        if entry and (got != entry["size"] or digest.hexdigest() != entry["sha256"]):
            tmp.unlink(missing_ok=True)
            raise InstallError(f"{dest.name} doesn't match the manifest's sha256: the download was damaged.")
        tmp.replace(dest)

    async def latest(self, session: aiohttp.ClientSession, repo: str) -> tuple[dict, dict[str, str]]:
        """The newest release's manifest, and its assets' download addresses by name"""
        url = f"https://api.github.com/repos/{repo}/releases/latest"
        async with session.get(url, headers={"Accept": "application/vnd.github+json"}) as resp:
            if resp.status == 404:
                raise InstallError(f"{repo} has no published release (or isn't a public repository).")
            if resp.status != 200:
                raise InstallError(f"GitHub answered HTTP {resp.status} for {repo}'s latest release.")
            release = await resp.json()
        return await self._manifest(session, release)

    async def _list(self, session: aiohttp.ClientSession, repo: str) -> dict[str, dict]:
        """The published releases by version, newest first, as GitHub describes them"""
        url = f"https://api.github.com/repos/{repo}/releases?per_page={LISTED}"
        async with session.get(url, headers={"Accept": "application/vnd.github+json"}) as resp:
            if resp.status != 200:
                raise InstallError(f"GitHub answered HTTP {resp.status} for {repo}'s releases.")
            releases = await resp.json()
        return {r["tag_name"].removeprefix("v"): r for r in releases if not r.get("draft")}

    async def list_github(self, repo: str) -> list[tuple[str, str]]:
        """The releases of `repo` that can be installed, newest first: (version, the day it was published)"""
        async with self._session() as session:
            releases = await self._list(session, repo)
        return [(version, (r.get("published_at") or "")[:10]) for version, r in releases.items()]

    async def _manifest(self, session: aiohttp.ClientSession, release: dict) -> tuple[dict, dict[str, str]]:
        """A GitHub release's manifest, and its assets' download addresses by name"""
        assets = {a["name"]: a["browser_download_url"] for a in release.get("assets", []) if "name" in a}
        if "manifest.json" not in assets:
            raise InstallError(f"The release {release.get('tag_name')} has no manifest.json.")
        async with session.get(assets["manifest.json"]) as resp:
            if resp.status != 200:
                raise InstallError(f"Downloading manifest.json failed: HTTP {resp.status}.")
            # Not content.read(n): that returns what has arrived so far, which can be part of the file
            raw = bytearray()
            async for chunk in resp.content.iter_chunked(CHUNK):
                raw += chunk
                if len(raw) > MAX_MANIFEST:
                    raise InstallError("manifest.json is too big.")
        try:
            manifest = check_manifest(json.loads(raw))
        except ValueError as e:
            raise InstallError(f"manifest.json isn't valid JSON: {e}") from e
        return manifest, assets

    @staticmethod
    def _session() -> aiohttp.ClientSession:
        timeout = aiohttp.ClientTimeout(total=None, sock_connect=30, sock_read=120)
        return aiohttp.ClientSession(timeout=timeout, headers={"User-Agent": USER_AGENT})

    def _on_disk(self, version: str) -> Release | None:
        """A release that is still installed in full, with what players download"""
        if not SAFE_NAME.match(version) or not (self.releases / version).is_dir():
            return None
        release = self.get(version)
        if release is None or not (self.web / "data" / release.data["name"]).is_file():
            return None
        return release if (self.web / "builds" / version).is_dir() else None

    async def _install_assets(self, session: aiohttp.ClientSession, manifest: dict, assets: dict[str, str]) -> Release:
        """Download a release's files and install them"""
        staging = self.staging / manifest["version"]
        staging.mkdir(parents=True, exist_ok=True)
        try:
            (staging / "manifest.json").write_text(json.dumps(manifest))
            have_data = (self.web / "data" / manifest["data"]["name"]).is_file()
            for entry in [*manifest["client"], manifest["server"], manifest["data"]]:
                name = entry["name"]
                if name not in assets:
                    raise InstallError(f"The release has no {name}, which its manifest lists.")
                if entry is manifest["data"] and have_data:
                    # Same data as an installed release (it is named by its hash): no need for 70 MB again
                    if not (staging / name).exists():
                        try:
                            os.link(self.web / "data" / name, staging / name)
                        except OSError:
                            await asyncio.to_thread(shutil.copyfile, self.web / "data" / name, staging / name)
                    continue
                await self._download(session, assets[name], staging / name, entry)
            return await self.install_folder(staging)
        finally:
            self.progress = ""
            shutil.rmtree(staging, ignore_errors=True)

    async def install_version(self, repo: str, wanted: str) -> Release:
        """Install the release of `repo` that `wanted` names (see match_release), or reuse it if it's still on disk"""
        # A whole version that is still here needs no network: the way back works while GitHub doesn't
        if release := await asyncio.to_thread(self._on_disk, wanted.strip().removeprefix("v")):
            return release
        async with self._session() as session:
            releases = await self._list(session, repo)
            version = match_release(list(releases), wanted)
            if version is None:
                raise InstallError(f"{repo} has no release for {wanted!r}. Only commits that have a release work.")
            if release := await asyncio.to_thread(self._on_disk, version):
                return release
            manifest, assets = await self._manifest(session, releases[version])
            return await self._install_assets(session, manifest, assets)

    async def install_github(self, repo: str, force: bool = False) -> tuple[Release | None, str]:
        """
        Install the newest release of `repo` unless it is installed already (or `force`). Returns the release, or
        None when there was nothing to do, and a line for the bot owner
        """
        async with self._session() as session:
            manifest, assets = await self.latest(session, repo)
            version = manifest["version"]
            if not force and self.current is not None and self.current.version == version:
                return None, f"Already on the newest release, {version}."
            release = await self._install_assets(session, manifest, assets)
        return release, f"Installed {version}."

    # ---- tidying

    def prune(self, keep: set[str]) -> None:
        """Remove releases other than `keep`, and the engines and data only they used. Blocking"""
        kept = [r for r in (self.get(v) for v in keep) if r is not None]
        data_names = {r.data["name"] for r in kept}
        data_keys = {r.data_key for r in kept}
        for folder, wanted in (
            (self.releases, keep),
            (self.web / "builds", keep),
            (self.web / "data", data_names),
            (self.game, data_keys),
        ):
            if not folder.is_dir():
                continue
            for child in folder.iterdir():
                if child.name not in wanted:
                    log.info("Removing the old NZ:P files %s", child)
                    if child.is_dir():
                        shutil.rmtree(child, ignore_errors=True)
                    else:
                        child.unlink(missing_ok=True)
        shutil.rmtree(self.staging, ignore_errors=True)
