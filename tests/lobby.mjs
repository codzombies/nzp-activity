import { chromium } from "playwright";
// Run with Playwright (see CLAUDE.md). NZP_URL is the harness (tests/serve.py), OUT where screenshots go
const root = process.env.NZP_URL || "http://127.0.0.1:8770";
const OUT = process.env.OUT || ".";
const base = `${root}/games/nzportable/`;
const b = await chromium.launch({ args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--autoplay-policy=no-user-gesture-required"] });
const shot = (p, name) => p.screenshot({ path: `${OUT}/${name}.png` });
async function open(user, id, room) {
  const ctx = await b.newContext({ viewport: { width: 960, height: 540 } });
  const p = await ctx.newPage();
  const seen = new Set();
  p.on("console", (m) => { const t = m.text(); if (!seen.has(t) && !/GL emulation|WebGL|glShadeModel|glTexEnvf|ScriptProcessor|execing|"DEL"|gamma|autoexec/.test(t)) { seen.add(t); console.log(`[${user}] ${t}`); } });
  p.on("pageerror", (e) => console.log(`[${user}] pageerror`, e.message));
  await p.goto(`${base}?user=${user}&id=${id}&room=${room}`);
  return p;
}
const alice = await open("Alice", 1, "vc1");
await alice.waitForSelector("#host:not([hidden])", { timeout: 15000 });
await shot(alice, "lobby-alice");
await alice.click("#host button[type=submit]");
await alice.waitForFunction(() => window.hubStatus, null, { timeout: 60000 });
console.log("Alice status:", await alice.evaluate(() => window.hubStatus));
await alice.waitForTimeout(25000);
await shot(alice, "game-alice");

const bob = await open("Bob", 2, "vc1");
await bob.waitForSelector("#room-running:not([hidden])", { timeout: 15000 });
await shot(bob, "lobby-bob");
console.log("Bob sees:", await bob.evaluate(() => document.getElementById("room-detail").textContent + " | " + document.getElementById("room-players").textContent));
await bob.click("#room-join");
await bob.waitForTimeout(25000);
await shot(bob, "game-bob");
await bob.keyboard.down("w"); await bob.waitForTimeout(1500); await bob.keyboard.up("w");
await alice.waitForTimeout(1500);
await shot(alice, "game-alice-2"); await shot(bob, "game-bob-2");
const state = await (await fetch(`${root}/state`)).json();
console.log("state:", JSON.stringify(state));
// Carol in another room sees no game there
const carol = await open("Carol", 3, "vc2");
await carol.waitForSelector("#host:not([hidden])", { timeout: 15000 });
console.log("Carol (other room) sees the host form: ok");
await b.close();
