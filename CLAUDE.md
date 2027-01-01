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
  - `Makefile.web` includes upstream's `Makefile.sdl` in its web mode (`WEB=1`). Upstream's own web page (its `Makefile.web`, `source/platform/sdl/web/`) plays solo only and isn't used.
  - `src/` holds C added to upstream's; `js/` holds Emscripten glue.
  - `patches/` holds upstream fixes, applied at build time.
  - `server/bindlocal.c` keeps the servers on 127.0.0.1.
- `pipeline/`: builds a release (`build.sh`), and works out whether upstream changed (`upstream.py`).
- `.github/workflows/sync.yml`: runs the pipeline every 3 hours and publishes GitHub releases.
- `tests/`: a browser test harness (see Testing).

Related checkouts are in `~/Documents/GitHub/nzp-team/`, and are only ever read: `vril-engine`, `quakec`, `assets`, `activityhub` (a plain copy, not a git checkout; its `REFERENCE.md` and `DEVELOPERS.md` define the hub API). They are often behind upstream, so clone what a release was built from into the scratchpad before reading code to explain its behaviour. The user's Red checkout is `~/Documents/GitHub/Red-DiscordBot`.

## Rules

- **Python 3.11.** Red runs on `<3.12`, and `info.json` requires 3.11. Use no 3.12+ syntax, such as a nested same-quote f-string `f"{d["k"]}"`. Check with `ruff check --target-version py311 --line-length 120 --select E,F,W,B,UP nzportable` and `ruff format --line-length 120 nzportable`. ruff isn't installed here: `docker run --rm -u $(id -u):$(id -g) -v "$PWD:/r" -w /r ghcr.io/astral-sh/ruff:latest <the arguments> --no-cache`.
- **Use only ActivityHub's documented API:** `activityhub_game()`, `ctx`, actions, raw routes, `hub.launch()` and the page's `hub`. Its private methods change without notice.
- **Never patch upstream in place.** Change `port/` (new files, or per-object `-D` renames in `Makefile.web`) or add a patch to `port/patches/`. Keep patches small and upstream-shaped, so a patch can be dropped once upstream fixes the same thing. Look for a fix on upstream's branches first. Explain each patch in its header and in the README's "Patches" section.
- The build scripts copy the engine checkout inside Docker and apply the patches to the copy. Don't build in the checkout itself: Docker leaves root-owned files there.
- Ask before pushing, publishing a release or running the workflow.

## Things that bit before

- **The main loop** is upstream's `emscripten_set_main_loop` (no Asyncify). Animation frames stop in a hidden tab, so `pre.js` switches the loop to a timer there (`nzp_set_hidden` in `web_glue.c`). Never resume it after the engine ended.
- **Upstream's engine expects things from its own page** (`source/platform/sdl/web/launcher.js`): `Module.pointerLockWanted`, `onVrilQuit` and more. `pre.js` provides them, not `engine.js`: bots install new releases on their own, but the cog only when its owner updates it. When upstream changes `launcher.js` or an `EM_JS` in `source/platform/sdl/`, check `pre.js`.
- **Upstream's `__EMSCRIPTEN__` blocks turn network play off.** `Makefile.web` adds `net_dgrm.c` and `net_datagram.c` back and builds `net_bsd.c` without that define. When one of them starts using something web builds leave out, the link fails with an undefined symbol. If upstream moved the code to another file, add that file to `DATAGRAM_OBJECTS`. Otherwise give it a stand-in in `net_ws.c`, as `NET_RoomHandleListenerPacket` (upstream's LAN rooms) has.
- **The connect handshake** waits without yielding, so the page sends that one request as a synchronous XHR (`net.js`, the `handshake` route in `bridge.py`). Everything else goes over the WebSocket.
- **One address per player:** NetQuake drops a player's session when a new connect arrives from an IP it knows. So each relay binds its own 127.x.y.z (`bridge.py`, `_next_host`).
- **`MAX_OSPATH` is 128.** Servers run with `-basedir .` from `runs/<port>/` because Red's data path is long.
- **Connecting from the main menu crashes:** `connect` leaves the menu drawing while the map loads, and the textures were just reset. Join with `nzp_join` (`net_ws.c`), never `+connect`.
- **Engine code that checks `sv.active` means "this machine runs the server".** Every browser player is a client of the dedicated server, so such checks fail for everyone in co-op. The same goes for `sv_player` and `sv.time`, which client code must not read. Look for them first when something works solo but not in co-op.
- **Bots are clients without a connection** (`client->fake`, `netconnection` is NULL). The cog sets `sv_botcount`, and QuakeC adds them 3 seconds after the first player spawns. The engine keeps 8 client slots and gives bots the ones past `-dedicated 4` first, so up to 4 bots take no player's place. A 5th would, and the cog's own player query (`CCREQ_PLAYER_INFO`) then crashes the server. So raise `MAX_BOTS` past 4 only with a fix for that query in `net_dgrm.c`. Queries never count bots.
- **`quit` only works from the engine's console.** The page reloads itself to leave a game instead (`lobby.js`).
- **Ghost players:** a dedicated server keeps a silent player for `net_messagetimeout` seconds (servers start with 20). The bridge ends that sooner: when a relay ends, `Relay.goodbye` sends the `clc_disconnect` datagram the engine sends on quitting. A page that stays open after its player left voice still sends, so `on_voice_state_update` ends that player's relay (close code 4002).
- **Quake's command parser splits on `:`,** so the page passes `-port P` and connects to the bare host `coop`.
- **The hub sends `.gz` files with Content-Encoding:** the page receives the plain tar, so `tar_size` is what it counts.
- **Never call Red's `data_manager.create_temp_config()`:** it writes into the user's real `~/.config/Red-DiscordBot/config.json`. `tests/serve.py` sets the basic config in memory instead.
- **Don't use `pkill -f <pattern>`:** it matches its own shell. Select processes by executable (`ps -eo pid,args | awk ...`).

## When the sync workflow fails

The usual cause: upstream changed code that a patch touches, and the Build step says `patch does not apply`. Bots keep the last good release, the workflow opens (or comments on) an issue titled "Upstream sync is failing", and every 3-hourly run fails until it's fixed. Nothing closes that issue on its own.

1. `gh run list`, then `gh run view <id> --log`. The "Check upstream" step prints the exact commit and release files. The last good commit ends the newest release's tag.
2. Clone `nzp-team/vril-engine` in full into the scratchpad (3-way merges need the old blobs, and the sibling checkout may be behind). Read `git diff <last good> <new> -- source` before touching the patch: an update can also bring a new protocol, new client code or client-side files.
3. The build stops at the first patch that fails, so check every one. Commit the patches before the broken one in the clone, then `git apply -3` that patch. Keep upstream's side of each conflict, then redo only what the patch is for. Drop a hunk when upstream's rewrite no longer needs it.
4. A patch that applies isn't enough. New client code can read the server's memory, which a co-op client doesn't have, so this must find nothing in the patched tree:
   `grep -nE 'sv\.time|sv_player' source/cl_*.c source/view.c source/input.c source/render/*.c source/menu/*.c source/snd*.c`
   Look at new `sv.active`, `sv.edicts` and `svs.` uses in client code too. Check QuakeC as well: patch 0005 hooks the console command that ends a game over (`Do_Restart` in `game_over.qc`), and it still applies when QuakeC switches to another one, but then does nothing.
5. Write the patch back as its header (up to `---`) plus the diff, and apply the whole series to a clean checkout of the commit. The other patches can stay as they are if they apply with offsets. Update the header and the README's "Patches" if what the patch does changed.
6. Run `pipeline/build.sh`, then the browser tests (see Testing). Also play what the update changed: host a new map, fire, aim, throw a grenade, open the scoreboard (Tab), and stand still until the game over sends everyone back to the lobby.
7. Ask before pushing. A push to `main` that changes `port/`, `pipeline/` or `sync.yml` starts the workflow, which publishes a release that bots install on their own. Other files, like this one, don't start it.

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
git clone --depth 1 file://$HOME/Documents/GitHub/Red-DiscordBot /tmp/red-src   # pip writes into the folder it installs from
python3.11 -m venv /tmp/red311 && /tmp/red311/bin/pip install /tmp/red-src
REAL_RED=1 /tmp/red311/bin/python -I tests/serve.py /tmp/release 8770
```

The browser tests run in Playwright's Docker image. WebGL there comes from SwiftShader, at about 40 fps:

```sh
docker run --rm --network host -u $(id -u):$(id -g) -e HOME=/tmp -e npm_config_cache=/tmp/npm -e OUT=/w/out \
  -v "$PWD/tests:/w" -v /tmp/nzp-shots:/w/out mcr.microsoft.com/playwright:v1.56.0-noble \
  bash -c 'cd /tmp && npm i -s playwright@1.56.0 >/dev/null && cp /w/lobby.mjs . && node lobby.mjs'
```

- `lobby.mjs`: Alice hosts in room vc1 and Bob joins from the lobby, so two players are in one game. Carol, in another room, gets her own host form.
- `pause.mjs`: a co-op player opens the pause menu, goes into Options and back, resumes, then leaves with LEAVE GAME and lands in the lobby.
- `revive.mjs`: Alice downs herself with her own grenade and Bob revives her, Carol joins mid-round and must spectate, then the one zombie downs everyone and the game over sends all three to the lobby. It needs cheats on the server (`set_player_pos`): after `serve.py` installs the release, rename its `server/nzportable` to `nzportable.bin` and put a script there that runs `exec "$(dirname "$0")/nzportable.bin" "$@" +sv_cheats 1 +sv_maxai 1`.
  Run it alone: on a busy machine the zombie can arrive before the revive is done, so check that `revive-5-score` counts one.
- `bots.mjs`: Alice hosts with 3 bots, then Bob, Carol and Dave fill the 4 player places, then Alice leaves. It checks its own results and exits with 1 when one is wrong. To see a squad lose quickly, use the same wrapper script as `revive.mjs` with `+sv_startround 25` in place of the cheats.
- `voiceleave.mjs`: Bob leaves the voice channel (`POST /debug/leave-voice`) with his page still open; the server must drop him right away and his page say why.
- `invite.mjs`: an invited player joins from another room. It also checks the refusals (bad map, no invite, a non-host ending the game) and what players see when a game ends.

Open the screenshots with the Read tool. A test only passes when the screenshots show the game, the log has no `pageerror`, and `/state` shows the expected players.

Before trusting a result:

- **Check which build ran:** the server's log shows `builds/<your version>/` for each engine load. `serve.py` turns the cog's auto-update off, or it would switch to the latest *published* release mid-test. With `REAL_RED=1` the installed release persists in `tests/redbot-data`, and the release folder is then ignored.
- **Use a fresh `NZP_HARNESS_DATA` folder** (stand-in only), and `NZP_URL` for another port, to keep runs apart. Runs kept apart like this can go at the same time, about six browser pages in all on this 16-thread machine. Don't host in two of them at the same moment: both can pick the same game port, and their players then mix. The stand-in needs only `aiohttp` and `discord.py` in a Python 3.11 venv, which is enough when no Python changed.
- **Compare with the last good release** before calling something a regression: `gh release download <tag> -D <folder>` gives a folder `serve.py` can run.
- **Normal in the screenshots:** a player who joins mid-round (Bob) sees GAME OVER and the scoreboard until they spawn, and the ammo and grenade HUD fades out. In `pause.mjs`, `/state` can still list Bob right after he leaves.

What the harness can't cover is Discord itself: the Discord proxy, `hub.launch`, slash commands and the invite dialog. The user tests those on their own bot.
