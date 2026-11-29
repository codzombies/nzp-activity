// Runs inside the engine module before main. Everything the page passes in arrives on Module (see cog web/engine.js).

// One frame's wait for upstream's main loop (web_glue.c). requestAnimationFrame stops in a hidden tab, which would
// freeze a co-op client until the server dropped it, so a hidden page ticks on a timer instead
Module.nzpWaitFrame = () =>
  new Promise((resolve) => {
    if (typeof document !== "undefined" && document.hidden) {
      setTimeout(resolve, 50);
    } else {
      requestAnimationFrame(() => resolve());
    }
  });

Module.preRun = [].concat(Module.preRun || []);
Module.preRun.push(() => {
  // With Asyncify on, Emscripten's SDL2 also sleeps in SDL_GL_SwapWindow. That call is reached through a function
  // pointer, which -sASYNCIFY_IGNORE_INDIRECT leaves uninstrumented, so it must not: web_glue.c's music_update
  // gives the browser its turn instead
  ENV.SDL_EMSCRIPTEN_ASYNCIFY = "0";

  // The engine leaves with exit(): Quit Game in the menu, or Sys_Error. The main loop keeps the runtime alive, so
  // Emscripten skips Module.onExit then, and this build doesn't read Module.quit either. Every exit passes through
  // quit_, so tell the page from there.
  // callMain passes through quit_ too, when main first waits for a frame and Asyncify unwinds it out of the call.
  // That is no exit: Asyncify then holds main's saved stack (currData) until the frame comes and main resumes
  const quit = quit_;
  quit_ = (status, toThrow) => {
    const paused = typeof Asyncify !== "undefined" && Asyncify.currData;
    if (Module.nzpOnQuit && !paused) {
      Module.nzpOnQuit(toThrow && typeof toThrow.status === "number" ? toThrow.status : status);
    }
    quit(status, toThrow);
  };
});
