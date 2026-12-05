import { chromium } from "playwright";
// Run with Playwright (see CLAUDE.md). Alice hosts in vc1 and Bob joins. Then Bob leaves the voice channel while his
// page stays open, as Discord can leave it: the bot must take him out of the game at once, not keep him as a ghost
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
const state = async () => (await fetch(`${root}/state`)).json();
const players = async () => Object.values(await state())[0]?.info?.players;

const alice = await open("Alice", 1, "vc1");
await alice.waitForSelector("#host:not([hidden])", { timeout: 15000 });
await alice.click("#host button[type=submit]");
await alice.waitForTimeout(25000);
const bob = await open("Bob", 2, "vc1");
await bob.waitForSelector("#room-running:not([hidden])", { timeout: 15000 });
await bob.click("#room-join");
await bob.waitForTimeout(25000);
// The server is asked for its players every 10 s
await bob.waitForTimeout(11000);
console.log("before:", JSON.stringify(await state()));
await shot(bob, "vl-bob-in-game");

const left = Date.now();
await fetch(`${root}/debug/leave-voice?id=2&room=vc1`, { method: "POST" });
await bob.waitForSelector("#ended:not([hidden])", { timeout: 5000 });
console.log("Bob sees:", await bob.evaluate(() => `${document.getElementById("ended-title").textContent} | ${document.getElementById("ended-detail").textContent}`));
await shot(bob, "vl-bob-ended");
// Within one query, well under net_messagetimeout (20 s): the goodbye dropped him
let n;
while (Date.now() - left < 15000) {
  await alice.waitForTimeout(1000);
  n = await players();
  if (n === 1) break;
}
console.log(`players after ${((Date.now() - left) / 1000).toFixed(1)} s:`, n, JSON.stringify(await state()));
await shot(alice, "vl-alice-after");
console.log(n === 1 ? "PASS" : "FAIL");
await b.close();
