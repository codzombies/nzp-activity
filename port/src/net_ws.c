/*
Copyright (C) 1996-1997 Id Software, Inc.
Copyright (C) 2026 NZ:P Activity contributors

This program is free software; you can redistribute it and/or
modify it under the terms of the GNU General Public License
as published by the Free Software Foundation; either version 2
of the License, or (at your option) any later version.

See the GNU General Public License for more details.
*/
// net_ws.c -- the UDP lan driver for the browser build.
//
// Browsers can't send UDP, and Discord Activities also block WebRTC. So each datagram rides one binary frame on a
// single WebSocket to the bot, which sends it on as real UDP to the co-op server on the bot's machine:
//
//   frame = [virtual socket: u8][remote port: u16, big endian][datagram bytes]
//
// The remote host is always the bot's co-op server, so only the port travels. That keeps NetQuake's handshake intact:
// the server answers a connect from its listen port with CCREP_ACCEPT naming a fresh port, and the client switches
// to it like it would on a LAN. The JavaScript half is in library_nzpnet.js.

// Built from the vril-engine folder, with its -Isource
#include "nzportable_def.h"
#include "platform/sdl/net_udp.h"
#include "coop_room.h"

#include <emscripten.h>
#include <netinet/in.h>
#include <arpa/inet.h>

extern cvar_t hostname;

// From library_nzpnet.js
extern int nzpnet_available(void);
extern int nzpnet_open(void);
extern void nzpnet_close(int socket);
extern int nzpnet_send(int socket, int port, const byte *data, int length);
extern int nzpnet_recv(int socket, byte *data, int length, int *port);

#define LOOPBACK_ADDRESS 0x7f000001u

static int net_controlsocket = -1;

// "nzp_join": connect to the co-op server the page's bridge leads to (the port comes from -port).
// Upstream's map command takes the menu down before it loads (key_dest = key_game), but connect doesn't. Connecting
// from the main menu then redraws the menu while the client loads the server's map, after its textures were reset,
// and Hyena_BindTexture stops the engine. So this takes the menu down first, like map does
static void WS_Join_f (void)
{
	key_dest = key_game;
	Cbuf_InsertText ("connect coop\n");
}

static void WS_FillAddress(struct qsockaddr *addr, int port)
{
	Q_memset(addr, 0, sizeof(*addr));
	addr->sa_family = AF_INET;
	((struct sockaddr_in *)addr)->sin_addr.s_addr = htonl(LOOPBACK_ADDRESS);
	((struct sockaddr_in *)addr)->sin_port = htons((unsigned short)port);
}

int UDP_Init (void)
{
	if (COM_CheckParm ("-noudp") || !nzpnet_available())
		return -1;

	if (strcmp(hostname.string, "UNNAMED") == 0)
		Cvar_Set ("hostname", "discord");

	if ((net_controlsocket = UDP_OpenSocket (0)) == -1)
		return -1;

	Q_strcpy(my_tcpip_address, "127.0.0.1");
	Cmd_AddCommand ("nzp_join", WS_Join_f);
	Con_Printf("WebSocket UDP bridge initialized\n");
	tcpipAvailable = true;
	return net_controlsocket;
}

void UDP_Shutdown (void)
{
	if (net_controlsocket != -1)
		UDP_CloseSocket (net_controlsocket);
	net_controlsocket = -1;
}

// The browser is only ever a client: the co-op server runs on the bot's machine
void UDP_Listen (qboolean state)
{
	(void)state;
}

// Upstream's LAN co-op rooms hand their socket to the server they start. A browser never starts one
qboolean UDP_AdoptListener (int socket)
{
	(void)socket;
	return false;
}

int UDP_OpenSocket (int port)
{
	(void)port;
	return nzpnet_open();
}

int UDP_CloseSocket (int socket)
{
	nzpnet_close(socket);
	return 0;
}

int UDP_Connect (int socket, struct qsockaddr *addr)
{
	(void)socket;
	(void)addr;
	return 0;
}

int UDP_CheckNewConnections (void)
{
	return -1;
}

int UDP_Read (int socket, byte *buf, int len, struct qsockaddr *addr)
{
	int port = 0;
	int ret = nzpnet_recv(socket, buf, len, &port);

	if (ret <= 0)
		return 0;
	WS_FillAddress(addr, port);
	return ret;
}

// net_dgrm.c passes packets for upstream's LAN co-op rooms on to them. Web builds leave those rooms out
// (MENU_COOPERATIVE in menu_defs.h), and a browser never listens, so there is nothing to answer
qboolean NET_RoomHandleListenerPacket (net_landriver_t *driver, int socket, const byte *data, int size, struct qsockaddr *address)
{
	(void)driver;
	(void)socket;
	(void)data;
	(void)size;
	(void)address;
	return false;
}

// No LAN to search from a browser
int UDP_Broadcast (int socket, byte *buf, int len)
{
	(void)socket;
	(void)buf;
	(void)len;
	return 0;
}

int UDP_Write (int socket, byte *buf, int len, struct qsockaddr *addr)
{
	int port = ntohs(((struct sockaddr_in *)addr)->sin_port);

	return nzpnet_send(socket, port, buf, len);
}

char *UDP_AddrToString (struct qsockaddr *addr)
{
	static char buffer[22];
	unsigned int haddr = ntohl(((struct sockaddr_in *)addr)->sin_addr.s_addr);

	sprintf(buffer, "%d.%d.%d.%d:%d", (haddr >> 24) & 0xff, (haddr >> 16) & 0xff, (haddr >> 8) & 0xff, haddr & 0xff,
		ntohs(((struct sockaddr_in *)addr)->sin_port));
	return buffer;
}

// Any address names the bot's co-op server; only the port matters
int UDP_StringToAddr (char *string, struct qsockaddr *addr)
{
	const char *colon = Q_strrchr(string, ':');

	WS_FillAddress(addr, colon ? Q_atoi((char *)colon + 1) : net_hostport);
	return 0;
}

int UDP_GetSocketAddr (int socket, struct qsockaddr *addr)
{
	(void)socket;
	WS_FillAddress(addr, 0);
	return 0;
}

int UDP_GetNameFromAddr (struct qsockaddr *addr, char *name)
{
	Q_strcpy (name, UDP_AddrToString (addr));
	return 0;
}

int UDP_GetAddrFromName (char *name, struct qsockaddr *addr)
{
	return UDP_StringToAddr (name, addr);
}

int UDP_AddrCompare (struct qsockaddr *addr1, struct qsockaddr *addr2)
{
	if (addr1->sa_family != addr2->sa_family)
		return -1;
	if (((struct sockaddr_in *)addr1)->sin_addr.s_addr != ((struct sockaddr_in *)addr2)->sin_addr.s_addr)
		return -1;
	if (((struct sockaddr_in *)addr1)->sin_port != ((struct sockaddr_in *)addr2)->sin_port)
		return 1;
	return 0;
}

int UDP_GetSocketPort (struct qsockaddr *addr)
{
	return ntohs(((struct sockaddr_in *)addr)->sin_port);
}

int UDP_SetSocketPort (struct qsockaddr *addr, int port)
{
	((struct sockaddr_in *)addr)->sin_port = htons((unsigned short)port);
	return 0;
}
