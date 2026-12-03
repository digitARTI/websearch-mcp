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
        self._answerers: dict[str, set[str]] = {}  # category -> engines seen answering
        self._seen: dict[str, set[str]] = {}  # category -> engines seen failing or answering

    def record(
        self, failed: set[str], answered: set[str], category: str | None = None
    ) -> None:
        """Call once per search request. An answer resets an engine's count.

        Half-open on purpose: an expired pause keeps its count, so one more
        failing request pauses the engine again immediately.
        """
        if category:
            for c in _categories(category):
                self._answerers.setdefault(c, set()).update(answered)
                self._seen.setdefault(c, set()).update(failed | answered)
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

    def disabled_for(self, category: str) -> list[str]:
        """Paused engines to disable in a category search.

        Every paused engine seen in that category is disabled, also those that
        never answered (saves their timeouts). The last answering engine is
        never removed: if all of the category's answerers are paused, the one
        whose pause ends soonest stays active.
        """
        paused = self.paused()
        seen = self._seen.get(category, set())
        answerers = self._answerers.get(category, set())
        disabled = [n for n in paused if n in seen]
        paused_answerers = [n for n in disabled if n in answerers]
        if answerers and len(paused_answerers) == len(answerers):
            disabled.remove(min(paused_answerers, key=lambda n: paused[n]))
        return disabled

    def paused_losses(
        self, category: str | None, engines: list[str] | None
    ) -> dict[str, float]:
        """Paused engines whose absence costs results in this request: answerers
        of the category, or engines of the request's explicit list."""
        relevant: set[str] = set(engines or ())
        for c in _categories(category or ""):
            relevant |= self._answerers.get(c, set())
        return {n: s for n, s in self.paused().items() if n in relevant}

    def allowed(self, engines: list[str]) -> list[str]:
        """Drop paused engines; never return an empty list."""
        paused = self.paused()
        kept = [e for e in engines if e not in paused]
        return kept or list(engines)


def _categories(category: str) -> list[str]:
    return [c for c in (x.strip() for x in category.split(",")) if c]


def format_paused(paused: dict[str, float]) -> str:
    return "Paused engines: " + "; ".join(
        f"{n} ({math.ceil(s)}s left)" for n, s in paused.items()
    )
