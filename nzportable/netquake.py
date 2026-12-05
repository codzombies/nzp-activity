"""
The few parts of NetQuake's connection protocol the cog needs: reading a server's accept reply (to learn the port a
player's session moved to) and asking a co-op server for its map and players.

Control packets start with a big-endian long, NETFLAG_CTL | packet length, then a command byte. Integers inside are
little-endian; strings end in a zero byte. See vril-engine/source/platform/sdl/net.h and net_dgrm.c.
"""

import asyncio
import struct
from dataclasses import dataclass, field

NETFLAG_CTL = 0x80000000
NETFLAG_UNRELIABLE = 0x00100000
NETFLAG_LENGTH_MASK = 0x0000FFFF
NET_HEADERSIZE = 8
NET_PROTOCOL_VERSION = 3
# A client message saying it is leaving (protocol.h)
CLC_DISCONNECT = 2

CCREQ_SERVER_INFO = 0x02
CCREQ_CONNECT = 0x01
CCREQ_PLAYER_INFO = 0x03
CCREP_ACCEPT = 0x81
CCREP_REJECT = 0x82
CCREP_SERVER_INFO = 0x83
CCREP_PLAYER_INFO = 0x84


def control_packet(command: int, body: bytes) -> bytes:
    length = 4 + 1 + len(body)
    return struct.pack(">I", NETFLAG_CTL | length) + bytes([command]) + body


def control_command(packet: bytes) -> int | None:
    """The command byte of a control packet, or None for a game packet or a malformed one"""
    if len(packet) < 5:
        return None
    (header,) = struct.unpack_from(">I", packet)
    if header & NETFLAG_CTL == 0 or (header & NETFLAG_LENGTH_MASK) != len(packet):
        return None
    return packet[4]


def accepted_port(packet: bytes) -> int | None:
    """The port a server's CCREP_ACCEPT moves the player's session to, or None for any other packet"""
    if control_command(packet) != CCREP_ACCEPT or len(packet) < 9:
        return None
    (port,) = struct.unpack_from("<i", packet, 5)
    return port if 0 < port < 65536 else None


def unreliable_sequence(packet: bytes) -> int | None:
    """The sequence number of a game session's unreliable datagram, or None for any other packet"""
    if len(packet) < NET_HEADERSIZE:
        return None
    header, sequence = struct.unpack_from(">II", packet)
    if header & NETFLAG_CTL or not header & NETFLAG_UNRELIABLE:
        return None
    return sequence


def disconnect_datagram(sequence: int) -> bytes:
    """
    What a client sends when it leaves a game: an unreliable datagram holding clc_disconnect. The server drops the
    player as soon as it reads it, if it comes from the player's address with a sequence number no older than the
    last one (Datagram_GetMessage, SV_ReadClientMessage)
    """
    body = bytes([CLC_DISCONNECT])
    return struct.pack(">II", NETFLAG_UNRELIABLE | (NET_HEADERSIZE + len(body)), sequence & 0xFFFFFFFF) + body


class Reader:
    def __init__(self, data: bytes, at: int = 5):
        self.data, self.at = data, at

    def byte(self) -> int:
        value = self.data[self.at]
        self.at += 1
        return value

    def long(self) -> int:
        (value,) = struct.unpack_from("<i", self.data, self.at)
        self.at += 4
        return value

    def string(self) -> str:
        end = self.data.index(0, self.at)
        value = self.data[self.at : end].decode("latin-1")
        self.at = end + 1
        return value


@dataclass
class ServerInfo:
    map: str
    players: int
    max_players: int
    names: list[str] = field(default_factory=list)


class _Query(asyncio.DatagramProtocol):
    def __init__(self):
        self.replies: asyncio.Queue[bytes] = asyncio.Queue()

    def datagram_received(self, data: bytes, addr) -> None:
        self.replies.put_nowait(data)


async def _ask(transport: asyncio.DatagramTransport, proto: _Query, port: int, found: list[ServerInfo]) -> None:
    target = ("127.0.0.1", port)
    transport.sendto(control_packet(CCREQ_SERVER_INFO, b"QUAKE\0" + bytes([NET_PROTOCOL_VERSION])), target)
    while not found:
        reply = await proto.replies.get()
        if control_command(reply) == CCREP_SERVER_INFO:
            r = Reader(reply)
            r.string()  # the server's address
            r.string()  # hostname
            found.append(ServerInfo(map=r.string(), players=r.byte(), max_players=r.byte()))
    info = found[0]
    for number in range(info.players):
        transport.sendto(control_packet(CCREQ_PLAYER_INFO, bytes([number])), target)
        while True:
            reply = await proto.replies.get()
            if control_command(reply) == CCREP_PLAYER_INFO:
                r = Reader(reply)
                r.byte()
                info.names.append(r.string())
                break


async def query(port: int, timeout: float = 1.0) -> ServerInfo | None:
    """
    Ask the co-op server on 127.0.0.1:port for its map and players. None when it doesn't answer in time (a server
    still loading its map doesn't). When the player names are slow, the info comes back without them
    """
    loop = asyncio.get_running_loop()
    transport, proto = await loop.create_datagram_endpoint(_Query, local_addr=("127.0.0.1", 0))
    found: list[ServerInfo] = []
    try:
        await asyncio.wait_for(_ask(transport, proto, port, found), timeout)
    except (TimeoutError, IndexError, ValueError, struct.error):
        pass
    finally:
        transport.close()
    return found[0] if found else None
