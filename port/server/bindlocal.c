/*
Copyright (C) 2026 NZ:P Activity contributors

This program is free software; you can redistribute it and/or
modify it under the terms of the GNU General Public License
as published by the Free Software Foundation; either version 2
of the License, or (at your option) any later version.

See the GNU General Public License for more details.
*/
// bindlocal.c -- keeps a co-op server reachable only from the bot's own machine.
//
// Upstream's dedicated server binds its UDP sockets to every network interface. The cog starts it with this library
// in LD_PRELOAD, which turns a bind to "any address" into a bind to 127.0.0.1. So only the bot's WebSocket bridge,
// which checks each player's Discord login, can reach it, even on a host with no firewall.
//
//   cc -shared -fPIC -O2 -o libbindlocal.so bindlocal.c -ldl

#define _GNU_SOURCE
#include <dlfcn.h>
#include <netinet/in.h>
#include <string.h>
#include <sys/socket.h>

typedef int (*bind_fn)(int, const struct sockaddr *, socklen_t);

int bind(int fd, const struct sockaddr *addr, socklen_t len)
{
	static bind_fn real_bind;
	struct sockaddr_in local;

	if (!real_bind)
		real_bind = (bind_fn)dlsym(RTLD_NEXT, "bind");
	if (addr && addr->sa_family == AF_INET && len >= (socklen_t)sizeof(local)) {
		memcpy(&local, addr, sizeof(local));
		if (local.sin_addr.s_addr == htonl(INADDR_ANY)) {
			local.sin_addr.s_addr = htonl(INADDR_LOOPBACK);
			return real_bind(fd, (const struct sockaddr *)&local, sizeof(local));
		}
	}
	return real_bind(fd, addr, len);
}
