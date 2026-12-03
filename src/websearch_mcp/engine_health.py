import math
import time
from collections.abc import Callable


class EngineHealth:
    """Pause engines that fail in several consecutive search requests."""

    def __init__(
        self,
        threshold: int = 3,
        pause_s: float = 300,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.threshold = threshold
        self.pause_s = pause_s
        self._clock = clock
        self._fails: dict[str, int] = {}
        self._until: dict[str, float] = {}

    def record(self, failed: set[str], answered: set[str]) -> None:
        """Call once per search request. An answer resets an engine's count."""
        for name in answered:
            self._fails.pop(name, None)
            self._until.pop(name, None)
        now = self._clock()
        for name in failed - answered:
            self._fails[name] = self._fails.get(name, 0) + 1
            if self._fails[name] >= self.threshold:
                self._until[name] = now + self.pause_s

    def paused(self) -> dict[str, float]:
        """Paused engine -> seconds left."""
        now = self._clock()
        return {n: u - now for n, u in self._until.items() if u > now}

    def allowed(self, engines: list[str]) -> list[str]:
        """Drop paused engines; never return an empty list."""
        paused = self.paused()
        kept = [e for e in engines if e not in paused]
        return kept or list(engines)


def format_paused(paused: dict[str, float]) -> str:
    return "Paused engines: " + "; ".join(
        f"{n} ({math.ceil(s)}s left)" for n, s in paused.items()
    )
