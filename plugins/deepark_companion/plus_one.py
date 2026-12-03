"""Track consecutive QQ repeats and their cooldown in memory."""

from __future__ import annotations

from collections import OrderedDict, deque
from dataclasses import dataclass, field


REPEAT_INTERVAL_SECONDS = 180


@dataclass
class _GroupRepeat:
    last_seen: float
    signature: str | None = None
    run: object = field(default_factory=object)
    last_attempt: float | None = None
    recent_ids: deque[str] = field(default_factory=lambda: deque(maxlen=64))

    def cooled_down(self, now):
        return self.last_attempt is None or now - self.last_attempt >= REPEAT_INTERVAL_SECONDS


class PlusOneTracker:
    def __init__(self):
        self._groups: OrderedDict[str, _GroupRepeat] = OrderedDict()

    def expire(self, now):
        while self._groups:
            oldest = next(iter(self._groups.values()))
            if now - oldest.last_seen < REPEAT_INTERVAL_SECONDS:
                return
            self._groups.popitem(last=False)

    def interrupt(self, scope):
        self._groups.pop(scope, None)

    def observe(self, scope, message_id, signature, now):
        self.expire(now)
        state = self._groups.get(scope)
        if state is None:
            state = self._groups[scope] = _GroupRepeat(now)
        if message_id in state.recent_ids:
            return None
        state.recent_ids.append(message_id)
        state.last_seen = now
        self._groups.move_to_end(scope)
        if signature is None or state.signature != signature:
            state.signature = signature
            state.run = object()
            state.last_attempt = None
            return None
        return state.run if state.cooled_down(now) else None

    def ready(self, scope, run, now):
        self.expire(now)
        state = self._groups.get(scope)
        return state is not None and state.run is run and state.cooled_down(now)

    def record_attempt(self, scope, now):
        self._groups[scope].last_attempt = now
