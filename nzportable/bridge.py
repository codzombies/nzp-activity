"""
Carries one player's game traffic between their browser and a co-op server on this machine.

The browser can't send UDP, so the engine's network driver (port/src/net_ws.c) puts each datagram in a binary
WebSocket frame:

    [virtual socket: 1 byte][port: 2 bytes, big endian][datagram]

Going up, the port is where the datagram is for; coming down, where it came from. Each virtual socket gets a real UDP
socket on 127.0.0.1, so the server sees each player's sockets as separate clients, as on a LAN. Port 0xFFFF going up
closes a virtual socket.

Each player's sockets use an address of their own in 127.0.0.0/8 (all of which is loopback on Linux). NetQuake's
server takes a connect request from an address it already has a player at for that player coming back after a crash,
and closes their session: with everyone on 127.0.0.1, each player who joined would drop another.

A player can only reach the co-op server: its listen port, and the ports it moves sessions to in CCREP_ACCEPT replies.
Anything else (another service on the bot's machine) is dropped both ways.

The connect handshake is the one exception to "everything over the WebSocket". NetQuake's client waits for the
server's answer in a loop that never returns to the browser, so a WebSocket message can't arrive during it. The page
sends that one request with a synchronous HTTP request instead (handshake()), which the bridge sends from the same
UDP socket and answers with the server's reply. Everything after it uses the WebSocket.
"""

import asyncio
import itertools
import logging
import secrets
import typing as t

from aiohttp import WSMsgType, web

from .netquake import (
    CCREP_ACCEPT,
    CCREP_REJECT,
    accepted_port,
    control_command,
    disconnect_datagram,
    unreliable_sequence,
)

log = logging.getLogger("red.nzportable.bridge")

CLOSE_PORT = 0xFFFF
# Close code for a relay whose server quit at the end of its game (sv_gameover_quit): the page returns to its lobby
GAME_OVER = 4001
# Close code for a player the bot took out of the game because they left the game's voice channel
LEFT_VOICE = 4002
# NetQuake's largest datagram is well under this
MAX_DATAGRAM = 8192
# Sockets one player may open. The engine uses two: one for the connection, one it keeps for server queries
MAX_SOCKETS = 8
# Datagrams waiting to go down to a slow player. UDP would drop them too: the game recovers
MAX_QUEUED = 512


_hosts = itertools.count()


def _next_host() -> str:
    """A loopback address for the next player: 127.100.0.1 onward, skipping .0 and .255 (and 127.0.0.1, the server's)"""
    n = next(_hosts) % (100 * 254 * 254)
    return f"127.{100 + n // (254 * 254)}.{n // 254 % 254 + 1}.{n % 254 + 1}"


class _Socket(asyncio.DatagramProtocol):
    def __init__(self, relay: "Relay", number: int):
        self.relay, self.number = relay, number
        self.transport: asyncio.DatagramTransport | None = None

    def connection_made(self, transport) -> None:
        self.transport = transport

    def datagram_received(self, data: bytes, addr) -> None:
        self.relay.from_server(self.number, data, addr)

    def error_received(self, exc: Exception) -> None:
        # A server that just stopped answers with ICMP "port unreachable": the client times out on its own
        log.debug("UDP error on a bridge socket: %s", exc)


class Relay:
    def __init__(self, ws: web.WebSocketResponse, server_port: int, user_id: int = 0, from_room: bool = True):
        self.ws = ws
        self.server_port = server_port
        # The Discord user it carries, and whether they opened it from the game's own room (not from an invite)
        self.user_id = user_id
        self.from_room = from_room
        # Names this relay for its handshake requests, which carry no login: only the page that opened it knows it
        self.id = secrets.token_urlsafe(18)
        self.allowed = {server_port}
        self.host = _next_host()
        self.sockets: dict[int, _Socket] = {}
        self.down: asyncio.Queue[bytes] = asyncio.Queue(MAX_QUEUED)
        # Handshake replies someone waits for, by (virtual socket, server port)
        self.waiting: dict[tuple[int, int], asyncio.Future] = {}
        self.packets_up = 0
        self.packets_down = 0
        # The WebSocket's close code when the server stops: GAME_OVER tells the page to go back to its lobby
        self.close_code = 1000
        # Game sessions: virtual socket -> the port the server moved it to, and the next unreliable sequence number
        # each one would send, so the relay can say goodbye for a player who went without (goodbye())
        self.sessions: dict[int, int] = {}
        self.sequences: dict[int, int] = {}
        # Set by end(): the cog takes the player out
        self.ending = asyncio.Event()

    def from_server(self, number: int, data: bytes, addr: tuple) -> None:
        host, port = addr[0], addr[1]
        if host != "127.0.0.1" or port not in self.allowed:
            return
        if port == self.server_port:
            moved = accepted_port(data)
            if moved is not None:
                self.allowed.add(moved)
                self.sessions[number] = moved
                self.sequences.pop(number, None)
            waiter = self.waiting.get((number, port))
            if waiter is not None and not waiter.done() and control_command(data) in (CCREP_ACCEPT, CCREP_REJECT):
                # The page is blocked on this answer in handshake(): it gets it there, not twice
                waiter.set_result(data)
                return
        try:
            self.down.put_nowait(bytes([number]) + port.to_bytes(2, "big") + data)
        except asyncio.QueueFull:
            pass

    async def _socket(self, number: int) -> _Socket | None:
        sock = self.sockets.get(number)
        if sock is not None:
            return sock
        if len(self.sockets) >= MAX_SOCKETS:
            return None
        loop = asyncio.get_running_loop()
        _, sock = await loop.create_datagram_endpoint(lambda: _Socket(self, number), local_addr=(self.host, 0))
        self.sockets[number] = sock
        return sock

    async def handshake(self, number: int, port: int, packet: bytes, timeout: float = 2.0) -> bytes | None:
        """
        Send a connect request from virtual socket `number` and wait for the server's accept or reject, for the
        page's synchronous handshake request. None when the server doesn't answer in time
        """
        if port != self.server_port or not packet or len(packet) > MAX_DATAGRAM:
            return None
        sock = await self._socket(number)
        if sock is None or sock.transport is None:
            return None
        key = (number, port)
        previous = self.waiting.get(key)
        if previous is not None and not previous.done():
            previous.cancel()
        waiter = self.waiting[key] = asyncio.get_running_loop().create_future()
        try:
            sock.transport.sendto(packet, ("127.0.0.1", port))
            self.packets_up += 1
            return await asyncio.wait_for(waiter, timeout)
        except (TimeoutError, asyncio.CancelledError):
            return None
        finally:
            if self.waiting.get(key) is waiter:
                del self.waiting[key]

    def end(self, code: int) -> None:
        """Take the player out of the game: the server drops them now (goodbye), and the page hears `code`"""
        self.close_code = code
        self.ending.set()

    def goodbye(self) -> None:
        """
        Tell the server the player left, as their engine would when quitting. A browser that closed, or a page that
        stays open after its player left the voice channel, would otherwise keep the player in the game: until
        net_messagetimeout for a closed one, for good for one still running. After a player's own disconnect this
        reaches a closed session, and nothing happens
        """
        for number, port in self.sessions.items():
            sock = self.sockets.get(number)
            if sock is None or sock.transport is None:
                continue
            sequence = self.sequences.get(number, 0)
            # Three, like the engine's own CL_Disconnect: the first one does it, the others find the session gone
            for i in range(3):
                sock.transport.sendto(disconnect_datagram(sequence + i), ("127.0.0.1", port))

    def _close_socket(self, number: int) -> None:
        sock = self.sockets.pop(number, None)
        if sock is not None and sock.transport is not None:
            sock.transport.close()

    async def _send_down(self) -> None:
        while True:
            frame = await self.down.get()
            await self.ws.send_bytes(frame)
            self.packets_down += 1

    async def run(self, stop: asyncio.Event | None = None) -> None:
        """Relay until the browser goes away (or `stop` is set, when the server stops)"""
        sender = asyncio.create_task(self._send_down())
        stopper = asyncio.create_task(stop.wait()) if stop is not None else None
        ender = asyncio.create_task(self.ending.wait())
        try:
            while True:
                receive = asyncio.ensure_future(self.ws.receive())
                waiting: set[asyncio.Future] = {receive, sender, ender}
                if stopper is not None:
                    waiting.add(stopper)
                done, _ = await asyncio.wait(waiting, return_when=asyncio.FIRST_COMPLETED)
                if receive not in done:
                    receive.cancel()
                    break
                msg = receive.result()
                if msg.type in (WSMsgType.CLOSE, WSMsgType.CLOSING, WSMsgType.CLOSED, WSMsgType.ERROR):
                    break
                if msg.type != WSMsgType.BINARY:
                    continue
                frame: bytes = msg.data
                if len(frame) < 3 or len(frame) > MAX_DATAGRAM + 3:
                    continue
                number, port = frame[0], int.from_bytes(frame[1:3], "big")
                if port == CLOSE_PORT:
                    self._close_socket(number)
                    continue
                if port not in self.allowed:
                    continue
                if self.sessions.get(number) == port:
                    sequence = unreliable_sequence(frame[3:])
                    if sequence is not None:
                        self.sequences[number] = sequence + 1
                sock = await self._socket(number)
                if sock is not None and sock.transport is not None:
                    sock.transport.sendto(frame[3:], ("127.0.0.1", port))
                    self.packets_up += 1
        finally:
            # The server's stop ends every session at once. Otherwise the player went, one way or another
            if stop is None or not stop.is_set():
                self.goodbye()
            for task in (sender, stopper, ender):
                if task is None:
                    continue
                if task.done() and not task.cancelled() and task.exception() is not None:
                    # Sending to a browser that already went away: nothing more to do for it
                    log.debug("Bridge stopped sending: %r", task.exception())
                task.cancel()
            for number in list(self.sockets):
                self._close_socket(number)
            if not self.ws.closed:
                await self.ws.close(code=self.close_code)


async def first_text(ws: web.WebSocketResponse, timeout: float = 10.0) -> str | None:
    """The browser's first message, which carries its ticket. None when it sends nothing usable in time"""
    try:
        msg = await ws.receive(timeout=timeout)
    except TimeoutError:
        return None
    if msg.type != WSMsgType.TEXT or len(msg.data) > 256:
        return None
    return t.cast(str, msg.data)
