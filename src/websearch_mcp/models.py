from dataclasses import dataclass
from datetime import date, datetime


@dataclass
class RawResult:
    url: str
    title: str
    snippet: str
    engine: str
    rank: int  # 1-based rank in that engine's list for that query
    query_idx: int
    published: datetime | None = None


@dataclass
class Hit:
    id: str
    url: str
    title: str
    snippet: str
    domain: str
    source_type: str
    engines: dict[str, int]  # engine -> best rank
    rrf: float
    lexical: float
    queries_matched: int
    published: date | None
    age_days: int | None
    stale: bool = False
    more_from_domain: int = 0
    extra: str = ""
