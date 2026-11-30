# CLAUDE.md

NZ:P Activity runs Nazi Zombies: Portable (the nzp-team's Vril engine) as an ActivityHub game in a Red-DiscordBot cog. Solo play runs in the browser. Co-op runs one NZ:P dedicated server per voice channel's Activity window, which the cog starts. `README.md` covers the architecture for bot owners and maintainers. Read it first: this file only adds what a working session needs.

## Layout

- `nzportable/`: the Red cog (at the root, where Red's Downloader looks for cogs; the root `info.json` describes the repo).
  - `main.py`: hub integration (actions, raw routes), commands, the update loop.
  - `servers.py`: starting and stopping the co-op servers.
  - `builds.py`: installing releases.
  - `bridge.py`: the WebSocket-to-UDP relay.
  - `netquake.py`: server queries.
  - `stalls.py`: logs what blocked the bot's event loop during a co-op game.
  - `web/`: the lobby page and engine loader, which the cog copies into its data folder's `web/` (the hub's `web_dir`).
- `port/`: the browser build of the engine.
  - `Makefile.web` includes upstream's `Makefile.sdl`.
  - `src/` holds C that replaces upstream files; `js/` holds Emscripten glue.
  - `patches/` holds upstream fixes, applied at build time.
  - `server/bindlocal.c` keeps the servers on 127.0.0.1.
- `pipeline/`: builds a release (`build.sh`), and works out whether upstream changed (`upstream.py`).
- `.github/workflows/sync.yml`: runs the pipeline every 3 hours and publishes GitHub releases.
- `tests/`: a browser test harness (see Testing).

Related checkouts sit next to this repo in the workspace, and are only ever read: `vril-engine`, `quakec`, `assets`, `activityhub` (its `REFERENCE.md` and `DEVELOPERS.md` define the hub API). The user's Red checkout is `~/Documents/GitHub/Red-DiscordBot`.

## Rules

- **Python 3.11.** Red runs on `<3.12`, and `info.json` requires 3.11. Use no 3.12+ syntax, such as a nested same-quote f-string `f"{d["k"]}"`. Check with `ruff check --target-version py311 --line-length 120 --select E,F,W,B,UP` and `ruff format --line-length 120`.
- **Use only ActivityHub's documented API:** `activityhub_game()`, `ctx`, actions, raw routes, `hub.launch()` and the page's `hub`. Its private methods change without notice.
- **Never patch upstream in place.** Change `port/` (new files, or per-object `-D` renames in `Makefile.web`) or add a patch to `port/patches/`. Keep patches small and upstream-shaped: for networked player fields, follow upstream's `sbeed_network_rebase` branch (its `cl` names and `SU_` bits), so a patch can be dropped once upstream merges theirs. Explain each patch in its header and in the README's "Patches" section.
- The build scripts copy the engine checkout inside Docker and apply the patches to the copy. Don't build in the checkout itself: Docker leaves root-owned files there.
- Ask before pushing, publishing a release or running the workflow.

## Things that bit before

- **Asyncify:** the engine's main loop yields once per frame, in `web_music.c`'s `music_update`. `callMain` goes through `quit_` when main first yields; `pre.js` ignores that call while `Asyncify.currData` is set. Emscripten SDL's own Asyncify sleep must stay off (`SDL_EMSCRIPTEN_ASYNCIFY=0`).
- **The connect handshake** waits without yielding, so the page sends that one request as a synchronous XHR (`net.js`, the `handshake` route in `bridge.py`). Everything else goes over the WebSocket.
- **One address per player:** NetQuake drops a player's session when a new connect arrives from an IP it knows. So each relay binds its own 127.x.y.z (`bridge.py`, `_next_host`).
- **`MAX_OSPATH` is 128.** Servers run with `-basedir .` from `runs/<port>/` because Red's data path is long.
- **Connecting from the main menu crashes:** `connect` leaves the menu drawing while the map loads, and the textures were just reset. Join with `nzp_join` (`net_ws.c`), never `+connect`.
- **Engine code that checks `sv.active` means "this machine runs the server".** Every browser player is a client of the dedicated server, so such checks fail for everyone in co-op (patches 0002 and 0003). Look for them first when something works solo but not in co-op.
- **`quit` only works from the engine's console.** The page reloads itself to leave a game instead (`lobby.js`).
- **Ghost players:** a closed browser keeps its slot for `net_messagetimeout` seconds, so servers start with 20.
- **Quake's command parser splits on `:`,** so the page passes `-port P` and connects to the bare host `coop`.
- **The hub sends `.gz` files with Content-Encoding:** the page receives the plain tar, so `tar_size` is what it counts.
- **Never call Red's `data_manager.create_temp_config()`:** it writes into the user's real `~/.config/Red-DiscordBot/config.json`. `tests/serve.py` sets the basic config in memory instead.
- **Don't use `pkill -f <pattern>`:** it matches its own shell. Select processes by executable (`ps -eo pid,args | awk ...`).

## Building

```sh
pipeline/build.sh /tmp/release            # everything, from the newest upstream (Docker, ~5 min)
pipeline/build-client.sh <vril checkout> <out>
pipeline/build-server.sh <vril checkout> <out>
```

For a debug client, run `emmake make -f port/Makefile.web BUILD=build/webdbg WEB_LDFLAGS="-O1 --profiling-funcs -sASSERTIONS=1"` in a patched copy of the engine checkout. Stack traces then show function names.

## Testing

`tests/serve.py` stands in for ActivityHub's web server. It serves the lobby with a fake `activityhub` module (`tests/fakehub.js`), passes actions and raw routes to the real cog, and installs a release folder. With `REAL_RED=1` it loads the cog into a real `Red` bot (Red's Config and commands, without logging in to Discord). Without it, it uses the small stand-in in `tests/redbot/`.

```sh
python3.11 -m venv /tmp/red311 && /tmp/red311/bin/pip install -e ~/Documents/GitHub/Red-DiscordBot
REAL_RED=1 /tmp/red311/bin/python -I tests/serve.py /tmp/release 8770
```

The browser tests run in Playwright's Docker image. WebGL there comes from SwiftShader, at about 40 fps:

```sh
docker run --rm --network host -u $(id -u):$(id -g) -e HOME=/tmp -e npm_config_cache=/tmp/npm -e OUT=/w/out \
  -v "$PWD/tests:/w" -v /tmp/nzp-shots:/w/out mcr.microsoft.com/playwright:v1.56.0-noble \
  bash -c 'cd /tmp && npm i -s playwright@1.56.0 >/dev/null && cp /w/lobby.mjs . && node lobby.mjs'
```

- `lobby.mjs`: Alice hosts in room vc1 and Bob joins from the lobby, so two players are in one game. Carol, in another room, gets her own host form.
- `pause.mjs`: a co-op player opens the pause menu, goes into Options and back, resumes, then leaves with END GAME and lands in the lobby.
- `invite.mjs`: an invited player joins from another room. It also checks the refusals (bad map, no invite, a non-host ending the game) and what players see when a game ends.

Open the screenshots with the Read tool. A test only passes when the screenshots show the game, the log has no `pageerror`, and `/state` shows the expected players.

What the harness can't cover is Discord itself: the Discord proxy, `hub.launch`, slash commands and the invite dialog. The user tests those on their own bot.
