import { chromium } from "playwright";
// Run with Playwright (see CLAUDE.md). A co-op player opens the pause menu, goes into Options and back, resumes,
// then leaves with LEAVE GAME and lands back in the lobby while the game goes on for the host.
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
const key = async (p, k) => { await p.keyboard.press(k); await p.waitForTimeout(700); };

const alice = await open("Alice", 1, "vc1");
await alice.waitForSelector("#host:not([hidden])", { timeout: 15000 });
await alice.click("#host button[type=submit]");
await alice.waitForFunction(() => window.hubStatus, null, { timeout: 60000 });
await alice.waitForTimeout(25000);
const bob = await open("Bob", 2, "vc1");
await bob.waitForSelector("#room-running:not([hidden])", { timeout: 15000 });
await bob.click("#room-join");
await bob.waitForTimeout(25000);

await key(bob, "Escape");
await shot(bob, "pause-1-menu"); // GAME MENU, without RESTART LEVEL
await key(bob, "ArrowDown");
await key(bob, "Enter");
await shot(bob, "pause-2-options");
await key(bob, "Escape");
await shot(bob, "pause-3-back"); // GAME MENU again
await key(bob, "Escape");
await bob.keyboard.down("w"); await bob.waitForTimeout(800); await bob.keyboard.up("w");
await shot(bob, "pause-4-resumed");

await key(bob, "Escape");
await key(bob, "ArrowDown");
await key(bob, "ArrowDown");
await key(bob, "Enter");
await shot(bob, "pause-5-confirm"); // "Are you sure you want to quit?"
await key(bob, "Enter");
await bob.waitForSelector("#lobby:not([hidden]) #room-running:not([hidden])", { timeout: 20000 });
await shot(bob, "pause-6-lobby");
await shot(alice, "pause-7-alice");
const state = await (await fetch(`${root}/state`)).json();
console.log("state:", JSON.stringify(state));
console.log("errors:", JSON.stringify(errors));
await b.close();
