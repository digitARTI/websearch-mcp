from websearch_mcp.passages import select_passages, split_passages
from websearch_mcp.textscore import bm25, tokens


def test_tokens_and_bm25_shared():
    assert tokens("Hello, World_1!") == ["hello", "world_1"]
    scores = bm25([tokens("a b c"), tokens("x y z")], ["a"])
    assert scores[0] > 0 and scores[1] == 0


def test_split_merges_short_paragraphs():
    text = "\n\n".join(f"short para {i}" for i in range(10))
    out = split_passages(text)
    assert len(out) == 1
    assert "short para 0" in out[0] and "short para 9" in out[0]


def test_merge_stops_near_600_chars():
    text = "\n\n".join("w" * 250 for _ in range(4))
    out = split_passages(text)
    assert len(out) > 1
    assert all(len(p) <= 800 for p in out)


def test_split_long_paragraph_at_sentence_ends():
    sentence = "This is a sentence of moderate length for testing. "
    para = sentence * 60  # ~3000 chars
    out = split_passages(para)
    assert len(out) >= 3
    assert all(len(p) <= 1200 for p in out)
    assert all(p.endswith(".") for p in out)


def test_select_keeps_document_order_and_budget():
    paras = [f"{'filler ' * 100}unrelated {i}" for i in range(6)]
    paras[4] = "alpha beta " * 50
    paras[1] = "alpha " * 50 + "gamma"
    text = "\n\n".join(paras)
    out, k, n = select_passages(text, "alpha beta", 1500)
    assert n == len(split_passages(text))
    assert k >= 1
    assert len(out) <= 1500
    assert out.index("alpha alpha") >= 0
    if k >= 2:
        assert out.index("gamma") < out.index("alpha beta")


def test_select_zero_score_falls_back_to_page_start():
    text = "\n\n".join(f"paragraph number {i} " * 40 for i in range(6))
    out, k, n = select_passages(text, "zzzqqq", 300)
    assert k == 0
    assert out == text[:300]
    assert n >= 1
