"""
des.py — A tiny, dependency-free discrete-event simulation (DES) core.

TwinForge needs to simulate thousands of requests flowing through a graph of
microservices that each have *finite* concurrency (worker threads / connection
pools). When demand exceeds a service's capacity, requests queue; when queueing
pushes a request past its deadline, it fails. That queueing-and-cascade
behaviour is what turns a small config change (e.g. a shrunk DB connection pool)
into a user-visible regression — so we need a real event-driven simulator, not a
closed-form approximation.

This module is a ~200-line, generator-based DES in the spirit of SimPy, using
only the standard library. A "process" is a Python generator that `yield`s
events; the environment resumes the generator when the event fires. `yield from`
lets a process delegate to sub-processes, which is how a request walks a call
tree while holding its caller's slot (blocking / thread-per-request semantics).
"""

from __future__ import annotations

import heapq
import itertools
from collections import deque
from typing import Any, Callable, Generator, List, Optional


class Event:
    """Something that fires once, at which point waiting processes resume."""

    __slots__ = ("env", "callbacks", "triggered", "value")

    def __init__(self, env: "Environment") -> None:
        self.env = env
        self.callbacks: List[Callable[["Event"], None]] = []
        self.triggered = False
        self.value: Any = None

    def succeed(self, value: Any = None, delay: float = 0.0) -> "Event":
        """Arrange for this event to fire after `delay` time units."""
        self.env._schedule(self, value, delay)
        return self

    def add_callback(self, cb: Callable[["Event"], None]) -> None:
        if self.triggered:
            # Already fired: re-deliver on a fresh zero-delay event so the
            # callback still runs "soon" rather than never.
            relay = Event(self.env)
            relay.callbacks.append(cb)
            self.env._schedule(relay, self.value, 0.0)
        else:
            self.callbacks.append(cb)

    def _fire(self, value: Any) -> None:
        self.triggered = True
        self.value = value
        cbs, self.callbacks = self.callbacks, []
        for cb in cbs:
            cb(self)


class AnyOf(Event):
    """Fires as soon as the *first* of several events fires (a race)."""

    def __init__(self, env: "Environment", events: List[Event]) -> None:
        super().__init__(env)
        self._settled = False
        for e in events:
            e.add_callback(self._on_any)

    def _on_any(self, e: Event) -> None:
        if not self._settled:
            self._settled = True
            self.succeed(e.value)


class Process:
    """Drives a generator, resuming it whenever the event it yielded fires."""

    __slots__ = ("env", "gen", "finished")

    def __init__(self, env: "Environment", gen: Generator) -> None:
        self.env = env
        self.gen = gen
        self.finished = False
        self._step(None)

    def _step(self, value: Any) -> None:
        if self.finished:
            return
        try:
            ev = self.gen.send(value)
        except StopIteration:
            self.finished = True
            return
        ev.add_callback(self._on_event)

    def _on_event(self, ev: Event) -> None:
        self._step(ev.value)


class Resource:
    """A pool of `capacity` interchangeable slots (threads / connections).

    Capacity can be changed at runtime — that is how the chaos engine models a
    pod being killed or a connection pool being exhausted.
    """

    __slots__ = ("env", "capacity", "count", "_waiters", "peak_queue", "total_waits")

    def __init__(self, env: "Environment", capacity: int) -> None:
        self.env = env
        self.capacity = max(0, int(capacity))
        self.count = 0  # slots currently in use
        self._waiters: deque[Event] = deque()
        self.peak_queue = 0
        self.total_waits = 0

    def request(self) -> Event:
        ev = Event(self.env)
        if self.count < self.capacity:
            self.count += 1
            ev.succeed()
        else:
            self._waiters.append(ev)
            self.peak_queue = max(self.peak_queue, len(self._waiters))
            self.total_waits += 1
        return ev

    def release(self) -> None:
        if self.count > 0:
            self.count -= 1
        self._pump()

    def cancel(self, ev: Event) -> None:
        """Give up a pending (or just-granted) request."""
        try:
            self._waiters.remove(ev)
            return
        except ValueError:
            pass
        # It was already granted a slot before we timed out: hand the slot back.
        if ev.triggered:
            self.release()

    def set_capacity(self, capacity: int) -> None:
        self.capacity = max(0, int(capacity))
        self._pump()

    def _pump(self) -> None:
        while self._waiters and self.count < self.capacity:
            w = self._waiters.popleft()
            self.count += 1
            w.succeed()

    @property
    def utilization(self) -> float:
        return self.count / self.capacity if self.capacity else 1.0


class Environment:
    """The simulation clock + event queue."""

    def __init__(self) -> None:
        self.now = 0.0
        self._queue: list = []
        self._seq = itertools.count()

    # --- event factories -------------------------------------------------
    def event(self) -> Event:
        return Event(self)

    def timeout(self, delay: float, value: Any = None) -> Event:
        ev = Event(self)
        self._schedule(ev, value, delay)
        return ev

    def any_of(self, events: List[Event]) -> AnyOf:
        return AnyOf(self, events)

    def process(self, gen: Generator) -> Process:
        return Process(self, gen)

    def resource(self, capacity: int) -> Resource:
        return Resource(self, capacity)

    # --- scheduling core -------------------------------------------------
    def _schedule(self, ev: Event, value: Any, delay: float) -> None:
        when = self.now + max(0.0, delay)
        heapq.heappush(self._queue, (when, next(self._seq), ev, value))

    def run(self, until: Optional[float] = None) -> None:
        while self._queue:
            when = self._queue[0][0]
            if until is not None and when > until:
                self.now = until
                break
            _, _, ev, value = heapq.heappop(self._queue)
            self.now = when
            ev._fire(value)
