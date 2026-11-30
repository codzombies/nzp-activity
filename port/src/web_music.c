/*
Copyright (C) 2026 NZ:P Activity contributors

This program is free software; you can redistribute it and/or
modify it under the terms of the GNU General Public License
as published by the Free Software Foundation; either version 2
of the License, or (at your option) any later version.

See the GNU General Public License for more details.
*/
// web_music.c -- music for the browser build, in place of platform/sdl/music_sdl.c.
//
// The desktop build plays music with SDL_mixer, which opens a second audio device next to the one snd_sdl.c opens
// for sound effects. Emscripten's SDL2 has only one, so here the browser plays the track itself, in an <audio>
// element fed from the engine's file system. It implements platform/sdl/music.h, the same interface.
//
// music_update also gives the browser its turn every frame: see nzp_wait_frame in web_glue.c.

#include "nzportable_def.h"
#include "platform/sdl/music.h"

#include <emscripten.h>

volatile int music_job_started;
int music_volume;
qboolean music_paused;
extern int music_loop;

static int applied_music_volume = -1;

void nzp_wait_frame(void);
void nzp_check_menu(void);

EM_JS(int, nzp_music_play, (const char *path, int loop, int volume), {
	const music = Module.nzpMusic || (Module.nzpMusic = { element: new Audio(), url: null, ended: false });
	let data;
	try {
		data = FS.readFile(UTF8ToString(path));
	} catch (e) {
		return 0;
	}
	if (music.url) URL.revokeObjectURL(music.url);
	music.url = URL.createObjectURL(new Blob([data], { type: "audio/mpeg" }));
	music.ended = false;
	music.element.onended = () => { music.ended = true; };
	music.element.src = music.url;
	music.element.loop = !!loop;
	music.element.volume = Math.max(0, Math.min(1, volume / 128));
	// Refused before the player's first click or key press: it starts once the page has one (see engine.js)
	music.element.play().catch(() => {});
	return 1;
});

EM_JS(void, nzp_music_control, (int what), {
	const music = Module.nzpMusic;
	if (!music) return;
	if (what === 0) {
		music.element.pause();
		music.element.removeAttribute("src");
		if (music.url) URL.revokeObjectURL(music.url);
		music.url = null;
	} else if (what === 1) {
		music.element.pause();
	} else if (what === 2 && music.url) {
		music.element.play().catch(() => {});
	}
});

EM_JS(void, nzp_music_volume, (int volume), {
	if (Module.nzpMusic) Module.nzpMusic.element.volume = Math.max(0, Math.min(1, volume / 128));
});

EM_JS(int, nzp_music_ended, (void), {
	return Module.nzpMusic && Module.nzpMusic.ended ? 1 : 0;
});

int music_init(void)
{
	return 1;
}

void music_deinit(void)
{
	music_stop();
	applied_music_volume = -1;
}

int music_start_play(char *fname, int pos)
{
	(void)pos;
	music_stop();
	if (!nzp_music_play(fname, music_loop, music_volume))
		return 2;
	applied_music_volume = music_volume;
	music_job_started = 1;
	music_paused = false;
	return 1;
}

void music_pause(void)
{
	if (music_job_started)
		nzp_music_control(1);
	music_paused = true;
}

void music_stop(void)
{
	nzp_music_control(0);
	music_job_started = 0;
	music_paused = false;
}

void music_resume(void)
{
	if (music_job_started)
		nzp_music_control(2);
	music_paused = false;
}

void music_update(void)
{
	if (music_volume != applied_music_volume) {
		nzp_music_volume(music_volume);
		applied_music_volume = music_volume;
	}
	// A track that wasn't looping finished: snd_music.c starts the next one when it sees this
	if (music_job_started && nzp_music_ended())
		music_job_started = 0;
	nzp_check_menu();
	nzp_wait_frame();
}
