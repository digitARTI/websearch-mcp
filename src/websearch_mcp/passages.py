import re

from .textscore import bm25, tokens

MERGE_TARGET = 600
SPLIT_ABOVE = 1200
SEPARATOR = "\n…\n"


def _split_sentences(para: str) -> list[str]:
    sentences = re.split(r"(?<=[.!?])\s+", para)
    out, cur = [], ""
    for s in sentences:
        if cur and len(cur) + 1 + len(s) > MERGE_TARGET * 1.5:
            out.append(cur)
            cur = s
        else:
            cur = f"{cur} {s}" if cur else s
    if cur:
        out.append(cur)
    # a single sentence without terminators may still be huge: hard-split it
    final = []
    for p in out:
        while len(p) > SPLIT_ABOVE:
            cut = p.rfind(" ", 0, SPLIT_ABOVE)
            cut = cut if cut > 0 else SPLIT_ABOVE
            final.append(p[:cut].strip())
            p = p[cut:].strip()
        if p:
            final.append(p)
    return final


def split_passages(text: str) -> list[str]:
    paras = [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]
    pieces: list[str] = []
    for p in paras:
        pieces.extend(_split_sentences(p) if len(p) > SPLIT_ABOVE else [p])
    merged: list[str] = []
    cur = ""
    for p in pieces:
        if cur and len(cur) + 2 + len(p) <= MERGE_TARGET:
            cur = f"{cur}\n\n{p}"
        else:
            if cur:
                merged.append(cur)
            cur = p
    if cur:
        merged.append(cur)
    return merged


def select_passages(text: str, query: str, budget: int) -> tuple[str, int, int]:
    passages = split_passages(text)
    n = len(passages)
    terms = list(dict.fromkeys(tokens(query)))
    scores = bm25([tokens(p) for p in passages], terms)
    ranked = sorted(
        (i for i in range(n) if scores[i] > 0), key=lambda i: (-scores[i], i)
    )
    chosen: list[int] = []
    used = 0
    for i in ranked:
        cost = len(passages[i]) + (len(SEPARATOR) if chosen else 0)
        if used + cost > budget:
            continue
        chosen.append(i)
        used += cost
    if not chosen:
        return text[:budget], 0, n
    chosen.sort()
    return SEPARATOR.join(passages[i] for i in chosen), len(chosen), n
