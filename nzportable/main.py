"""
Nazi Zombies: Portable as an ActivityHub game.

Solo play runs entirely in the player's browser. Co-op runs one NZ:P dedicated server per room (everyone in the same
voice channel's Activity), which this cog starts on demand. Players reach it through the bridge (bridge.py): a
WebSocket that carries the engine's UDP traffic, opened with a one-time ticket from the "join" action, since a
browser WebSocket can't carry the hub's login.

The engine, game data and server come from a GitHub release built by this project's pipeline. The cog checks for a
new one every few hours and installs it; games already running keep their own version until they end.
"""

from __future__ import annotations

import asyncio
import hashlib
import logging
import re
import secrets
import time
from pathlib import Path

import aiohttp
import discord
from aiohttp import web
from redbot.core import Config, commands
from redbot.core.bot import Red
from redbot.core.data_manager import cog_data_path
from redbot.core.utils.chat_formatting import box

from .bridge import LEFT_VOICE, Relay, first_text
from .builds import Builds, InstallError
from .servers import DIFFICULTIES, GAMEMODES, MAX_BOTS, MAX_PLAYERS, CoopServer, ServerError, Servers

log = logging.getLogger("red.nzportable")

KEY = "nzportable"
NAME = "Nazi Zombies: Portable"
DEFAULT_REPO = "codzombies/nzp-activity"
TICKET_LIFETIME = 60.0
INVITE_LIFETIME = 15 * 60.0
INVITE_COOLDOWN = 30.0
MAX_INVITES = 200
REPO_PATTERN = re.compile(r"^[A-Za-z0-9-]+/[A-Za-z0-9._-]+$")


def _player_name(ctx) -> str:
    """The name the player gets in the game: their server name, in characters the engine's font has"""
    name = getattr(ctx.author, "display_name", None) or ctx.author.name
    name = re.sub(r"[^A-Za-z0-9 _.\-!?]", "", name).strip()
    return name[:15] or "Player"


class JoinView(discord.ui.View):
    """The Join button on invites posted in text channels. Works after restarts, for invites still running"""

    def __init__(self, cog: NZPortable, voice_url: str | None = None):
        super().__init__(timeout=None)
        self.cog = cog
        if voice_url:
            self.add_item(discord.ui.Button(label="Go to the voice channel", url=voice_url, emoji="\N{SPEAKER}"))

    @discord.ui.button(label="Join game", style=discord.ButtonStyle.success, custom_id="nzportable:join")
    async def join(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.press_join(interaction)


class PlayView(discord.ui.View):
    def __init__(self, cog: NZPortable):
        super().__init__(timeout=None)
        self.cog = cog

    @discord.ui.button(label="Play NZ:P", style=discord.ButtonStyle.primary, custom_id="nzportable:play")
    async def play(self, interaction: discord.Interaction, button: discord.ui.Button):
        await self.cog.launch(interaction)


class NZPortable(commands.Cog):
    """Nazi Zombies: Portable in a Discord Activity, solo or in co-op with your voice channel"""

    __version__ = "1.0.0"

    def __init__(self, bot: Red):
        self.bot = bot
        self.config = Config.get_conf(self, identifier=2611290427, force_registration=True)
        self.config.register_global(
            repo=DEFAULT_REPO,
            installed=None,
            previous=None,
            auto_update=True,
            check_hours=6,
            max_servers=4,
            guild_limit=2,
            port_base=27600,
            port_count=100,
            idle_minutes=2,
        )
        self.root = cog_data_path(self)
        self.web = self.root / "web"
        self.builds = Builds(self.root, self.web)
        self.servers = Servers(self.root)
        # One-time bridge tickets: ticket -> (player id, room, expiry, whether they join from the game's own room)
        self.tickets: dict[str, tuple[int, str, float, bool]] = {}
        self.relays: dict[str, Relay] = {}
        # Invites posted in text channels, by message id -> room. And players who pressed Join: id -> (room, expiry)
        self.invites: dict[int, str] = {}
        self.pending: dict[int, tuple[str, float]] = {}
        self.invited_at: dict[int, float] = {}
        self.update_task: asyncio.Task | None = None
        # One change of release at a time: an update that was already running mustn't undo the owner's pick
        self.update_lock = asyncio.Lock()
        self.join_view = JoinView(self)
        self.play_view = PlayView(self)

    # ---- setup

    async def cog_load(self) -> None:
        await asyncio.to_thread(self._sync_web)
        settings = await self.config.all()
        self._apply(settings)
        self.builds.current = await asyncio.to_thread(self.builds.load, settings["installed"])
        await asyncio.to_thread(self.builds.write_current)
        self.servers.start_monitor()
        self.bot.add_view(self.join_view)
        self.bot.add_view(self.play_view)
        self.update_task = asyncio.create_task(self._update_loop())

    async def cog_unload(self) -> None:
        if self.update_task is not None:
            self.update_task.cancel()
        self.join_view.stop()
        self.play_view.stop()
        await self.servers.stop_all()
        for relay in list(self.relays.values()):
            await relay.ws.close(code=1001, message=b"The game was unloaded")

    def _apply(self, settings: dict) -> None:
        self.servers.max_servers = settings["max_servers"]
        self.servers.guild_limit = settings["guild_limit"]
        self.servers.port_base = settings["port_base"]
        self.servers.port_count = settings["port_count"]
        self.servers.idle_timeout = settings["idle_minutes"] * 60.0

    def _sync_web(self) -> None:
        """Copy the lobby page from the cog's package into web/, beside the installed engine builds and data"""
        source = Path(__file__).parent / "web"
        self.web.mkdir(parents=True, exist_ok=True)
        for file in source.iterdir():
            if not file.is_file() or file.name.startswith("."):
                continue
            target = self.web / file.name
            data = file.read_bytes()
            # Only on a change: the hub fingerprints web/ by file times, so an untouched file keeps players' caches
            if not target.is_file() or hashlib.sha256(target.read_bytes()).digest() != hashlib.sha256(data).digest():
                target.write_bytes(data)

    async def red_delete_data_for_user(self, **kwargs) -> None:
        # Nothing per user is stored: tickets and invites live in memory for minutes
        return

    # ---- the hub

    async def activityhub_game(self) -> dict:
        return {
            "key": KEY,
            "name": NAME,
            "description": "Survive the undead, solo or with your voice channel",
            "web_dir": self.web,
            "icon": "icon.png",
            "thumbnail": "thumb.png",
            "actions": {"status": self.a_status, "host": self.a_host, "join": self.a_join, "stop": self.a_stop},
            "routes": {"GET net": self.r_net, "POST handshake": self.r_handshake},
            "opens_in": "server",
            "platforms": ["desktop"],
            "hub_buttons": ["back", "people"],
            "requires": "0.19.0",
        }

    def _titles(self, release=None) -> dict[str, str]:
        release = release or self.builds.current
        return {m["name"]: m.get("title") or m["name"] for m in release.maps} if release else {}

    def _invite_target(self, ctx) -> CoopServer | None:
        """The game a player pressed Join on in a text channel, if it is still running in their server"""
        entry = self.pending.get(ctx.author.id)
        if entry is None:
            return None
        room, expires = entry
        server = self.servers.by_room.get(room)
        if time.monotonic() > expires or server is None or server.closed.is_set() or server.guild_id != ctx.guild_id:
            self.pending.pop(ctx.author.id, None)
            return None
        return server

    def _server_for(self, ctx, target: str) -> CoopServer | None:
        if target == "invite":
            return self._invite_target(ctx)
        server = self.servers.by_room.get(ctx.room_id)
        return server if server is not None and not server.closed.is_set() else None

    async def a_status(self, ctx, data: dict) -> dict:
        release = self.builds.current
        if release is None:
            return {"error": "NZ:P isn't installed yet. The bot owner can install it with [p]nzpset update."}
        room = self._server_for(ctx, "room")
        invite = self._invite_target(ctx)
        if invite is room:
            invite = None
        titles = self._titles()
        return {
            **release.page_info(),
            "maps": release.maps,
            "gamemodes": GAMEMODES,
            "difficulties": [{"value": k, "name": v} for k, v in DIFFICULTIES.items()],
            "max_bots": MAX_BOTS,
            "room": room.view(self._titles(room.release)) if room else None,
            "invite": invite.view(self._titles(invite.release)) | {"id": invite.room_id} if invite else None,
            "name": _player_name(ctx),
            "titles": titles,
        }

    async def a_host(self, ctx, data: dict) -> dict:
        release = self.builds.current
        if release is None:
            return {"error": "NZ:P isn't installed yet."}
        map_name = data.get("map")
        if map_name not in self._titles():
            return {"error": "Pick one of the maps in the list."}
        gamemode, difficulty = data.get("gamemode", 0), data.get("difficulty", 0)
        if not isinstance(gamemode, int) or not 0 <= gamemode < len(GAMEMODES):
            return {"error": "Pick one of the game modes in the list."}
        if not isinstance(difficulty, int) or difficulty not in DIFFICULTIES:
            return {"error": "Pick one of the difficulties in the list."}
        bots = data.get("bots", 0)
        if not isinstance(bots, int) or not 0 <= bots <= MAX_BOTS:
            return {"error": f"Pick 0 to {MAX_BOTS} bots."}
        try:
            server = await self.servers.host(
                room_id=ctx.room_id,
                guild_id=ctx.guild_id,
                channel_id=ctx.channel_id,
                release=release,
                game_dir=self.builds.game_dir(release),
                map_name=map_name,
                gamemode=gamemode,
                difficulty=difficulty,
                bots=bots,
                host_id=ctx.author.id,
                host_name=_player_name(ctx),
            )
        except ServerError as e:
            return {"error": str(e)}
        return {"room": server.view(self._titles(server.release))}

    async def a_join(self, ctx, data: dict) -> dict:
        target = "invite" if data.get("target") == "invite" else "room"
        server = self._server_for(ctx, target)
        if server is None or not server.running:
            return {"error": "That game has ended. Host a new one, or play solo."}
        info = server.info
        if info is not None and info.players >= MAX_PLAYERS and len(server.relays) >= MAX_PLAYERS:
            return {"error": "That game is full."}
        now = time.monotonic()
        for ticket, (_, _, expires, _) in list(self.tickets.items()):
            if expires < now:
                del self.tickets[ticket]
        ticket = secrets.token_urlsafe(24)
        self.tickets[ticket] = (ctx.author.id, server.room_id, now + TICKET_LIFETIME, target == "room")
        if target == "invite":
            self.pending.pop(ctx.author.id, None)
        return {**server.release.page_info(), "ticket": ticket, "port": server.port, "name": _player_name(ctx)}

    async def a_stop(self, ctx, data: dict) -> dict:
        """End the room's game: for its host, or a mod, so a room can start over with another map"""
        server = self._server_for(ctx, "room")
        if server is None:
            return {}
        if ctx.author.id != server.host_id and not await ctx.is_mod():
            return {"error": f"Only {server.host_name} (who hosted it) or a mod can end this game."}
        await self.servers.stop(server)
        return {}

    async def r_net(self, ctx, request: web.Request) -> web.StreamResponse:
        """The co-op bridge's WebSocket. The page's first message is its ticket from the join action"""
        ws = web.WebSocketResponse(max_msg_size=64 * 1024, heartbeat=20)
        await ws.prepare(request)
        ticket = await first_text(ws)
        entry = self.tickets.pop(ticket, None) if ticket else None
        server = self.servers.by_room.get(entry[1]) if entry else None
        if entry is None or entry[2] < time.monotonic() or server is None or not server.running:
            await ws.send_str("That game has ended, or the link to it expired. Try again.")
            await ws.close(code=4100)
            return ws
        relay = Relay(ws, server.port, user_id=entry[0], from_room=entry[3])
        self.relays[relay.id] = relay
        server.relays.add(relay)
        try:
            await ws.send_str(f"ok {relay.id}")
            await relay.run(stop=server.closed)
        finally:
            server.relays.discard(relay)
            self.relays.pop(relay.id, None)
            if not server.relays:
                server.idle_since = time.monotonic()
        return ws

    async def r_handshake(self, ctx, request: web.Request) -> web.StreamResponse:
        """A connect request, sent synchronously by the page (see bridge.py). The relay id proves who sends it"""
        relay = self.relays.get(request.query.get("relay", ""))
        if relay is None:
            raise web.HTTPNotFound()
        try:
            number, port = int(request.query["socket"]), int(request.query["port"])
        except (KeyError, ValueError):
            raise web.HTTPBadRequest() from None
        if not 0 < number < 256:
            raise web.HTTPBadRequest()
        reply = await relay.handshake(number, port, await request.read())
        if reply is None:
            return web.Response(status=504)
        return web.Response(body=reply, content_type="application/octet-stream")

    # ---- Discord

    @commands.Cog.listener()
    async def on_voice_state_update(
        self, member: discord.Member, before: discord.VoiceState, after: discord.VoiceState
    ) -> None:
        """
        Someone who leaves a voice channel leaves its co-op game too. Discord can keep their Activity running after
        they left, and the page keeps a hidden game going (pre.js), so the game would keep them as a player who
        never moves. Players who came in through an invite from another channel aren't in the voice channel anyway
        """
        left = before.channel
        if left is None or (after.channel is not None and after.channel.id == left.id):
            return
        server = self.servers.find_channel(member.guild.id, left.id)
        if server is None:
            return
        relays = [r for r in server.relays if r.user_id == member.id and r.from_room]
        for relay in relays:
            relay.end(LEFT_VOICE)
        if relays:
            log.info("Took %s out of the co-op game on port %s: they left its voice channel", member.id, server.port)

    async def launch(self, interaction: discord.Interaction) -> bool:
        hub = self.bot.get_cog("ActivityHub")
        if hub is None:
            await interaction.response.send_message(f"{NAME} needs the ActivityHub cog.", ephemeral=True)
            return False
        return await hub.launch(interaction, KEY)

    async def press_join(self, interaction: discord.Interaction) -> None:
        room = self.invites.get(interaction.message.id) if interaction.message else None
        server = self.servers.by_room.get(room) if room else None
        if server is None or server.closed.is_set():
            await interaction.response.send_message("That game has ended.", ephemeral=True)
            return
        if server.guild_id != interaction.guild_id:
            await interaction.response.send_message("That game is in another server.", ephemeral=True)
            return
        # The Activity opens in this text channel, a room of its own: the lobby offers this game from the record
        self.pending[interaction.user.id] = (server.room_id, time.monotonic() + INVITE_LIFETIME)
        await self.launch(interaction)

    @commands.hybrid_group(name="nzp", fallback="play")
    @commands.guild_only()
    async def nzp(self, ctx: commands.Context):
        """Play Nazi Zombies: Portable in the Activity"""
        if ctx.interaction is not None:
            await self.launch(ctx.interaction)
        else:
            await ctx.send(f"Press to play {NAME}:", view=self.play_view)

    @nzp.command(name="invite")
    @commands.guild_only()
    @commands.bot_has_permissions(embed_links=True)
    async def nzp_invite(self, ctx: commands.Context, *, message: str | None = None):
        """Invite this channel to your NZ:P game

        Run it in a text channel while you're in a voice channel. When your voice channel has a co-op game going,
        people can jump straight in with the Join button.
        """
        voice = ctx.author.voice.channel if isinstance(ctx.author, discord.Member) and ctx.author.voice else None
        server = self.servers.find_channel(ctx.guild.id, voice.id) if voice else None
        if server is None:
            for candidate in self.servers.by_room.values():
                if candidate.host_id == ctx.author.id and candidate.guild_id == ctx.guild.id and candidate.running:
                    server = candidate
                    break
        if voice is None and server is None:
            await ctx.send("Join a voice channel first, then open NZ:P there and invite people.", ephemeral=True)
            return
        last = self.invited_at.get(ctx.author.id, 0.0)
        if time.monotonic() - last < INVITE_COOLDOWN:
            await ctx.send("You just sent an invite. Give people a moment.", ephemeral=True)
            return
        self.invited_at[ctx.author.id] = time.monotonic()

        embed = discord.Embed(title=NAME, colour=discord.Colour.dark_red())
        lines = [f"{ctx.author.mention} invites you to play."]
        if server is not None:
            state = server.view(self._titles(server.release))
            players = f"{state['players']}/{state['max']} players"
            if state["bots"]:
                players += f" + {state['bots']} bot{'s' if state['bots'] > 1 else ''}"
            lines.append(f"**{state['title']}** · {state['gamemode']} · {state['difficulty']} · {players}")
            lines.append("Press **Join game** to jump in, or join the voice channel to play and talk together.")
        else:
            lines.append(f"Join {voice.mention} and open the Activity there to play together.")
        if message:
            lines.append(f"> {discord.utils.escape_markdown(message[:200])}")
        embed.description = "\n".join(lines)
        voice_url = voice.jump_url if voice else None
        if server is not None:
            view = JoinView(self, voice_url)
        else:
            view = discord.ui.View(timeout=None)
            if voice_url:
                view.add_item(discord.ui.Button(label="Go to the voice channel", url=voice_url, emoji="\N{SPEAKER}"))
        sent = await ctx.send(embed=embed, view=view)
        if server is not None:
            if len(self.invites) >= MAX_INVITES:
                self.invites.pop(next(iter(self.invites)))
            self.invites[sent.id] = server.room_id

    # ---- the bot owner's settings

    @commands.group(name="nzpset")
    @commands.is_owner()
    async def nzpset(self, ctx: commands.Context):
        """NZ:P Activity settings"""

    @nzpset.command(name="status")
    async def nzpset_status(self, ctx: commands.Context):
        """What is installed and running"""
        settings = await self.config.all()
        current = self.builds.current
        updates = f"on, every {settings['check_hours']} h" if settings["auto_update"] else "off"
        lines = [
            f"Release repository: {settings['repo'] or 'not set ([p]nzpset repo)'}",
            f"Installed: {current.version if current else 'nothing'}",
            f"Automatic updates: {updates}",
            f"Co-op servers: {len(self.servers.by_room)} running, at most {settings['max_servers']} "
            f"({settings['guild_limit']} per Discord server), ports {settings['port_base']}-"
            f"{settings['port_base'] + settings['port_count'] - 1}, stop after {settings['idle_minutes']} min empty",
        ]
        if self.builds.progress:
            lines.append(f"Installing: {self.builds.progress}")
        for server in self.servers.by_room.values():
            info = server.info
            guild = self.bot.get_guild(server.guild_id) if server.guild_id else None
            lines.append(
                f"- port {server.port}: {server.map} for {guild.name if guild else server.guild_id}, "
                f"{info.players if info else '?'} players, {len(server.relays)} bridged, "
                f"release {server.release.version}"
            )
        await ctx.send(box("\n".join(lines)))

    @nzpset.command(name="repo")
    async def nzpset_repo(self, ctx: commands.Context, repo: str):
        """Set the GitHub repository whose releases to install, as owner/name"""
        repo = repo.removeprefix("https://github.com/").strip("/")
        if not REPO_PATTERN.match(repo):
            await ctx.send("Give it as owner/name, like `someone/nzp-activity`.")
            return
        await self.config.repo.set(repo)
        await ctx.send(f"Releases will come from {repo}. Run `{ctx.clean_prefix}nzpset update` to install the newest.")

    @nzpset.command(name="update")
    async def nzpset_update(self, ctx: commands.Context, force: bool = False):
        """Install the newest release now. Pass True to install it again even when it's installed"""
        repo = await self.config.repo()
        if not repo:
            await ctx.send(f"Set the release repository first: `{ctx.clean_prefix}nzpset repo owner/name`.")
            return
        async with ctx.typing(), self.update_lock:
            message = await self._update(repo, force)
        await ctx.send(message)

    @nzpset.command(name="releases")
    async def nzpset_releases(self, ctx: commands.Context):
        """List the releases that can be installed with `[p]nzpset use`"""
        repo = await self.config.repo()
        try:
            async with ctx.typing():
                releases = await self.builds.list_github(repo)
        except (InstallError, aiohttp.ClientError, TimeoutError) as e:
            await ctx.send(f"Couldn't list the releases: {e or 'GitHub took too long to answer.'}")
            return
        if not releases:
            await ctx.send(f"{repo} has no published release.")
            return
        current = self.builds.current
        lines = [
            f"{published}  {version}{'  (installed)' if current and current.version == version else ''}"
            for version, published in releases
        ]
        await ctx.send(
            box("\n".join(lines)) + f"Switch with `{ctx.clean_prefix}nzpset use <release>`. "
            "The last part is the vril-engine commit, which works on its own too."
        )

    @nzpset.command(name="use")
    async def nzpset_use(self, ctx: commands.Context, release: str):
        """
        Switch to a release, older or newer, and stay on it

        Give a release from `[p]nzpset releases`, or the vril-engine commit it was built from. This turns automatic
        updates off, since they would install the newest release again.
        """
        repo = await self.config.repo()
        async with ctx.typing(), self.update_lock:
            try:
                picked = await self.builds.install_version(repo, release)
            except (InstallError, aiohttp.ClientError, TimeoutError) as e:
                await ctx.send(f"Couldn't switch: {e or 'GitHub took too long to answer.'}")
                return
            # Before the switch: if the bot stops in between, the next start mustn't update over the pick
            await self.config.auto_update.set(False)
            await self._switch(picked)
        log.info("Switched to NZ:P release %s", picked.version)
        await ctx.send(
            f"New games now use {picked.version}. Games already running keep their version until they end.\n"
            f"Automatic updates are off, so it stays. `{ctx.clean_prefix}nzpset autoupdate on` turns them back on and "
            "installs the newest release."
        )

    @nzpset.command(name="install")
    async def nzpset_install(self, ctx: commands.Context, folder: str):
        """Install a release from a folder on the bot's machine (manifest.json and the files it lists)"""
        path = Path(folder).expanduser()
        if not (path / "manifest.json").is_file():
            await ctx.send("That folder has no manifest.json.")
            return
        async with ctx.typing(), self.update_lock:
            try:
                release = await self.builds.install_folder(path)
            except InstallError as e:
                await ctx.send(f"Couldn't install: {e}")
                return
            await self._switch(release)
        await ctx.send(f"Installed {release.version}.")

    @nzpset.command(name="autoupdate")
    async def nzpset_autoupdate(self, ctx: commands.Context, on: bool, hours: int | None = None):
        """Turn automatic updates on or off, and set how many hours apart the checks are (1 to 168)"""
        await self.config.auto_update.set(on)
        if hours is not None:
            await self.config.check_hours.set(max(1, min(168, hours)))
        if self.update_task is not None:
            self.update_task.cancel()
        self.update_task = asyncio.create_task(self._update_loop())
        await ctx.send(f"Automatic updates are {'on' if on else 'off'}.")

    @nzpset.command(name="servers")
    async def nzpset_servers(self, ctx: commands.Context, total: int, per_guild: int | None = None):
        """How many co-op servers may run at once, in all and per Discord server. Each takes about 100 MB of RAM"""
        await self.config.max_servers.set(max(0, min(64, total)))
        if per_guild is not None:
            await self.config.guild_limit.set(max(1, min(64, per_guild)))
        self._apply(await self.config.all())
        await ctx.send(
            f"Up to {self.servers.max_servers} co-op servers, {self.servers.guild_limit} per Discord server."
        )

    @nzpset.command(name="ports")
    async def nzpset_ports(self, ctx: commands.Context, first: int, count: int = 100):
        """The UDP ports co-op servers use on 127.0.0.1 (nothing outside the machine needs them)"""
        if not 1024 <= first or first + count > 65535 or count < 1:
            await ctx.send("Pick ports between 1024 and 65535.")
            return
        await self.config.port_base.set(first)
        await self.config.port_count.set(count)
        self._apply(await self.config.all())
        await ctx.send(f"Co-op servers will use ports {first}-{first + count - 1}.")

    @nzpset.command(name="idle")
    async def nzpset_idle(self, ctx: commands.Context, minutes: int):
        """Stop a co-op server after this many minutes without players (1 to 60)"""
        await self.config.idle_minutes.set(max(1, min(60, minutes)))
        self._apply(await self.config.all())
        await ctx.send(f"Empty co-op servers stop after {self.servers.idle_timeout / 60:g} minutes.")

    # ---- updating

    async def _switch(self, release) -> None:
        """Make `release` the one new games use, and remove releases nothing needs any more"""
        previous = self.builds.current
        self.builds.current = release
        await self.config.installed.set(release.version)
        if previous is not None and previous.version != release.version:
            await self.config.previous.set(previous.version)
        await asyncio.to_thread(self.builds.write_current)
        keep = {release.version, *self.servers.in_use()}
        # The one before stays too: a player who opened the lobby a minute ago may still be downloading it
        if (prev := await self.config.previous()) and prev != release.version:
            keep.add(prev)
        await asyncio.to_thread(self.builds.prune, keep)

    async def _update(self, repo: str, force: bool = False) -> str:
        try:
            release, message = await self.builds.install_github(repo, force)
        except InstallError as e:
            return f"Couldn't update: {e}"
        except Exception as e:  # network trouble: say so, and try again next time
            log.warning("Checking %s for an NZ:P release failed", repo, exc_info=e)
            return f"Couldn't update: {e!r}"
        if release is not None:
            await self._switch(release)
            log.info("Installed NZ:P release %s", release.version)
        return message

    async def _update_loop(self) -> None:
        await self.bot.wait_until_red_ready()
        while True:
            async with self.update_lock:
                settings = await self.config.all()
                if settings["auto_update"] and settings["repo"]:
                    message = await self._update(settings["repo"])
                    log.debug("NZ:P update check: %s", message)
            await asyncio.sleep(settings["check_hours"] * 3600)
