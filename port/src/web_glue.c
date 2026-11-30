/*
Copyright (C) 2026 NZ:P Activity contributors

This program is free software; you can redistribute it and/or
modify it under the terms of the GNU General Public License
as published by the Free Software Foundation; either version 2
of the License, or (at your option) any later version.

See the GNU General Public License for more details.
*/
// web_glue.c -- what the browser build adds around the unchanged SDL platform code.
//
// Upstream's main() in sys_sdl.c runs `while (sdl_running) { Host_Frame(); music_update(); }`, which would never
// give the browser a turn. The browser build's music_update (web_music.c) ends by calling nzp_wait_frame, which
// waits for the next animation frame. With -sASYNCIFY that wait unwinds to the browser, so upstream's loop runs as
// it is: only main, music_update and nzp_wait_frame are instrumented.

#include "nzportable_def.h"

#include <SDL.h>
#include <emscripten.h>

// gl_vidsdl.c asks for a desktop OpenGL 2.1 compatibility context, which WebGL can't give. Makefile.web builds it
// with SDL_GL_SetAttribute renamed to this, which drops the version and profile requests and passes the rest on.
// What's left gets WebGL 1, which Emscripten's fixed-function emulation draws upstream's GL code with
int nzp_SDL_GL_SetAttribute(SDL_GLattr attr, int value)
{
	switch (attr) {
	case SDL_GL_CONTEXT_MAJOR_VERSION:
	case SDL_GL_CONTEXT_MINOR_VERSION:
	case SDL_GL_CONTEXT_PROFILE_MASK:
		return 0;
	default:
		return SDL_GL_SetAttribute(attr, value);
	}
}

// Module.nzpWaitFrame (pre.js) resolves on the next animation frame, or on a timer while the tab is hidden so a
// co-op connection keeps answering the server
EM_ASYNC_JS(void, nzp_wait_frame, (void), {
	await Module.nzpWaitFrame();
});

// For the page: run console commands, like "disconnect" before going back to the lobby
EMSCRIPTEN_KEEPALIVE void nzp_command(const char *text)
{
	Cbuf_AddText((char *)text);
	Cbuf_AddText("\n");
}

void Host_WriteConfiguration (void);

// For the page: write config.cfg now. Upstream writes it only when the engine shuts down, and a page that closes or
// reloads never gets there. The first frame runs the player's config.cfg: before that this would save the defaults
EMSCRIPTEN_KEEPALIVE void nzp_write_config(void)
{
	if (host_initialized && host_framecount > 0)
		Host_WriteConfiguration();
}

// Every frame (web_music.c): tell the page when the player leaves the menu or the console, which is where settings
// change
void nzp_check_menu(void)
{
	static qboolean was_open;
	qboolean open = key_dest == key_menu || key_dest == key_menu_pause || key_dest == key_console;

	if (was_open && !open)
		EM_ASM({ if (Module.nzpOnMenuClosed) Module.nzpOnMenuClosed(); });
	was_open = open;
}

// For the page: whether the client is connected to a server (1), in its menu or loading (0)
EMSCRIPTEN_KEEPALIVE int nzp_connected(void)
{
	return cls.state == ca_connected ? 1 : 0;
}
