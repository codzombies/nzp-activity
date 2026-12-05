"""
Runs the NZPortable cog behind a small stand-in for ActivityHub's web server, for testing in a browser.

    python3.11 -I tests/serve.py <release folder> [port]

<release folder> is a pipeline/build.sh output. The page is at http://127.0.0.1:<port>/games/nzportable/?user=Alice&id=1&room=vc1
(fakehub.js reads who the player is from the address). With REAL_RED=1 the cog runs on a real Red bot object (Red's
Config and commands, from a venv with Red installed); without it, on the small stand-in in tests/redbot. Data goes to
tests/data (or tests/redbot-data with REAL_RED=1). /state shows the running co-op servers, and POST
/debug/invite?id=<player>&room=<room> records what a text channel invite's Join button would. POST
/debug/leave-voice?id=<player>&room=<room> is what Discord tells the bot when that player leaves the room's voice
channel.
"""

import asyncio
import logging
import os
import time
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REAL_RED = os.environ.get("REAL_RED") == "1"
if not REAL_RED:
    sys.path.insert(0, str(HERE))
sys.path.insert(0, str(HERE.parent))
os.environ.setdefault("NZP_HARNESS_DATA", str(HERE / "data"))

from aiohttp import web  # noqa: E402

from nzportable.main import NZPortable  # noqa: E402

KEY = "nzportable"


class Author:
    def __init__(self, request):
        self.id = int(request.headers["X-Id"])
        self.name = self.display_name = request.headers["X-User"]


class Ctx:
    def __init__(self, request):
        self.author = Author(request)
        self.guild = None
        self.guild_id = 100
        self.room_id = self.instance_id = request.headers["X-Room"]
        self.channel_id = abs(hash(self.room_id)) % 10**6

    async def is_mod(self):
        return False

    async def is_admin(self):
        return False


class Bot:
    def get_cog(self, name):
        return None

    def add_view(self, view):
        pass

    async def wait_until_red_ready(self):
        pass


async def main():
    logging.basicConfig(level=logging.INFO, format="%(name)s: %(message)s")
    release_dir = Path(sys.argv[1])
    port = int(sys.argv[2]) if len(sys.argv) > 2 else 8770
    if REAL_RED:
        # Red's own Config and command machinery, on a throwaway instance. The bot never logs in to Discord
        import discord
        from redbot.core import _drivers, data_manager
        from redbot.core._cli import parse_cli_flags
        from redbot.core.bot import Red

        # In memory only: redbot-setup's config file (and any real instance in it) stays untouched
        data_manager.basic_config = data_manager.basic_config_default | {
            "DATA_PATH": str(HERE / "redbot-data"),
            "STORAGE_TYPE": "JSON",
            "STORAGE_DETAILS": {},
        }
        data_manager._instance_name = "nzp-harness"
        await _drivers.get_driver_class(_drivers.BackendType.JSON).initialize(**data_manager.storage_details())
        bot = Red(cli_flags=parse_cli_flags(["nzp-harness"]), bot_dir=HERE, intents=discord.Intents.default())
        bot.wait_until_red_ready = Bot().wait_until_red_ready
        cog = NZPortable(bot)
        await cog.config.auto_update.set(False)  # test this release, not the latest published one
        await bot.add_cog(cog)
        print("app commands:", [c.qualified_name for c in bot.tree.walk_commands()], flush=True)
        print("text commands:", sorted(c.qualified_name for c in cog.walk_commands()), flush=True)
    else:
        cog = NZPortable(Bot())
        await cog.config.auto_update.set(False)  # test this release, not the latest published one
        await cog.cog_load()
    if cog.builds.current is None:
        print("installing", release_dir, flush=True)
        release = await cog.builds.install_folder(release_dir)
        await cog._switch(release)
    game = await cog.activityhub_game()
    print("installed", cog.builds.current.version, flush=True)

    async def index(request):
        html = (cog.web / "index.html").read_text()
        inject = (
            f'<base href="/games/{KEY}/v/">'
            '<script type="importmap">{"imports":{"activityhub":"/fakehub.js"}}</script>'
        )
        return web.Response(text=html.replace("<head>", "<head>" + inject, 1), content_type="text/html")

    async def files(request):
        path = (cog.web / request.match_info["path"]).resolve()
        if not str(path).startswith(str(cog.web.resolve())) or not path.is_file():
            raise web.HTTPNotFound()
        headers = {}
        if path.suffix == ".gz":
            headers = {"Content-Encoding": "gzip", "Content-Type": "application/x-tar"}
        elif path.suffix in (".mjs", ".js"):
            headers = {"Content-Type": "text/javascript"}
        elif path.suffix == ".wasm":
            headers = {"Content-Type": "application/wasm"}
        return web.FileResponse(path, headers=headers)

    async def fakehub(request):
        return web.FileResponse(HERE / "fakehub.js", headers={"Content-Type": "text/javascript"})

    async def action(request):
        handler = game["actions"].get(request.match_info["name"])
        if handler is None:
            raise web.HTTPNotFound()
        result = await handler(Ctx(request), await request.json()) or {}
        if result.get("error"):
            return web.json_response({"error": result["error"]}, status=400)
        return web.json_response(result)

    async def raw(request):
        handler = game["routes"].get(f"{request.method} {request.match_info['path']}")
        if handler is None:
            raise web.HTTPNotFound()
        return await handler(None, request)

    async def state(request):
        return web.json_response(
            {
                room: {"port": s.port, "map": s.map, "relays": len(s.relays), "info": s.info and s.info.__dict__}
                for room, s in cog.servers.by_room.items()
            }
        )

    async def invite(request):
        # What the Join button on a text channel's invite records (main.py, press_join)
        cog.pending[int(request.query["id"])] = (request.query["room"], time.monotonic() + 600)
        return web.json_response({})

    async def leave_voice(request):
        # Discord's voice state update for a player leaving the room's voice channel (main.py)
        from types import SimpleNamespace

        channel = SimpleNamespace(id=abs(hash(request.query["room"])) % 10**6)
        member = SimpleNamespace(id=int(request.query["id"]), guild=SimpleNamespace(id=100))
        await cog.on_voice_state_update(member, SimpleNamespace(channel=channel), SimpleNamespace(channel=None))
        return web.json_response({})

    app = web.Application()
    app.router.add_get(f"/games/{KEY}/", index)
    app.router.add_get(f"/games/{KEY}/v/{{path:.+}}", files)
    app.router.add_get("/fakehub.js", fakehub)
    app.router.add_post(f"/games/{KEY}/api/{{name}}", action)
    app.router.add_route("*", f"/games/{KEY}/raw/{{path:.+}}", raw)
    app.router.add_get("/state", state)
    app.router.add_post("/debug/invite", invite)
    app.router.add_post("/debug/leave-voice", leave_voice)
    runner = web.AppRunner(app)
    await runner.setup()
    await web.TCPSite(runner, "127.0.0.1", port).start()
    print(f"serving on {port}", flush=True)
    try:
        await asyncio.Event().wait()
    finally:
        await cog.cog_unload()
        await runner.cleanup()


asyncio.run(main())
