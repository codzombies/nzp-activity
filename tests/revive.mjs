import { chromium } from "playwright";
// Run with Playwright (see CLAUDE.md), against co-op servers with cheats on: the installed release's server/nzportable
// replaced by a script that runs the real binary with "$@" +sv_cheats 1 +sv_maxai 1. Alice hosts ndu and Bob joins.
// Both stand at the first spawn point, Bob facing Alice, until the one zombie downs her and Bob revives her. Carol
// joins mid-round and must spectate, not hang outside the map. Then everyone goes down, and the game over sends
// everyone back to the lobby.
const root = process.env.NZP_URL || "http://127.0.0.1:8770";
const OUT = process.env.OUT || ".";
const base = `${root}/games/nzportable/`;
const b = await chromium.launch({ args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--autoplay-policy=no-user-gesture-required"] });
const shot = (p, name) => p.screenshot({ path: `${OUT}/${name}.png` });
const errors = [];
async function open(user, id, room) {
  const ctx = await b.newContext({ viewport: { width: 960, height: 540 } });
  const p = await ctx.newPage();
  const seen = new Set();
  p.on("console", (m) => { const t = m.text(); if (!seen.has(t) && !/GL emulation|WebGL|glShadeModel|glTexEnvf|ScriptProcessor|execing|"DEL"|gamma|autoexec/.test(t)) { seen.add(t); console.log(`[${user}] ${t}`); } });
  p.on("pageerror", (e) => { errors.push(`${user}: ${e.message}`); console.log(`[${user}] pageerror`, e.message); });
  await p.goto(`${base}?user=${user}&id=${id}&room=${room}`);
  return p;
}
// Types a line into the engine's console
async function cmd(p, text) {
  await p.keyboard.press("Backquote");
  await p.waitForTimeout(400);
  // The engine reads keys, not text: "_" must come as Shift+Minus, or it arrives as "-"
  for (const ch of text) {
    if (ch === "_") {
      await p.keyboard.down("Shift");
      await p.keyboard.press("Minus");
      await p.keyboard.up("Shift");
    } else await p.keyboard.type(ch);
    await p.waitForTimeout(20);
  }
  await p.keyboard.press("Enter");
  await p.waitForTimeout(300);
  await p.keyboard.press("Backquote");
  await p.waitForTimeout(400);
}
const state = async () => JSON.stringify(await (await fetch(`${root}/state`)).json());

const alice = await open("Alice", 1, "vc1");
await alice.waitForSelector("#host:not([hidden])", { timeout: 15000 });
await alice.click("#host button[type=submit]");
const bob = await open("Bob", 2, "vc1");
await bob.waitForSelector("#room-running:not([hidden])", { timeout: 60000 });
await bob.click("#room-join");
await alice.waitForTimeout(30000);
await shot(alice, "revive-1-alice");
await shot(bob, "revive-1-bob"); // Bob is in the game, not on GAME OVER

// god mode doesn't protect a co-op player, and the void downs him too, so the server runs with one zombie
// (sv_maxai 1): it downs Alice, and Bob, next to her, revives her before it downs him
const carol = await open("Carol", 3, "vc1");
await carol.waitForSelector("#room-running:not([hidden])", { timeout: 15000 });
await carol.click("#room-join");
// Alice lies at the spawn point; Bob stands 40 units east of her, looking west and down at her, and holds use for 5
// seconds. A try made while Alice is still up does nothing
const tries = Number(process.env.TRIES || 14);
for (let i = 0; i < tries; i++) {
  await alice.waitForTimeout(6000);
  await cmd(alice, "set_player_pos 1200 2034 88");
  await cmd(bob, "set_player_pos 1240 2034 88");
  await cmd(bob, "set_player_angle 40 180 0");
  await bob.waitForTimeout(600);
  await shot(bob, `revive-3-try${i}-prompt`);
  await bob.keyboard.down("e");
  await bob.waitForTimeout(1500);
  await shot(bob, `revive-4-try${i}-reviving`);
  await bob.waitForTimeout(3500);
  await bob.keyboard.up("e");
  await shot(alice, `revive-5-try${i}-alice`);
  console.log(`try ${i} done; errors so far: ${errors.length}`);
}
console.log("state after revive:", await state());

await carol.waitForTimeout(20000);
await shot(carol, "revive-6-carol"); // spectating from the map, not outside it

// Now the zombie may down everyone
console.log("waiting for the game over");
const back = (p) => p.waitForSelector("#lobby:not([hidden]) #host:not([hidden])", { timeout: Number(process.env.OVER_WAIT || 400000) });
const results = await Promise.allSettled([back(alice), back(bob), back(carol)]);
console.log("back in the lobby:", results.map((r) => r.status).join(" "));
await shot(alice, "revive-7-alice-lobby");
await shot(bob, "revive-7-bob-lobby");
console.log("state:", await state());
console.log("errors:", JSON.stringify(errors));
await b.close();
