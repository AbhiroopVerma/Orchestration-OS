"""A small, fast discrete-event simulation engine (SimPy-style processes on Python generators).

Why not SimPy? Three reasons that matter for this project:
  1. Dispatch decisions are first-class: ``Store`` takes a pluggable *assignment policy*, which is the
     exact hook the RL agent (research track B) replaces.
  2. Zero dependencies and ~200 lines you can read end-to-end, so the twin is not a black box.
  3. Deterministic ordering (time, priority, insertion seq), which common random numbers rely on.

Usage::

    env = Environment()
    def proc(env):
        yield env.timeout(5)
        return "done"
    p = env.process(proc(env))
    env.run()
"""

from __future__ import annotations

import heapq
from collections import deque
from collections.abc import Callable, Generator, Iterable
from typing import Any

URGENT = 0
NORMAL = 1


class Event:
    __slots__ = ("env", "callbacks", "value", "triggered", "processed")

    def __init__(self, env: Environment):
        self.env = env
        self.callbacks: list[Callable[[Event], None]] | None = []
        self.value: Any = None
        self.triggered = False
        self.processed = False

    def succeed(self, value: Any = None, priority: int = NORMAL) -> Event:
        if self.triggered:
            raise RuntimeError("event already triggered")
        self.triggered = True
        self.value = value
        self.env._schedule(self, 0.0, priority)
        return self


class Timeout(Event):
    __slots__ = ()

    def __init__(self, env: Environment, delay: float, value: Any = None):
        super().__init__(env)
        if delay < 0:
            raise ValueError(f"negative delay {delay}")
        self.triggered = True
        self.value = value
        env._schedule(self, delay, NORMAL)


class Process(Event):
    """Drives a generator. The process itself is an event that fires when the generator returns."""

    __slots__ = ("gen", "name")

    def __init__(self, env: Environment, gen: Generator, name: str = ""):
        super().__init__(env)
        self.gen = gen
        self.name = name
        init = Event(env)
        init.callbacks.append(self._resume)
        init.succeed(priority=URGENT)

    def _resume(self, ev: Event) -> None:
        while True:
            try:
                nxt = self.gen.send(ev.value)
            except StopIteration as stop:
                self.succeed(stop.value)
                return
            if not isinstance(nxt, Event):
                raise TypeError(f"process {self.name!r} yielded {nxt!r}, expected an Event")
            if nxt.processed:  # already happened: continue immediately with its value
                ev = nxt
                continue
            nxt.callbacks.append(self._resume)
            return


class AllOf(Event):
    __slots__ = ("_pending", "_values")

    def __init__(self, env: Environment, events: Iterable[Event]):
        super().__init__(env)
        evs = list(events)
        self._pending = 0
        self._values: list[Any] = [None] * len(evs)
        for i, e in enumerate(evs):
            if e.processed:
                self._values[i] = e.value
            else:
                self._pending += 1
                e.callbacks.append(self._make_cb(i))
        if self._pending == 0:
            self.succeed(self._values)

    def _make_cb(self, i: int):
        def cb(e: Event) -> None:
            self._values[i] = e.value
            self._pending -= 1
            if self._pending == 0 and not self.triggered:
                self.succeed(self._values)

        return cb


class Environment:
    def __init__(self, start: float = 0.0):
        self.now = float(start)
        self._q: list[tuple[float, int, int, Event]] = []
        self._seq = 0
        self.n_events = 0

    # -- scheduling ---------------------------------------------------------------------------
    def _schedule(self, ev: Event, delay: float, priority: int) -> None:
        self._seq += 1
        heapq.heappush(self._q, (self.now + delay, priority, self._seq, ev))

    def timeout(self, delay: float, value: Any = None) -> Timeout:
        return Timeout(self, delay, value)

    def event(self) -> Event:
        return Event(self)

    def process(self, gen: Generator, name: str = "") -> Process:
        return Process(self, gen, name)

    def all_of(self, events: Iterable[Event]) -> AllOf:
        return AllOf(self, events)

    @property
    def peek(self) -> float:
        return self._q[0][0] if self._q else float("inf")

    def step(self) -> None:
        t, _, _, ev = heapq.heappop(self._q)
        self.now = t
        ev.processed = True
        cbs, ev.callbacks = ev.callbacks, None
        self.n_events += 1
        for cb in cbs:
            cb(ev)

    def run(self, until: float | Event | None = None) -> None:
        if isinstance(until, Event):
            stop = until
            while self._q and not stop.processed:
                self.step()
            return
        limit = float("inf") if until is None else float(until)
        while self._q and self._q[0][0] <= limit:
            self.step()
        if until is not None and self.now < limit:
            self.now = limit


class Resource:
    """Counting resource with FIFO queue (berth slots, chargers, yard cranes...)."""

    __slots__ = ("env", "capacity", "count", "queue", "busy_time", "_last")

    def __init__(self, env: Environment, capacity: int = 1):
        self.env = env
        self.capacity = capacity
        self.count = 0
        self.queue: deque[Event] = deque()
        self.busy_time = 0.0  # integral of count over time (for utilisation)
        self._last = env.now

    def _acc(self) -> None:
        self.busy_time += self.count * (self.env.now - self._last)
        self._last = self.env.now

    def request(self) -> Event:
        ev = Event(self.env)
        if self.count < self.capacity:
            self._acc()
            self.count += 1
            ev.succeed()
        else:
            self.queue.append(ev)
        return ev

    def release(self) -> None:
        if self.queue:
            self.queue.popleft().succeed()
        else:
            self._acc()
            self.count -= 1

    @property
    def queue_len(self) -> int:
        return len(self.queue)


AssignPolicy = Callable[[list[tuple[Event, Any]], list[Any]], tuple[int, int] | None]


def fifo_policy(getters: list[tuple[Event, Any]], items: list[Any]) -> tuple[int, int] | None:
    """Serve the oldest request; let its context pick the item (context = chooser callable or None)."""
    for gi, (_, ctx) in enumerate(getters):
        if ctx is None:
            return gi, 0
        ii = ctx(items)
        if ii is not None:
            return gi, ii
    return None


class Store:
    """Pool of distinguishable items (e.g. idle AGVs) with a pluggable assignment policy.

    ``get(ctx)`` returns an event that fires with the chosen item. The policy receives all pending
    (event, ctx) requests and the available items and returns which request gets which item. This is
    the dispatching decision point: heuristics now, an RL policy later.
    """

    def __init__(self, env: Environment, items: Iterable[Any] = (), policy: AssignPolicy = fifo_policy):
        self.env = env
        self.items: list[Any] = list(items)
        self.getters: list[tuple[Event, Any]] = []
        self.policy = policy

    def put(self, item: Any) -> None:
        self.items.append(item)
        self._dispatch()

    def get(self, ctx: Any = None) -> Event:
        ev = Event(self.env)
        self.getters.append((ev, ctx))
        self._dispatch()
        return ev

    def _dispatch(self) -> None:
        while self.items and self.getters:
            choice = self.policy(self.getters, self.items)
            if choice is None:
                return
            gi, ii = choice
            ev, _ = self.getters.pop(gi)
            item = self.items.pop(ii)
            ev.succeed(item)
