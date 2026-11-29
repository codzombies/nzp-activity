// The JavaScript half of net_ws.c. The page hands the engine a bridge as Module.nzpNet (see cog web/net.js):
//   open() -> socket number, close(socket), send(socket, port, bytes) -> bool, recv(socket) -> {port, data} | null
// Without one (solo play) the UDP driver reports itself unavailable and the engine plays over its loopback driver.
addToLibrary({
  nzpnet_available: () => (Module.nzpNet && Module.nzpNet.ready() ? 1 : 0),

  nzpnet_open: () => (Module.nzpNet ? Module.nzpNet.open() : -1),

  nzpnet_close: (socket) => {
    if (Module.nzpNet) Module.nzpNet.close(socket);
  },

  nzpnet_send: (socket, port, data, length) => {
    if (!Module.nzpNet) return 0;
    // The bridge copies before it returns, so a view into the heap is safe here
    return Module.nzpNet.send(socket, port, HEAPU8.subarray(data, data + length)) ? length : 0;
  },

  nzpnet_recv: (socket, data, length, portOut) => {
    if (!Module.nzpNet) return 0;
    const packet = Module.nzpNet.recv(socket);
    if (!packet) return 0;
    const n = Math.min(length, packet.data.length);
    HEAPU8.set(packet.data.subarray(0, n), data);
    HEAP32[portOut >> 2] = packet.port;
    return n;
  },
});
