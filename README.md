# NZ:P Activity

Play [Nazi Zombies: Portable](https://github.com/nzp-team) inside Discord, solo or in co-op with everyone in your voice channel. It runs as a game in [ActivityHub](https://github.com/vertyco/vrt-cogs/tree/main/activityhub), the Red-DiscordBot cog that turns a bot's Activity into a game menu.

This repository has three parts:

- **`nzportable/`**: the Red cog. It adds NZ:P to ActivityHub's menu, runs the co-op servers, and installs new builds on its own.
- **`port/`**: the small adapter that builds upstream's Vril engine for the browser, plus a few patches.
- **`pipeline/` and `.github/workflows/sync.yml`**: these build a release whenever the NZ:P team publishes something new.

## For bot owners

### What you need

- A Red bot on **Python 3.11** with **ActivityHub 0.19.0 or later**, set up as its README says (the bot needs a public HTTPS address for Activities).
- **Linux on x86_64** for the bot. Co-op servers are Linux x86_64 programs with glibc 2.35 or newer (Ubuntu 22.04+, Debian 12+). Solo play works anywhere, but the cog is only tested on Linux.
- About **300 MB of disk** for one release, and about **100 MB of RAM per running co-op game**.

### Install

```
[p]repo add nzp-activity https://github.com/codzombies/nzp-activity
[p]cog install nzp-activity nzportable
[p]load nzportable
[p]nzpset update
```

`[p]nzpset update` downloads the newest release from this repository's GitHub releases and installs it, checking every file's sha256. After that, the cog checks for a new release every 6 hours. Games that are already running keep their version until they end.

NZ:P then shows up in the Activity menu. It opens only in servers, and only on desktop, because it needs a mouse and keyboard.

### Settings

| Command | What it does |
|---|---|
| `[p]nzpset status` | Shows the installed release, the running co-op games, and an install's progress |
| `[p]nzpset repo owner/name` | Sets where releases come from (default `codzombies/nzp-activity`, for testing a fork) |
| `[p]nzpset update [force]` | Installs the newest release now |
| `[p]nzpset releases` | Lists the releases that can be installed (the newest 10 are kept) |
| `[p]nzpset use <release>` | Switches to a release, such as an older one when the newest has a problem, and turns automatic updates off so it stays. Takes a release from the list or its vril-engine commit. `[p]nzpset autoupdate on` goes back to the newest |
| `[p]nzpset autoupdate <on> [hours]` | Turns automatic updates on or off, and sets how often they run |
| `[p]nzpset install <folder>` | Installs a release from a folder on the bot's machine: a `pipeline/build.sh` output |
| `[p]nzpset servers <total> [per server]` | Sets how many co-op games may run at once (default 4, and 2 per Discord server) |
| `[p]nzpset ports <first> [count]` | Sets the UDP ports co-op servers use (default 27600-27699, on 127.0.0.1 only) |
| `[p]nzpset idle <minutes>` | Sets how long an empty co-op game keeps running (default 2) |

Players use these:

- **`/nzp play`** (or `[p]nzp`): opens the Activity.
- **`/nzp invite [message]`**, from a text channel: posts an invite to the player's voice channel. If that voice channel has a co-op game going, the invite has a **Join game** button, which opens the Activity right there and offers that game. The Activity's own **Invite friends** button uses Discord's invite dialog.

Slash commands need `[p]slash enable nzp` and `[p]slash sync`, as usual for Red.

### When co-op lags for everyone at once

All co-op traffic passes through the bot, so a cog that blocks the bot freezes every co-op game. While a co-op game runs, the cog watches for this and logs each freeze over 0.4 seconds as `red.nzportable.stalls`, with the code that was running (see `stalls.py` for how to read it).

### How co-op works

Each voice channel's Activity window is one room. One player there picks a map, mode and difficulty and presses **Host co-op**. The cog then starts an NZ:P dedicated server for that room. Everyone else in the voice channel sees the game in the lobby and presses **Join game**, up to 4 players. The server stops on its own once nobody has been connected for 2 minutes. The host or a mod can end the game early from the lobby.

Browsers can't send UDP, and Discord Activities block WebRTC. So the browser engine sends each game packet as one binary WebSocket message to the bot, which passes it on as UDP to the server on `127.0.0.1`:

```
browser engine ──WebSocket──> bot (ActivityHub raw route) ──UDP──> NZ:P dedicated server (127.0.0.1)
```

- The servers listen on `127.0.0.1` only (`port/server/bindlocal.c`). Nothing needs a firewall opening.
- A player reaches a server only with a one-time ticket from their logged-in lobby.
- Each player's traffic comes from a loopback address of their own (127.x.y.z). NetQuake treats a second connection from an address it already knows as the same player reconnecting, and would drop the first one.
- One packet takes a different route: the connect request. The engine waits for its answer without returning to the browser, so the page sends it as a synchronous HTTP request, which the bot answers with the server's reply.

### Data and privacy

The cog stores nothing about users. Tickets and invites stay in memory for a few minutes. The game data (about 70 MB, 110 MB unpacked) downloads once per data version and stays in the player's browser, along with their game settings.

## For maintainers

### How a release is made

`.github/workflows/sync.yml` runs every 3 hours, and on pushes that change `port/` or `pipeline/`. It runs `pipeline/upstream.py`, which reads what the NZ:P team has published now:

- the newest `nzp-team/vril-engine` commit;
- the `standard-nzp-qc.zip` of `nzp-team/quakec`'s `bleeding-edge` release;
- the `pc-nzp-assets.zip` of `nzp-team/assets`'s `newest` release.

It also hashes this repository's `port/` and `pipeline/`. When any of these differ from what the latest release was built from, `pipeline/build.sh` builds a new release and the workflow publishes it. It keeps the 10 newest releases.

`pipeline/build.sh <out>` does the whole build on any Linux machine with Docker, git, curl and Python 3.10+:

1. **`build-client.sh`** builds the browser engine (`nzportable.mjs`, `nzportable.wasm`) in `emscripten/emsdk:7.0.1`.
2. **`build-server.sh`** builds the co-op server in `ubuntu:22.04`, with its libraries bundled in `lib/`.
3. **`pack_data.py`** merges the assets and QuakeC into one deterministic `.tar.gz`, named by its hash, and lists the playable maps.
4. **`manifest.py`** writes `manifest.json`: the version, the upstream state, and each file's size and sha256.

Both builds work on a copy of the engine checkout with `port/patches/*.patch` applied. The checkout itself is only read.

To test a build before publishing it, run `pipeline/build.sh /tmp/release` and then `[p]nzpset install /tmp/release` on a test bot.

### When a sync fails

The workflow opens an issue named "Upstream sync is failing", or comments on the open one. Bots keep the last good release meanwhile. The usual cause is a patch that no longer applies because upstream changed that code. Update the patch, or delete it if upstream fixed the problem.

### The port

Upstream has a browser build of its own (since December 2026), with a WebGL renderer, but it plays solo only. `port/Makefile.web` includes upstream's `Makefile.sdl` in that web mode and changes only what the Activity needs:

- **`src/net_ws.c`** adds network play, which upstream leaves out of web builds. It is the UDP driver, over the WebSocket bridge. `js/library_nzpnet.js` connects it to the page's `net.js`.
- **`src/web_glue.c`** keeps a hidden tab's game ticking, so a co-op player who switches away isn't dropped. It also lets the page have `config.cfg` written, which upstream does only when the engine shuts down: the page saves it when the player leaves the menu or the console, and when the page is hidden or closes.
- **`js/pre.js`** does what upstream's own page does for the engine: it locks the mouse when the engine wants it, and passes on that the engine quit. It is part of each release, so a bot whose cog is older than the release still gets it.

New upstream source files come along without changes here. The window icon that upstream's Makefile makes with ffmpeg is replaced by a blank one in the server build: a headless server has no window to put it on.

### Patches, and what to tell upstream

`port/patches/` fixes upstream bugs that only show up in network play. Each one is worth reporting upstream, and can be dropped once upstream has a fix:

- **`0001-keepalive-message-buffer.patch`**: `CL_KeepaliveMessage` copies the network message into an 8192-byte buffer, but messages can be 16384 bytes. NZ:P's server info is bigger than 8192 bytes, so connecting to any remote server overflowed the stack.
- **`0002-network-player-fields.patch`**: the client read its own player's fields from the server's memory through `sv_player`: speed, aim-down-sights and muzzle-flash offsets, the weapon name, the use prompt and the enemy in the crosshair. It also timed HUD effects with `sv.time`. Both exist only when the client hosts the game, so a remote client crashed or glitched. The patch sends those fields in `svc_clientdata`, and times HUD effects with `cl.time`. It follows upstream's own unfinished `sbeed_network_rebase` branch where the two overlap: the same `cl` field names and `SU_` bits. Aim snap still needs the server's zombies, so it only works when the client hosts the game.

- **`0003-coop-client-pause-menu.patch`**: Escape opened the pause menu only on the machine that runs the server. A co-op client got the main menu instead, with no way back into the game, so it couldn't change settings during a game. The patch opens the pause menu whenever the client is connected, and greys out RESTART LEVEL there, since only the server can restart.
- **`0004-dedicated-server-sleep.patch`**: the SDL main loop never sleeps, so a dedicated server used a whole CPU core while it waited for its next frame. The patch sleeps 1 ms per pass on a dedicated server.
- **`0005-dedicated-server-joiners-gameover.patch`**: two things for the co-op servers. First, a QuakeC bug: only FTE's `PutClientInServer` makes a player who joins mid-round a spectator. In the standard build that player is neither a player nor a spectator, so no round ever spawns them, and they see GAME OVER for the rest of the game. The patch calls QuakeC's `SpectatorSpawn` for such a player, as FTE does; report it to the QuakeC repository. Second, `sv_gameover_quit 1` makes a dedicated server quit instead of restarting the map when a game over ends. The cog sets it, so a lost game sends every player back to the lobby, where the room can host again. This part is the Activity's own, not a fix to report.
- **`0006-qcvm-world-store-warning.patch`**: a QuakeC field store to the world entity stopped the server ("assignment to world entity"). `LastStand_UnlinkRevivee` makes one, `client.firer.firer = world`, when the downed player's reviver is already gone, and that crashed co-op servers when a player went to revive a team mate. FTE, which upstream plays on, only warns about these, so upstream never sees it. The patch warns once per function and skips the store. Worth reporting to the QuakeC repository too: the function should check `client.firer != world` before that line.

Other upstream issues are handled outside the engine:

- Connecting from the main menu (`connect`, unlike `map`) leaves the menu up while the client loads the map. The menu then draws with textures that were just reset, and the engine stops. The browser joins with `nzp_join`, which closes the menu first.
- The pause menu's END GAME disconnects, which leaves a co-op player in the engine's own main menu. The page notices the disconnect and goes back to the lobby.
- When a co-op game is lost, the server quits (`sv_gameover_quit`, patch 0005). The cog closes every player's bridge with code 4001, and the page saves the player's settings and goes back to the lobby.
- A dedicated server keeps a player whose game vanished for `net_messagetimeout` seconds, 300 by default, holding one of its 4 slots. Co-op servers start with 20, and the bridge usually doesn't wait that long: when a player's bridge closes, it sends the server the `clc_disconnect` datagram their engine would send on quitting, so the server drops them at once.
- Discord can keep a player's Activity running after they leave the voice channel, and the page keeps a hidden game ticking so alt-tabbing doesn't drop anyone. The game would then keep them as a player who never moves, and who respawns every round. So when someone leaves a voice channel, the cog closes their bridge to that channel's game with code 4002 (after the goodbye above), and the page tells them why. Players who joined through a text channel invite aren't affected.

### Licence

The engine and everything in `port/` are under the GNU GPL version 2 or later, like Quake and Vril. Each release names the exact upstream commit and release files it was built from, and this repository holds the rest of the source.
