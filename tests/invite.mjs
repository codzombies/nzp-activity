import { chromium } from "playwright";
// Run with Playwright (see CLAUDE.md). NZP_URL is the harness (tests/serve.py), OUT where screenshots go
const root = process.env.NZP_URL || "http://127.0.0.1:8770";
const OUT = process.env.OUT || ".";
const base = `${root}/games/nzportable/`;
const b = await chromium.launch({ args: ["--use-angle=swiftshader", "--enable-unsafe-swiftshader", "--ignore-gpu-blocklist"] });
async function open(user, id, room) {
  const p = await (await b.newContext({ viewport: { width: 960, height: 540 } })).newPage();
  p.on("pageerror", (e) => console.log(`[${user}] pageerror`, e.message));
  p.on("console", (m) => { if (/accepted|joined|error|Error/.test(m.text())) console.log(`[${user}] ${m.text()}`); });
  await p.goto(`${base}?user=${user}&id=${id}&room=${room}`);
  return p;
}
const api = (user, id, room, name, data = {}) =>
  fetch(`${root}/games/nzportable/api/${name}`, { method: "POST", headers: { "Content-Type": "application/json", "X-User": user, "X-Id": String(id), "X-Room": room }, body: JSON.stringify(data) }).then(async (r) => [r.status, await r.json()]);

// Alice hosts in vc1 through the API, the way the lobby does
console.log("host:", JSON.stringify(await api("Alice", 1, "vc1", "host", { map: "ndu", gamemode: 0, difficulty: 1 })));
// Unknown map, bad mode: refused
console.log("bad map:", JSON.stringify(await api("Alice", 1, "vc1", "host", { map: "../etc", gamemode: 0, difficulty: 0 })));
// Carol, in a text channel's Activity (room tc1), pressed Join on an invite to vc1
await fetch(`${root}/debug/invite?id=3&room=vc1`, { method: "POST" });
const carol = await open("Carol", 3, "tc1");
await carol.waitForSelector("#invite-card:not([hidden])", { timeout: 15000 });
await carol.screenshot({ path: `${OUT}/invite-carol.png` });
console.log("Carol sees:", await carol.evaluate(() => document.getElementById("invite-title").textContent + " | " + document.getElementById("invite-detail").textContent));
await carol.click("#invite-join");
await carol.waitForTimeout(25000);
await carol.screenshot({ path: `${OUT}/invite-carol-game.png` });
console.log("state:", JSON.stringify(await (await fetch(`${root}/state`)).json()));
// Dave (another room, no invite) can't take a ticket for vc1's game; Bob in vc1 can't end Alice's game
console.log("dave join:", JSON.stringify(await api("Dave", 4, "vc9", "join", { target: "invite" })));
console.log("bob stop:", JSON.stringify(await api("Bob", 2, "vc1", "stop")));
console.log("alice stop:", JSON.stringify(await api("Alice", 1, "vc1", "stop")));
await carol.waitForSelector("#ended:not([hidden])", { timeout: 15000 });
console.log("Carol after stop:", await carol.evaluate(() => document.getElementById("ended-title").textContent));
console.log("state after stop:", JSON.stringify(await (await fetch(`${root}/state`)).json()));
await b.close();
