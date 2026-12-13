// Runs inside the engine module before main. Everything the page passes in arrives on Module (see cog web/engine.js).
// What a new engine needs from the page belongs here, not in engine.js: bots install new engine releases on their own,
// but the cog with its engine.js only when its owner updates it.

// The engine quit or stopped with an error. Its main loop is gone then, and must not be resumed
let nzpEnded = false;
const nzpEnd = (status) => {
  nzpEnded = true;
  if (Module.nzpOnQuit) Module.nzpOnQuit(status);
};

// The main loop exists (web_glue.c): keep it ticking while the tab is hidden
Module.nzpOnMainLoop = () => {
  const update = () => {
    if (!nzpEnded) Module._nzp_set_hidden(document.hidden ? 1 : 0);
  };
  document.addEventListener("visibilitychange", update);
  if (document.hidden) update();
};

// The mouse: upstream's engine only says whether it wants the pointer locked (in_sdl.c sets pointerLockWanted), and
// leaves asking for it to the page. Browsers allow that only from a click or key press. A click always asks. A
// key asks only until the pointer was locked once since the engine started wanting it, like after Escape closed the
// pause menu (Escape itself doesn't count as a key press to browsers, so the next key does it). Asking on every key
// would take the mouse back from a player who pressed Escape to free it
{
  let wanted = false;
  let fresh = false;
  Object.defineProperty(Module, "pointerLockWanted", {
    get: () => wanted,
    set: (value) => {
      fresh = value && !wanted;
      wanted = value;
    },
  });
  const lock = () => {
    const canvas = Module.canvas;
    if (!wanted || !canvas || document.pointerLockElement === canvas) return;
    try {
      // Refused when asked too soon after Escape released it: the next click asks again
      canvas.requestPointerLock()?.catch?.(() => {});
    } catch (e) {
      console.warn("NZ:P: couldn't lock the mouse", e);
    }
  };
  Module.preRun = [].concat(Module.preRun || []);
  Module.preRun.push(() => {
    Module.canvas.addEventListener("mousedown", lock);
    window.addEventListener("keydown", () => {
      if (fresh) lock();
    });
    document.addEventListener("pointerlockchange", () => {
      if (document.pointerLockElement === Module.canvas) fresh = false;
    });
  });
}

// Quit Game in the menu: upstream's main loop ends, and reports it here
Module.onVrilQuit = () => nzpEnd(0);

Module.preRun.push(() => {
  // Sys_Error leaves with exit(1). The main loop keeps the runtime alive, so Emscripten skips Module.onExit then, and
  // this build doesn't read Module.quit either. Every exit passes through quit_, so tell the page from there
  const quit = quit_;
  quit_ = (status, toThrow) => {
    nzpEnd(toThrow && typeof toThrow.status === "number" ? toThrow.status : status);
    quit(status, toThrow);
  };
});
