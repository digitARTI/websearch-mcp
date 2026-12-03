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
    hits: list[Hit], max_results: int, fresh: int | None, per_domain: int | None = 2
) -> list[Hit]:
    """Stale reorder -> per-domain cap -> truncate -> ids (spec point 4).

    per_domain=None: no cap (single-site sources, where every hit shares a domain).
    """
    for h in hits:
        h.stale = fresh is not None and h.age_days is not None and h.age_days > fresh
        h.more_from_domain = 0
    ordered = [h for h in hits if not h.stale] + [h for h in hits if h.stale]

    kept: list[Hit] = []
    keys: dict[int, str] = {}
    counts: dict[str, int] = {}
    excluded: dict[str, int] = {}
    for h in ordered:
        dom = registrable_domain(h.url) or h.url  # unparsable host: never capped together
        counts[dom] = counts.get(dom, 0) + 1
        if per_domain is None or counts[dom] <= per_domain:
            kept.append(h)
            keys[id(h)] = dom
        else:
            excluded[dom] = excluded.get(dom, 0) + 1

    kept = kept[:max_results]
    # the note goes on the last surviving hit of the domain, so truncation cannot hide it
    last: dict[str, Hit] = {keys[id(h)]: h for h in kept}
    for dom, h in last.items():
        h.more_from_domain = excluded.get(dom, 0)
    for i, h in enumerate(kept, 1):
        h.id = f"r{i}"
    return kept
