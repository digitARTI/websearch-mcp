from .models import Hit
from .urls import registrable_domain


def fresh_to_time_range(days: int) -> str | None:
    """Narrowest SearXNG time_range that contains `days` days, else None."""
    if days <= 1:
        return "day"
    if days <= 7:
        return "week"
    if days <= 31:
        return "month"
    if days <= 366:
        return "year"
    return None


def shape(
    hits: list[Hit], max_results: int, fresh: int | None, per_domain: int = 2
) -> list[Hit]:
    """Stale reorder -> per-domain cap -> truncate -> ids (spec point 4)."""
    for h in hits:
        h.stale = fresh is not None and h.age_days is not None and h.age_days > fresh
        h.more_from_domain = 0
    ordered = [h for h in hits if not h.stale] + [h for h in hits if h.stale]

    kept: list[Hit] = []
    last_kept: dict[str, Hit] = {}
    counts: dict[str, int] = {}
    for h in ordered:
        dom = registrable_domain(h.url) or h.domain
        counts[dom] = counts.get(dom, 0) + 1
        if counts[dom] <= per_domain:
            kept.append(h)
            last_kept[dom] = h
        else:
            last_kept[dom].more_from_domain += 1

    kept = kept[:max_results]
    for i, h in enumerate(kept, 1):
        h.id = f"r{i}"
    return kept
