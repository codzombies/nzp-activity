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

// For the page: whether the client is connected to a server (1), in its menu or loading (0)
EMSCRIPTEN_KEEPALIVE int nzp_connected(void)
{
	return cls.state == ca_connected ? 1 : 0;
}
