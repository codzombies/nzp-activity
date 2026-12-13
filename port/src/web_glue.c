/*
Copyright (C) 2026 NZ:P Activity contributors

This program is free software; you can redistribute it and/or
modify it under the terms of the GNU General Public License
as published by the Free Software Foundation; either version 2
of the License, or (at your option) any later version.

See the GNU General Public License for more details.
*/
// web_glue.c -- what the browser build adds around the unchanged SDL platform code.

#include "nzportable_def.h"
#include "platform/sdl/music.h"

#include <emscripten.h>

void nzp_check_menu(void);

// For the page (pre.js): whether the tab is hidden. Upstream's main loop runs on animation frames, which stop in a
// hidden tab. That would freeze a co-op client until the server dropped it, so a hidden page ticks on a timer instead.
// Pausing first drops the animation frame that is still waiting, and resuming starts the loop with the new timing
EMSCRIPTEN_KEEPALIVE void nzp_set_hidden(int hidden)
{
	emscripten_pause_main_loop();
	if (hidden)
		emscripten_set_main_loop_timing(EM_TIMING_SETTIMEOUT, 50);
	else
		emscripten_set_main_loop_timing(EM_TIMING_RAF, 1);
	emscripten_resume_main_loop();
}

// sys_sdl.c's emscripten_set_main_loop, renamed by Makefile.web: the same, and the page hears that the loop exists, so
// it can call nzp_set_hidden from then on (and right away, if the engine started in a hidden tab)
void nzp_set_main_loop(em_callback_func func, int fps, bool simulate_infinite_loop)
{
	emscripten_set_main_loop(func, fps, false);
	EM_ASM({ Module.nzpOnMainLoop(); });
	if (simulate_infinite_loop)
		emscripten_exit_with_live_runtime();
}

// sys_sdl.c's music_update, renamed by Makefile.web: it runs after every frame
void nzp_music_update(void)
{
	music_update();
	nzp_check_menu();
}

// For the page: run console commands, like "disconnect" before going back to the lobby
EMSCRIPTEN_KEEPALIVE void nzp_command(const char *text)
{
	Cbuf_AddText((char *)text);
	Cbuf_AddText("\n");
}

// For the page: write config.cfg now. Upstream writes it only when the engine shuts down, and a page that closes or
// reloads never gets there. The first frame runs the player's config.cfg: before that this would save the defaults
EMSCRIPTEN_KEEPALIVE void nzp_write_config(void)
{
	if (host_initialized && host_framecount > 0)
		Host_WriteConfiguration();
}

// Every frame: tell the page when the player leaves the menu or the console, which is where settings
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
