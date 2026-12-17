"""UTC wall time checked against a monotonic clock."""
import datetime as dt

from host_agent_envelope import Invalid


class ClockGuard:
    def __init__(self, now, monotonic, *, max_skew_seconds=5.0):
        self._now = now
        self._monotonic = monotonic
        self._max_skew = max_skew_seconds
        self._last = None

    def check(self):
        wall = self._now()
        if not isinstance(wall, dt.datetime) or wall.tzinfo is None:
            raise Invalid("invalid-clock")
        wall = wall.astimezone(dt.timezone.utc)
        mono = float(self._monotonic())
        if self._last is not None:
            wall_delta = (wall - self._last[0]).total_seconds()
            mono_delta = mono - self._last[1]
            if wall_delta < 0 or abs(wall_delta - mono_delta) > self._max_skew:
                raise Invalid("clock-not-synchronized")
        self._last = (wall, mono)
        return wall
