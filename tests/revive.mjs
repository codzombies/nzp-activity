import { chromium } from "playwright";
// Run with Playwright (see CLAUDE.md), against co-op servers with cheats on: the installed release's server/nzportable
// replaced by a script that runs the real binary with "$@" +sv_cheats 1 +sv_maxai 1. Alice hosts ndu and Bob joins.
// Before the first zombie reaches them, Alice downs herself with her own grenade (it never hurts teammates) and Bob
// revives her: revive-5-score must count 1 down for Alice and 1 revive for Bob. Carol joins mid-round and must
// spectate, not hang outside the map. Then the one zombie gets everyone, and the game over sends them to the lobby.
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
const inGame = (p) => p.waitForFunction(() => window.hubStatus, null, { timeout: 60000 });
const bob = await open("Bob", 2, "vc1");
await bob.waitForSelector("#room-running:not([hidden])", { timeout: 60000 });
await bob.click("#room-join");
await Promise.all([inGame(alice), inGame(bob)]);
await bob.waitForTimeout(12000);
await shot(alice, "revive-1-alice");
await shot(bob, "revive-1-bob"); // Bob is in the game, not on GAME OVER

// Both at the spawn point, Bob 40 units east of Alice, looking west and down at where she will lie
await Promise.all([
  cmd(alice, "set_player_pos 1200 2034 88"),
  cmd(bob, "set_player_pos 1240 2034 88").then(() => cmd(bob, "set_player_angle 40 180 0")),
]);
// A grenade held past its fuse goes off in the hand
await alice.keyboard.down("g");
await alice.waitForTimeout(6000);
await alice.keyboard.up("g");
await shot(alice, "revive-2-alice-down");
await shot(bob, "revive-3-prompt"); // "Hold E to Revive Player"
await bob.keyboard.down("e");
await bob.waitForTimeout(1500);
await shot(bob, "revive-4-reviving");
await bob.waitForTimeout(5000);
await bob.keyboard.up("e");
await shot(alice, "revive-5-alice-up");
await bob.keyboard.down("Tab");
await bob.waitForTimeout(400);
await shot(bob, "revive-5-score");
await bob.keyboard.up("Tab");
console.log("state after revive:", await state());

const carol = await open("Carol", 3, "vc1");
await carol.waitForSelector("#room-running:not([hidden])", { timeout: 15000 });
await carol.click("#room-join");
await inGame(carol);
await carol.waitForTimeout(8000);
await shot(carol, "revive-6-carol"); // spectating from the map, not outside it

// The zombie may take its time
console.log("waiting for the game over");
const back = (p) => p.waitForSelector("#lobby:not([hidden]) #host:not([hidden])", { timeout: Number(process.env.OVER_WAIT || 400000) });
const results = await Promise.allSettled([back(alice), back(bob), back(carol)]);
console.log("back in the lobby:", results.map((r) => r.status).join(" "));
await shot(alice, "revive-7-alice-lobby");
await shot(bob, "revive-7-bob-lobby");
console.log("state:", await state());
console.log("errors:", JSON.stringify(errors));
await b.close();
