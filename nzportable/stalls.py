"""
Finds out what freezes the bot during a co-op game.

Every player's traffic passes through the bot's event loop (bridge.py), so anything in the bot that blocks the loop
stops every co-op game for that long, while the game servers themselves run on. This can be any cog. While a co-op
server runs, a thread here checks how long the loop takes to answer. When it takes too long, the thread notes what
the main thread and the other threads are running, and logs it once the loop answers again.

How to read a log entry:
- "main thread CPU" near the stall's length: the main thread was computing, and its stacks show where. Near zero: it
  was waiting, for the disk, a lock, or another thread that held Python's GIL (see the other threads' stacks).
- "garbage collection": how much of the stall was Python's own garbage collector.
- A C call (pickle, json, a regex) holds the GIL, so its sample is often taken just after it returns: the line shown
  may be the one after the slow call.
"""

import asyncio
import contextlib
import gc
import logging
import sys
import threading
import time
from collections import Counter

log = logging.getLogger("red.nzportable.stalls")

# Seconds without an answer that count as a stall
THRESHOLD = 0.4
# Seconds between checks, and between samples during a stall
INTERVAL = 0.1
# Frames kept of each stack, the innermost ones
DEPTH = 18
# Different stacks shown per thread
SHOWN = 4
# Stalls logged per watch, so a bot that always stalls doesn't fill its log
MAX_LOGGED = 40

Stack = tuple[tuple[str, int, str], ...]


def _stack(frame) -> Stack:
    frames = []
    while frame is not None and len(frames) < DEPTH:
        frames.append((frame.f_code.co_filename, frame.f_lineno, frame.f_code.co_name))
        frame = frame.f_back
    return tuple(reversed(frames))


def _short(path: str) -> str:
    return "/".join(path.split("/")[-4:])


def _format(stacks: Counter) -> str:
    out = []
    for stack, count in stacks.most_common(SHOWN):
        out.append(f"  seen {count}x:")
        out += [f"    {_short(path)}:{line} {name}" for path, line, name in stack]
    return "\n".join(out)


class StallWatch:
    """Call start() and stop() from the event loop's thread"""

    def __init__(self):
        self._stop: threading.Event | None = None
        self._gc_began: float | None = None
        # (end, seconds) of garbage collections, for the stall they fall in
        self._gc_runs: list[tuple[float, float]] = []

    def start(self) -> None:
        if self._stop is not None:
            return
        self._stop = threading.Event()
        gc.callbacks.append(self._on_gc)
        args = (asyncio.get_running_loop(), threading.get_ident(), self._stop)
        threading.Thread(target=self._run, args=args, name="nzp-stallwatch", daemon=True).start()

    def stop(self) -> None:
        if self._stop is None:
            return
        self._stop.set()
        self._stop = None
        with contextlib.suppress(ValueError):
            gc.callbacks.remove(self._on_gc)
        self._gc_began = None
        self._gc_runs.clear()

    def _on_gc(self, phase: str, info: dict) -> None:
        now = time.monotonic()
        if phase == "start":
            self._gc_began = now
        elif self._gc_began is not None:
            if now - self._gc_began > 0.02:
                self._gc_runs.append((now, now - self._gc_began))
                del self._gc_runs[:-100]
            self._gc_began = None

    def _run(self, loop: asyncio.AbstractEventLoop, main: int, stop: threading.Event) -> None:
        try:
            self._watch(loop, main, stop)
        except RuntimeError as e:
            # The loop closed: the bot is shutting down
            log.debug("Stopped watching for stalls: %r", e)
        except Exception as e:
            log.error("Watching for stalls failed", exc_info=e)

    def _watch(self, loop: asyncio.AbstractEventLoop, main: int, stop: threading.Event) -> None:
        clock = None
        if hasattr(time, "pthread_getcpuclockid"):
            with contextlib.suppress(OSError):
                clock = time.pthread_getcpuclockid(main)

        def cpu() -> float:
            return time.clock_gettime(clock) if clock is not None else 0.0

        logged = 0
        while not stop.wait(INTERVAL) and logged < MAX_LOGGED:
            answered = threading.Event()
            asked, cpu_asked, all_asked = time.monotonic(), cpu(), time.process_time()
            at: list[float] = []

            def answer(at=at, answered=answered) -> None:
                at.append(time.monotonic())
                answered.set()

            loop.call_soon_threadsafe(answer)
            samples: Counter = Counter()
            others: Counter = Counter()
            while not answered.wait(INTERVAL) and not stop.is_set():
                # Only a wait this long gets here: normally the loop answers in a millisecond
                for thread, frame in sys._current_frames().items():
                    if thread == main:
                        samples[_stack(frame)] += 1
                    elif thread != threading.get_ident():
                        others[_stack(frame)] += 1
                frame = None
            if not at or at[0] - asked < THRESHOLD:
                continue
            took = at[0] - asked
            # Copied first: a garbage collection on the main thread can add to it any moment
            collected = sum(s for end, s in list(self._gc_runs) if asked <= end <= at[0] + 0.01)
            # Idle worker threads wait in the same place for the whole bot's life
            for stack in [s for s in others if s and _idle(s)]:
                del others[stack]
            log.warning(
                "The bot froze for %.2f s, and every co-op game with it (main thread CPU %.2f s, all threads %.2f s, "
                "garbage collection %.2f s). The main thread was at:\n%s%s",
                took,
                cpu() - cpu_asked,
                time.process_time() - all_asked,
                collected,
                _format(samples) or "  (no sample: one long C call or garbage collection)",
                f"\nOther threads were at:\n{_format(others)}" if others else "",
            )
            logged += 1


def _idle(stack: Stack) -> bool:
    path, _, name = stack[-1]
    if path.endswith("concurrent/futures/thread.py") and name == "_worker":
        return True
    return path.endswith(("/threading.py", "/selectors.py", "/queue.py")) and name in ("wait", "select", "get")
