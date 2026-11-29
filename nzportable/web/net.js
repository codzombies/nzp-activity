// The page's half of the co-op connection: one binary WebSocket to the bot, which carries the engine's UDP
// datagrams to the co-op server (see the cog's bridge.py, and port/src/net_ws.c for the engine's side).
//
//   frame = [virtual socket: u8][port: u16, big endian][datagram]
//
// The engine reaches it as Module.nzpNet, through the calls in port/js/library_nzpnet.js.
//
// One packet doesn't use the WebSocket: the connect request. NetQuake's client waits for its answer in a loop that
// never gives the browser a turn, so no WebSocket message could arrive during it. That request goes out as a
// synchronous HTTP request to the bridge (bridge.py, Relay.handshake), whose answer is waiting in the socket's queue
// by the time the engine reads it.

const CLOSE_PORT = 0xffff;
const MAX_QUEUED = 512;
const NETFLAG_CTL = 0x80;
const CCREQ_CONNECT = 0x01;

function isConnectRequest(data) {
  return data.length > 4 && (data[0] & NETFLAG_CTL) !== 0 && data[4] === CCREQ_CONNECT;
}

export class NetBridge {
  /**
   * Opens the connection and proves who the player is with the one-time ticket the "join" action gave.
   * @param {string} url  The bridge's WebSocket address
   * @param {string} handshakeURL  Where the connect request goes (see above)
   * @param {string} ticket
   * @param {(code: number) => void} onClose  Runs once if the connection drops after it opened
   */
  static open(url, handshakeURL, ticket, onClose) {
    return new Promise((resolve, reject) => {
      const ws = new WebSocket(url);
      ws.binaryType = "arraybuffer";
      let opened = false;
      ws.addEventListener("open", () => ws.send(ticket));
      ws.addEventListener("message", (event) => {
        if (opened || typeof event.data !== "string") return;
        // "ok <relay id>": the id names this connection to the handshake request
        if (event.data.startsWith("ok ")) {
          opened = true;
          resolve(new NetBridge(ws, `${handshakeURL}?relay=${encodeURIComponent(event.data.slice(3))}`, onClose));
        } else {
          reject(new Error(event.data));
          ws.close();
        }
      });
      ws.addEventListener("close", (event) => {
        if (!opened) reject(new Error(`Couldn't reach the co-op server (${event.code}).`));
      });
    });
  }

  constructor(ws, handshakeURL, onClose) {
    this.ws = ws;
    this.handshakeURL = handshakeURL;
    this.queues = new Map();
    this.next = 1;
    ws.addEventListener("message", (event) => {
      if (!(event.data instanceof ArrayBuffer) || event.data.byteLength < 3) return;
      const frame = new Uint8Array(event.data);
      const queue = this.queues.get(frame[0]);
      if (!queue) return;
      if (queue.length >= MAX_QUEUED) queue.shift();
      queue.push({ port: (frame[1] << 8) | frame[2], data: frame.subarray(3) });
    });
    ws.addEventListener("close", (event) => onClose(event.code));
  }

  ready() {
    return this.ws.readyState === WebSocket.OPEN;
  }

  open() {
    // Virtual socket numbers are one byte; reuse freed ones
    for (let tries = 0; tries < 255; tries++) {
      const number = this.next;
      this.next = (this.next % 255) + 1;
      if (!this.queues.has(number)) {
        this.queues.set(number, []);
        return number;
      }
    }
    return -1;
  }

  close(socket) {
    if (!this.queues.delete(socket)) return;
    this.sendFrame(socket, CLOSE_PORT, new Uint8Array(0));
  }

  send(socket, port, data) {
    if (isConnectRequest(data) && this.handshake(socket, port, data)) return true;
    return this.sendFrame(socket, port, data);
  }

  // The connect request, sent and answered while the engine waits (see the top of this file)
  handshake(socket, port, data) {
    const queue = this.queues.get(socket);
    if (!queue || !this.ready()) return false;
    try {
      const xhr = new XMLHttpRequest();
      xhr.open("POST", `${this.handshakeURL}&socket=${socket}&port=${port}`, false);
      // A synchronous request can't ask for an ArrayBuffer: this keeps each byte as one character instead
      xhr.overrideMimeType("text/plain; charset=x-user-defined");
      xhr.send(data.slice());
      if (xhr.status !== 200) return false;
      const text = xhr.responseText;
      const reply = new Uint8Array(text.length);
      for (let i = 0; i < text.length; i++) reply[i] = text.charCodeAt(i) & 0xff;
      queue.push({ port, data: reply });
      return true;
    } catch (e) {
      // Fall back to the WebSocket: the answer then arrives too late for this try, and the engine tries again
      console.warn("NZ:P: the connect handshake request failed", e);
      return false;
    }
  }

  sendFrame(socket, port, data) {
    if (!this.ready()) return false;
    const frame = new Uint8Array(3 + data.length);
    frame[0] = socket;
    frame[1] = port >> 8;
    frame[2] = port & 0xff;
    frame.set(data, 3);
    this.ws.send(frame);
    return true;
  }

  recv(socket) {
    const queue = this.queues.get(socket);
    return queue && queue.length ? queue.shift() : null;
  }

  disconnect() {
    this.ws.close(1000);
  }
}

/**
 * The bridge's addresses: the game's raw routes, beside its file folder. The hub's <base> tag points relative paths
 * at that folder, so "../raw/" reaches the routes through whatever address the page came from (Discord's proxy)
 */
export function bridgeURLs() {
  const socket = new URL("../raw/net", document.baseURI);
  socket.protocol = socket.protocol === "https:" ? "wss:" : "ws:";
  return { socket: socket.href, handshake: new URL("../raw/handshake", document.baseURI).href };
}
