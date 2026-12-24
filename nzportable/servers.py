"""
Runs the co-op servers: one NZ:P dedicated server per room (a voice channel's Activity window), started when someone
there hosts a game, and stopped once nobody has been connected to it for a while.

Each server listens on 127.0.0.1 only (libbindlocal.so, see port/server/bindlocal.c), on a port from the bot owner's
range. Players never reach it directly: their traffic comes through the cog's WebSocket bridge (bridge.py).

A server gets a folder of its own under runs/<port>/ for what it writes (config.cfg, its log). Its game files are
links into the shared unpacked game data, so a server costs no copy of the 110 MB of data.
"""

from __future__ import annotations

import asyncio
import contextlib
import logging
import os
import shutil
import signal
import socket
import time
from dataclasses import dataclass, field
from pathlib import Path

from .bridge import GAME_OVER
from .builds import Release
from .netquake import ServerInfo, query
from .stalls import StallWatch

log = logging.getLogger("red.nzportable.servers")

MAX_PLAYERS = 4
# Squad bots the host can add (sv_botcount). They take none of the MAX_PLAYERS places: the engine keeps 8 client slots
# and gives bots the ones past the players' (SV_AddBot). A 5th bot would take a player's slot, where the player query
# (netquake.py) crashes the server: a bot has no connection to read
MAX_BOTS = 3
GAMEMODES = ["Classic", "Grief", "Gun Game", "Hardcore", "Wild West", "Sticks & Stones", "Fever"]
# sv_difficulty's values, in the engine's own order
DIFFICULTIES = {0: "Normal", 1: "Easy", 2: "Hard", 3: "Nightmare"}
# How long a server may take to load its map and answer
START_TIMEOUT = 60.0
# A player whose browser closed without saying goodbye is dropped after this many seconds. A hidden tab still sends
# (pre.js keeps it ticking), so only a player who is really gone runs into it. Upstream's default is 300
MESSAGE_TIMEOUT = 20
TICK = 5.0
QUERY_EVERY = 10.0


class ServerError(Exception):
    """Something to show the player"""


@dataclass(eq=False)
class CoopServer:
    room_id: str
    guild_id: int | None
    channel_id: int | None
    port: int
    release: Release
    map: str
    gamemode: int
    difficulty: int
    bots: int
    host_id: int
    host_name: str
    process: asyncio.subprocess.Process
    folder: Path
    started: float = field(default_factory=time.monotonic)
    ready: bool = False
    info: ServerInfo | None = None
    # Set when the server stops, which ends every player's bridge to it
    closed: asyncio.Event = field(default_factory=asyncio.Event)
    relays: set = field(default_factory=set)
    # Waits for the process to exit (_watch_exit)
    watcher: asyncio.Task | None = None
    idle_since: float | None = field(default_factory=time.monotonic)
    last_query: float = 0.0

    @property
    def running(self) -> bool:
        return self.ready and not self.closed.is_set()

    def view(self, titles: dict[str, str]) -> dict:
        """The server as the lobby page shows it"""
        info = self.info
        return {
            "state": "running" if self.ready else "starting",
            "map": self.map,
            "title": titles.get(self.map, self.map),
            "gamemode": GAMEMODES[self.gamemode],
            "difficulty": DIFFICULTIES[self.difficulty],
            "players": info.players if info else len(self.relays),
            "max": MAX_PLAYERS,
            "bots": self.bots,
            "names": info.names if info else [],
            "host": self.host_name,
            "host_id": str(self.host_id),
            "version": self.release.version,
        }


def _port_free(port: int) -> bool:
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
        try:
            s.bind(("127.0.0.1", port))
        except OSError:
            return False
    return True


def _prepare_folder(folder: Path, game: Path) -> None:
    """runs/<port>/nzp: links to every top-level entry of the game data, plus room for the server's own files"""
    shutil.rmtree(folder, ignore_errors=True)
    nzp = folder / "nzp"
    nzp.mkdir(parents=True)
    for entry in (game / "nzp").iterdir():
        (nzp / entry.name).symlink_to(entry)


def _tail(path: Path, lines: int = 6) -> str:
    try:
        return "\n".join(path.read_text(errors="replace").splitlines()[-lines:])
    except OSError:
        return ""


class Servers:
    def __init__(self, root: Path):
        self.runs = root / "runs"
        self.pidfile = root / "servers.pid"
        self.by_room: dict[str, CoopServer] = {}
        self.starting: dict[str, asyncio.Task] = {}
        self.port_base = 27600
        self.port_count = 100
        self.max_servers = 4
        self.guild_limit = 2
        self.idle_timeout = 120.0
        self.task: asyncio.Task | None = None
        self.stalls = StallWatch()

    def start_monitor(self) -> None:
        self.kill_orphans()
        self.task = asyncio.create_task(self.monitor())

    def kill_orphans(self) -> None:
        """Stop servers a previous run of the cog left behind (the bot crashed or was killed)"""
        try:
            pids = [int(p) for p in self.pidfile.read_text().split()]
        except (OSError, ValueError):
            return
        for pid in pids:
            try:
                exe = Path(os.readlink(f"/proc/{pid}/exe"))
            except OSError:
                continue
            # Only our own servers: a recycled pid can belong to anything
            if exe.name == "nzportable" and str(exe).startswith(str(self.runs.parent)):
                log.info("Stopping NZ:P server %s left from before", pid)
                with contextlib.suppress(OSError):
                    os.kill(pid, signal.SIGKILL)
        self.pidfile.unlink(missing_ok=True)

    def _save_pids(self) -> None:
        pids = [str(s.process.pid) for s in self.by_room.values()]
        with contextlib.suppress(OSError):
            self.pidfile.write_text(" ".join(pids))

    def in_use(self) -> set[str]:
        return {s.release.version for s in self.by_room.values()}

    def find_channel(self, guild_id: int, channel_id: int) -> CoopServer | None:
        for server in self.by_room.values():
            if server.guild_id == guild_id and server.channel_id == channel_id and not server.closed.is_set():
                return server
        return None

    def _pick_port(self) -> int:
        used = {s.port for s in self.by_room.values()}
        for port in range(self.port_base, self.port_base + self.port_count):
            if port not in used and _port_free(port):
                return port
        raise ServerError("No free port for another co-op server. Ask the bot owner to widen the port range.")

    async def host(
        self,
        *,
        room_id: str,
        guild_id: int | None,
        channel_id: int | None,
        release: Release,
        game_dir: Path,
        map_name: str,
        gamemode: int,
        difficulty: int,
        bots: int,
        host_id: int,
        host_name: str,
    ) -> CoopServer:
        """The room's server: the one already running, or a new one once it has loaded its map"""
        existing = self.by_room.get(room_id)
        if existing is not None and not existing.closed.is_set():
            if not existing.ready and room_id in self.starting:
                await asyncio.shield(self.starting[room_id])
            return existing
        if room_id in self.starting:
            return await asyncio.shield(self.starting[room_id])
        live = [s for s in self.by_room.values() if not s.closed.is_set()]
        if len(live) >= self.max_servers:
            raise ServerError("Every co-op server this bot can run is in use. Try again later, or play solo.")
        if guild_id is not None and sum(1 for s in live if s.guild_id == guild_id) >= self.guild_limit:
            raise ServerError(f"This server already has {self.guild_limit} co-op games running. Join one of those.")
        task = asyncio.create_task(
            self._start(
                room_id,
                guild_id,
                channel_id,
                release,
                game_dir,
                map_name,
                gamemode,
                difficulty,
                bots,
                host_id,
                host_name,
            )
        )
        self.starting[room_id] = task

        def done(_: asyncio.Task) -> None:
            if self.starting.get(room_id) is task:
                del self.starting[room_id]
            if not task.cancelled():
                task.exception()  # retrieved, so nobody waiting is no "never retrieved" warning

        task.add_done_callback(done)
        # Shielded: a player who gives up waiting doesn't stop the start for the others in the room
        return await asyncio.shield(task)

    async def _start(
        self,
        room_id: str,
        guild_id: int | None,
        channel_id: int | None,
        release: Release,
        game_dir: Path,
        map_name: str,
        gamemode: int,
        difficulty: int,
        bots: int,
        host_id: int,
        host_name: str,
    ) -> CoopServer:
        try:
            port = self._pick_port()
            folder = self.runs / str(port)
            await asyncio.to_thread(_prepare_folder, folder, game_dir)
            env = {
                "PATH": os.environ.get("PATH", "/usr/bin:/bin"),
                "HOME": str(folder),
                "LD_PRELOAD": str(release.bind_library),
                "SDL_VIDEODRIVER": "dummy",
                "SDL_AUDIODRIVER": "dummy",
            }
            args = [
                str(release.server_binary),
                # Relative to cwd (the run folder): the engine's paths hold at most 128 characters (MAX_OSPATH),
                # and Red's data folder alone can take most of that
                "-basedir", ".",
                "-dedicated", str(MAX_PLAYERS),
                "-renderer", "headless",
                "-port", str(port),
                "+net_messagetimeout", str(MESSAGE_TIMEOUT),
                # Quit when the game is over, instead of starting it again (patch 0005): the players go back to
                # the lobby, and the room can host a new game
                "+sv_gameover_quit", "1",
                "+sv_gamemode", str(gamemode),
                "+sv_difficulty", str(difficulty),
                # They join 3 seconds after the first player spawns (QuakeC's Bot_AddStartingSquad)
                "+sv_botcount", str(bots),
                "+map", map_name,
            ]  # fmt: skip
            logfile = (folder / "server.log").open("wb")
            try:
                process = await asyncio.create_subprocess_exec(
                    *args,
                    cwd=folder,
                    env=env,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=logfile,
                    stderr=asyncio.subprocess.STDOUT,
                )
            finally:
                logfile.close()
        except OSError as e:
            log.error("Couldn't start an NZ:P co-op server", exc_info=e)
            raise ServerError("The co-op server couldn't start. The bot owner can find why in the bot's log.") from e

        server = CoopServer(
            room_id=room_id,
            guild_id=guild_id,
            channel_id=channel_id,
            port=port,
            release=release,
            map=map_name,
            gamemode=gamemode,
            difficulty=difficulty,
            bots=bots,
            host_id=host_id,
            host_name=host_name,
            process=process,
            folder=folder,
        )
        self.by_room[room_id] = server
        self._save_pids()
        server.watcher = asyncio.create_task(self._watch_exit(server))
        self.stalls.start()
        log.info("Starting NZ:P co-op server on port %s: %s for room %s", port, map_name, room_id)

        deadline = time.monotonic() + START_TIMEOUT
        while time.monotonic() < deadline and process.returncode is None:
            info = await query(port, timeout=0.5)
            if info is not None:
                server.info = info
                server.ready = True
                server.last_query = time.monotonic()
                return server
            await asyncio.sleep(0.5)
        why = "stopped" if process.returncode is not None else "didn't answer in time"
        log.error("NZ:P co-op server on port %s %s. Its log ends with:\n%s", port, why, _tail(folder / "server.log"))
        await self.stop(server)
        raise ServerError("The co-op server didn't start. The bot owner can find why in the bot's log.")

    async def _watch_exit(self, server: CoopServer) -> None:
        """Stops a server's room as soon as its process exits: at once, so its players don't wait for the monitor"""
        returncode = await server.process.wait()
        # Stopped on purpose, or still starting, where _start reports it
        if server.closed.is_set() or not server.ready:
            return
        if returncode == 0:
            # sv_gameover_quit: everyone lost, so the players go back to the lobby
            log.info("NZ:P co-op server on port %s ended its game", server.port)
            for relay in server.relays:
                relay.close_code = GAME_OVER
        else:
            log.warning(
                "NZ:P co-op server on port %s exited (%s). Its log ends with:\n%s",
                server.port,
                returncode,
                _tail(server.folder / "server.log"),
            )
        await self.stop(server)

    async def stop(self, server: CoopServer) -> None:
        server.closed.set()
        if self.by_room.get(server.room_id) is server:
            del self.by_room[server.room_id]
            self._save_pids()
            if not self.by_room:
                self.stalls.stop()
        process = server.process
        if process.returncode is None:
            with contextlib.suppress(ProcessLookupError):
                process.terminate()
            try:
                await asyncio.wait_for(process.wait(), 5)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    process.kill()
                await process.wait()
        log.info("NZ:P co-op server on port %s stopped (exit %s)", server.port, process.returncode)

    async def stop_all(self) -> None:
        if self.task is not None:
            self.task.cancel()
        for task in self.starting.values():
            task.cancel()
        await asyncio.gather(*(self.stop(s) for s in list(self.by_room.values())), return_exceptions=True)
        self.stalls.stop()
        self.pidfile.unlink(missing_ok=True)

    async def monitor(self) -> None:
        while True:
            await asyncio.sleep(TICK)
            now = time.monotonic()
            for server in list(self.by_room.values()):
                try:
                    if not server.ready or server.process.returncode is not None:
                        continue
                    if server.relays:
                        server.idle_since = None
                    elif server.idle_since is None:
                        server.idle_since = now
                    elif now - server.idle_since > self.idle_timeout:
                        log.info("NZ:P co-op server on port %s has had no players for a while", server.port)
                        await self.stop(server)
                        continue
                    if now - server.last_query >= QUERY_EVERY:
                        server.last_query = now
                        info = await query(server.port)
                        if info is not None:
                            server.info = info
                except Exception as e:  # one server's trouble mustn't stop the others' upkeep
                    log.error("Looking after NZ:P co-op server on port %s failed", server.port, exc_info=e)
