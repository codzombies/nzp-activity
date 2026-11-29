// A stand-in for ActivityHub's page helper. Who the player is comes from the page address: ?user=Alice&id=1&room=vc1
const q = new URLSearchParams(location.search);

export class HubError extends Error {}

export function backToMenu() {
  location.reload();
}

export async function connect() {
  const user = q.get("user") || "Alice";
  const player = { id: q.get("id") || "1", username: user, displayName: user, guildId: "100", guildName: "Test" };
  const headers = { "Content-Type": "application/json", "X-User": user, "X-Id": player.id, "X-Room": q.get("room") || "vc1" };
  return {
    offline: false,
    platform: "desktop",
    player,
    discord: null,
    people: [],
    follow: null,
    async api(name, data = {}) {
      const r = await fetch(`/games/nzportable/api/${name}`, { method: "POST", headers, body: JSON.stringify(data) });
      const reply = await r.json();
      if (!r.ok) throw new HubError(reply.error || `HTTP ${r.status}`);
      return reply;
    },
    status(text) {
      window.hubStatus = text;
    },
    busy(on) {
      window.hubBusy = on;
    },
    stat() {},
    onPeople() {
      return () => {};
    },
    backToMenu,
  };
}
