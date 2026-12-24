// The lobby: play solo, or host or join the co-op game of everyone in this voice channel. Starting either loads the
// engine (engine.js) over the whole page. The engine can only start once per page, so leaving a game reloads the
// page back to this lobby.

import { connect } from "activityhub";
import { startEngine } from "./engine.js";
import { NetBridge, bridgeURLs } from "./net.js";

const $ = (id) => document.getElementById(id);
const STATUS_EVERY = 5000;

let hub = null;
let status = null;
let playing = false;
let pollTimer = 0;
// The running engine, so leaving a game can save the player's settings
let engine = null;
// The bridge's close code when the co-op server quit because the game is over (bridge.py GAME_OVER)
const GAME_OVER = 4001;
// ...and when the bot took this player out of the game because they left its voice channel (bridge.py LEFT_VOICE)
const LEFT_VOICE = 4002;

function showError(text) {
  $("error").textContent = text || "";
  $("error").hidden = !text;
}

function option(select, value, text) {
  const o = document.createElement("option");
  o.value = String(value);
  o.textContent = text;
  select.append(o);
}

function fillHostForm(s) {
  const map = $("host-map");
  if (map.options.length) return;
  for (const m of s.maps) option(map, m.name, m.title && m.title !== m.name ? `${m.title} (${m.name})` : m.name);
  if (s.maps.some((m) => m.name === "ndu")) map.value = "ndu";
  s.gamemodes.forEach((name, i) => option($("host-mode"), i, name));
  for (const d of s.difficulties) option($("host-difficulty"), d.value, d.name);
  for (let n = 0; n <= s.max_bots; n++) option($("host-bots"), n, n ? `${n} bot${n > 1 ? "s" : ""}` : "None");
}

function describe(game) {
  return `${game.title} · ${game.gamemode} · ${game.difficulty}`;
}

function players(game) {
  const names = game.names.length ? `: ${game.names.join(", ")}` : "";
  const bots = game.bots ? ` + ${game.bots} bot${game.bots > 1 ? "s" : ""}` : "";
  return `${game.players}/${game.max} players${bots}${names}`;
}

function render() {
  const s = status;
  $("version").textContent = s ? `Build ${s.version}` : "";
  if (!s || !s.gamemodes) {
    $("coop").hidden = true;
    $("invite-card").hidden = true;
    return;
  }
  fillHostForm(s);

  const invite = s.invite;
  $("invite-card").hidden = !invite || invite.state !== "running";
  if (invite && invite.state === "running") {
    $("invite-title").textContent = `Join ${invite.host}'s game`;
    $("invite-detail").textContent = `${describe(invite)} · ${players(invite)}`;
  }

  const room = s.room;
  $("coop").hidden = false;
  $("room-running").hidden = !room || room.state !== "running";
  $("room-starting").hidden = !room || room.state !== "starting";
  $("host").hidden = !!room;
  if (room && room.state === "running") {
    $("room-detail").textContent = `${describe(room)}, hosted by ${room.host}`;
    $("room-players").textContent = players(room);
    $("room-join").disabled = room.players >= room.max;
    $("room-stop").hidden = !hub.player || hub.player.id !== room.host_id;
  }
}

async function refresh() {
  if (!hub || hub.offline || playing) return;
  try {
    status = await hub.api("status");
    showError("");
  } catch (e) {
    showError(e.message);
  }
  render();
}

function poll() {
  clearInterval(pollTimer);
  pollTimer = setInterval(() => {
    if (!document.hidden) refresh();
  }, STATUS_EVERY);
}

function busyButtons(on) {
  for (const b of document.querySelectorAll("main button")) b.disabled = on;
}

function showEnded(title, detail) {
  $("loading").hidden = true;
  $("ended-title").textContent = title;
  $("ended-detail").textContent = detail || "";
  $("ended").hidden = false;
  if (document.pointerLockElement) document.exitPointerLock();
  hub?.busy(false);
}

async function play({ build, data, version, args, net, label }) {
  playing = true;
  clearInterval(pollTimer);
  $("lobby").hidden = true;
  $("loading").hidden = false;
  document.body.classList.add("playing");
  const canvas = $("canvas");
  canvas.hidden = false;
  hub?.status(label, { mode: net ? "coop" : "solo" });
  hub?.busy(true);
  try {
    engine = await startEngine({
      build,
      data,
      version,
      canvas,
      args,
      net,
      onProgress: (stage, fraction) => {
        $("loading-stage").textContent = fraction > 0 && fraction < 1 ? `${stage}: ${Math.round(fraction * 100)}%` : stage;
        $("loading-bar").style.width = `${Math.round(fraction * 100)}%`;
      },
      onExit: (code, what) => {
        if (net) net.disconnect();
        if (code === 0) {
          location.reload();
        } else {
          showEnded("The game stopped", what ? String(what) : "The engine ran into an error.");
        }
      },
    });
    $("loading").hidden = true;
    canvas.focus();
    if (net) watchCoopExit(engine, net);
  } catch (e) {
    console.error(e);
    if (net) net.disconnect();
    showEnded("The game couldn't start", e.message);
  }
}

// Leaves a co-op game for the lobby: saves the player's settings and reloads the page. The engine's quit command
// can't do this: it only works from the console
async function backToLobby(net) {
  playing = false;
  try {
    await engine?.save();
  } finally {
    net.disconnect();
    location.reload();
  }
}

// The pause menu's LEAVE GAME disconnects inside the engine, which then shows its own main menu: a co-op player has
// left the game. A reconnect keeps the client connected, so only a real disconnect counts
function watchCoopExit(engine, net) {
  let joined = false;
  const timer = setInterval(() => {
    if (!playing) clearInterval(timer);
    else if (engine.connected()) joined = true;
    else if (joined) {
      clearInterval(timer);
      backToLobby(net);
    }
  }, 1000);
}

function soloArgs() {
  // The engine's own main menu: solo maps, settings and controls
  return [];
}

async function playSolo() {
  const s = status;
  await play({ build: s.build, data: s.data, version: s.version, args: soloArgs(), label: "Playing solo" });
}

async function joinCoop(target) {
  busyButtons(true);
  showError("");
  let ticket;
  try {
    ticket = await hub.api("join", { target });
  } catch (e) {
    showError(e.message);
    busyButtons(false);
    refresh();
    return;
  }
  const game = target === "invite" ? status.invite : status.room;
  const urls = bridgeURLs();
  let net;
  try {
    net = await NetBridge.open(urls.socket, urls.handshake, ticket.ticket, (code) => {
      if (!playing) return;
      // Everyone lost and the server quit (sv_gameover_quit): back to the lobby, where the room can host again
      if (code === GAME_OVER) return backToLobby(net);
      playing = false;
      if (code === LEFT_VOICE) {
        return showEnded("You left the co-op game", "You left its voice channel. Join it again to play with them.");
      }
      showEnded("Disconnected from the co-op game", code === 1000 ? "" : "The game ended, or the connection dropped.");
    });
  } catch (e) {
    showError(e.message);
    busyButtons(false);
    return;
  }
  await play({
    build: ticket.build,
    data: ticket.data,
    version: ticket.version,
    net,
    // -port picks the server's port for "connect coop"; nzp_join connects with the menu out of the way (net_ws.c)
    args: ["-port", String(ticket.port), "+name", ticket.name, "+nzp_join"],
    label: game ? `Co-op on ${game.title}` : "Playing co-op",
  });
}

async function hostCoop(event) {
  event.preventDefault();
  busyButtons(true);
  showError("");
  status.room = { state: "starting" };
  $("host").hidden = true;
  $("room-starting").hidden = false;
  try {
    const result = await hub.api("host", {
      map: $("host-map").value,
      gamemode: Number($("host-mode").value),
      difficulty: Number($("host-difficulty").value),
      bots: Number($("host-bots").value),
    });
    status.room = result.room;
  } catch (e) {
    status.room = null;
    showError(e.message);
    busyButtons(false);
    render();
    return;
  }
  busyButtons(false);
  render();
  await joinCoop("room");
}

async function stopRoom() {
  busyButtons(true);
  try {
    await hub.api("stop");
  } catch (e) {
    showError(e.message);
  }
  busyButtons(false);
  refresh();
}

async function main() {
  $("ended-back").addEventListener("click", () => location.reload());
  $("solo").addEventListener("click", playSolo);
  $("room-join").addEventListener("click", () => joinCoop("room"));
  $("invite-join").addEventListener("click", () => joinCoop("invite"));
  $("room-stop").addEventListener("click", stopRoom);
  $("host").addEventListener("submit", hostCoop);
  $("invite-friends").addEventListener("click", () => hub.discord.commands.openInviteDialog().catch(() => {}));

  try {
    hub = await connect();
  } catch (e) {
    showError(e.message);
    return;
  }

  if (hub.offline) {
    // The hub's browser preview: no login, so no co-op. Solo still works from the installed release
    try {
      status = await (await fetch("current.json", { cache: "no-store" })).json();
    } catch {
      showError("NZ:P isn't installed yet.");
      $("solo").disabled = true;
    }
    render();
    return;
  }

  $("invite-friends").hidden = !hub.discord;
  await refresh();
  if (!status) $("solo").disabled = true;
  poll();
  document.addEventListener("visibilitychange", () => {
    if (!document.hidden) refresh();
  });
}

main();
