import math
import re

BM25_K1 = 1.2
BM25_B = 0.75


def tokens(s: str) -> list[str]:
    return re.findall(r"\w+", s.casefold())


def bm25(doc_tokens: list[list[str]], terms: list[str]) -> list[float]:
    n = len(doc_tokens)
    if n == 0 or not terms:
        return [0.0] * n
    avgdl = sum(len(d) for d in doc_tokens) / n or 1.0
    df = {t: sum(1 for d in doc_tokens if t in d) for t in terms}
    scores = []
    for d in doc_tokens:
        score = 0.0
        for t in terms:
            tf = d.count(t)
            if not tf:
                continue
            idf = math.log(1 + (n - df[t] + 0.5) / (df[t] + 0.5))
            score += idf * tf * (BM25_K1 + 1) / (
                tf + BM25_K1 * (1 - BM25_B + BM25_B * len(d) / avgdl)
            )
        scores.append(score)
    return scores
