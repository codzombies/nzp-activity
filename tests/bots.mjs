import { chromium } from "playwright";
// Run with Playwright (see CLAUDE.md). Alice hosts with 3 bots, which must join her squad. Then Bob, Carol and Dave
// fill the 4 player places: bots take none, and the server's player query must keep listing people only. Last, Alice
// leaves: the bots' squad goes on for the others
const root = process.env.NZP_URL || "http://127.0.0.1:8770";
const OUT = process.env.OUT || ".";
const b = await chromium.launch({ args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist", "--autoplay-policy=no-user-gesture-required"] });
const shot = (p, name) => p.screenshot({ path: `${OUT}/${name}.png` });
const errors = [];
const joined = new Set();
async function open(user, id, width, height) {
  const p = await (await b.newContext({ viewport: { width, height } })).newPage();
  p.on("pageerror", (e) => errors.push(`${user}: ${e.message}`));
  p.on("console", (m) => { const t = m.text(); if (user === "Alice" && /joined the squad/.test(t)) joined.add(t.trim()); });
  await p.goto(`${root}/games/nzportable/?user=${user}&id=${id}&room=vc1`);
  return p;
}
const room = async () => (await (await fetch(`${root}/state`)).json()).vc1;
async function check(what, ok, detail) {
  console.log(ok ? "ok  " : "FAIL", what, detail ?? "");
  if (!ok) process.exitCode = 1;
}
const alice = await open("Alice", 1, 960, 540);
await alice.waitForSelector("#host:not([hidden])", { timeout: 15000 });
await alice.selectOption("#host-bots", "3");
await shot(alice, "bots-1-lobby");
await alice.click("#host button[type=submit]");
await alice.waitForFunction(() => window.hubStatus, null, { timeout: 60000 });
await alice.waitForTimeout(20000);
await shot(alice, "bots-2-alice");
check("3 bots joined", joined.size === 3, [...joined].join(" / "));

// Small pages: four software-rendered games are heavy
const others = [];
for (const [i, name] of ["Bob", "Carol", "Dave"].entries()) {
  const p = await open(name, i + 2, 480, 270);
  await p.waitForSelector("#room-running:not([hidden])", { timeout: 15000 });
  if (i === 0) {
    const text = await p.textContent("#room-players");
    check("the lobby shows the bots", text === "1/4 players + 3 bots: Alice", text);
  }
  await p.click("#room-join");
  await p.waitForFunction(() => window.hubStatus, null, { timeout: 60000 });
  others.push(p);
}
await alice.waitForTimeout(12000);
let r = await room();
check("4 people in the game", r?.info.players === 4 && r.info.names.length === 4, JSON.stringify(r?.info));
await alice.keyboard.down("Tab"); await alice.waitForTimeout(400); await shot(alice, "bots-3-scoreboard"); await alice.keyboard.up("Tab");
await shot(others[2], "bots-3-dave");

await alice.close();
await others[0].waitForTimeout(14000);
r = await room();
check("the game goes on without its host", r?.info.players === 3 && r.info.names.length === 3, JSON.stringify(r?.info));
await shot(others[0], "bots-4-bob");
check("no page errors", !errors.length, JSON.stringify(errors));
await b.close();
