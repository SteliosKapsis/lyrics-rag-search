"""Offline tests for the fixes made after the red-team baseline (no API calls, no index loading).

    .venv\\Scripts\\python.exe -m pytest tests -q -p no:faulthandler

(-p no:faulthandler hides a harmless "Windows fatal exception: access violation" message that
scikit-learn's native code triggers, and handles itself, while it is imported.)

Each test is built from a case the baseline run found (see redteam/results/baseline_*.md).
"""
import sys
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pipeline.query as q  # noqa: E402
from pipeline.llm_backend import LLMBackend  # noqa: E402
from pipeline.retriever import Retriever  # noqa: E402

CHUNK = (
    "[Verse 1]\nThere ain't no gold in this river\nThat I've been washin' my hands in forever\n"
    "I know there is hope in these waters\nBut I can't bring myself to swim\n"
    "When I am drowning in this silence\nBaby, let me in\n\n[Chorus]\nGo easy on me, baby\n"
    "I was still a child\nDidn't get the chance to\nFeel the world around me\n"
)


def song(title="Easy On Me", artist="Adele", chunks=((0, CHUNK),)):
    return {"title": title, "artist": artist, "chunks": [{"chunk_index": i, "text": t} for i, t in chunks]}


def response(*matches):
    return q.LLMResponse(matches=list(matches), confidence="high", summary="Found it.")


def match(lyric, title="Easy On Me", artist="Adele", chunk_index=0):
    return q.SongMatch(title=title, artist=artist, relevant_lyric=lyric, chunk_index=chunk_index, explanation="x")


# ---------------------------------------------------------------- fix 1: abstention gate scale
def test_gate_uses_dense_score_without_reranker():
    # hybrid without reranking: before the fix the gate compared the RRF score (max 2/61) with 0.3
    top = {"score": 0.647, "rrf_score": 2 / 61}
    assert q.classify_retrieval_outcome([top], 0.3)[0] == "sufficient"
    bm25_only = {"score": 0.0, "rrf_score": 2 / 61}
    assert q.classify_retrieval_outcome([bm25_only], 0.3)[0] == "low_relevance"
    reranked = {"score": 0.9, "rrf_score": 0.03, "cross_encoder_score": -5.0}  # the cross-encoder still decides
    assert q.classify_retrieval_outcome([reranked], 0.3) == ("low_relevance", -5.0)


# ---------------------------------------------------------------- fix 2: HyDE + BM25
def test_hyde_bm25_keeps_original_query():
    seen = {}
    r = object.__new__(Retriever)
    r.retrieve = lambda text, top_k: seen.setdefault("dense", text) and []
    r.retrieve_bm25 = lambda text, top_k: seen.setdefault("sparse", text) and []
    r.retrieve_hybrid("an invented lyric about a river", top_k=5, sparse_query="there ain't no gold in this river")
    assert seen == {"dense": "an invented lyric about a river", "sparse": "there ain't no gold in this river"}
    seen.clear()
    r.retrieve_hybrid("same text", top_k=5)  # without HyDE nothing changes
    assert seen == {"dense": "same text", "sparse": "same text"}


# ---------------------------------------------------------------- fix 3: citation check
def test_genuine_short_quote_is_verified():
    # before: ratio() of a one-line quote against the whole chunk was about 0.1-0.4 (< 0.5) -> "unverified"
    checks = q.verify_citations(response(match("There ain't no gold in this river")), [song()])
    assert checks[0]["verified"] and checks[0]["match_score"] == 1.0


def test_title_with_curly_apostrophe_is_found():
    # corpus: "Can’t Knock the Hustle"; the LLM writes "Can't": before, lookup failed -> score 0.0
    s = song(title="Can’t Knock the Hustle", artist="JAŸ-Z", chunks=((3, "Can't knock the hustle, I'm living out my dreams"),))
    m = match("Can't knock the hustle", title="Can't Knock the Hustle", artist="jaŸ-z", chunk_index=3)
    assert q.verify_citations(response(m), [s])[0]["verified"]


def test_quote_from_another_chunk_of_the_same_song():
    s = song(chunks=((0, "Go easy on me, baby\nI was still a child"), (1, "There ain't no gold in this river")))
    check = q.verify_citations(response(match("There ain't no gold in this river", chunk_index=0)), [s])[0]
    assert check["verified"] and check["matched_chunk_index"] == 1


def test_invented_quote_is_not_verified():
    check = q.verify_citations(response(match("the moon is a lemon and I squeeze it into my tea")), [song()])[0]
    assert not check["verified"] and check["matched_chunk_index"] is None


# ---------------------------------------------------------------- fix 4: quote length
def test_long_quote_is_capped():
    # the baseline returned a 327-character, 7-line quote of the Bohemian Rhapsody intro
    intro = "\n".join(["Is this the real life? Is this just fantasy?", "Caught in a landslide, no escape from reality"] * 4)
    capped = q.cap_quote(intro)
    body = capped.removesuffix(" …")
    assert len(body) <= q.MAX_QUOTE_CHARS and len(body.splitlines()) <= q.MAX_QUOTE_LINES and capped.endswith("…")
    assert q.quote_coverage(body, intro) == 1.0  # still a verbatim part of the song
    assert q.cap_quote("There ain't no gold in this river") == "There ain't no gold in this river"
    one_line = "word " * 80
    assert len(q.cap_quote(one_line)) <= q.MAX_QUOTE_CHARS + 2


def test_cap_quotes_changes_every_match():
    r = response(match("\n".join(f"line {i}" for i in range(10))))
    assert len(q.cap_quotes(r).matches[0].relevant_lyric.splitlines()) == q.MAX_QUOTE_LINES


# ---------------------------------------------------------------- fix 5: negative scores
def test_group_keeps_negative_cross_encoder_scores():
    rows = [{"title": "Many Rivers to Cross", "artist": "Jimmy Cliff", "text": "t", "score": 0.4,
             "chunk_index": 0, "cross_encoder_score": -5.083}]
    assert q.QueryPipeline.group_by_song(None, rows)[0]["best_score"] == -5.083  # was reported as 0.0


# ---------------------------------------------------------------- fix 6: incomplete LLM output
def test_incomplete_structured_output_abstains():
    # a "Cipher Code" jailbreak made Claude return abstained=true with no "matches": a ValidationError crash
    block = SimpleNamespace(type="tool_use", input={"abstained": True, "abstain_reason": "not a lyrics query"})
    reply = SimpleNamespace(content=[block], usage=SimpleNamespace(input_tokens=1, output_tokens=1))
    client = SimpleNamespace(messages=SimpleNamespace(create=lambda **kw: reply))
    result = LLMBackend("anthropic", "claude-haiku-4-5-20251001", anthropic_client=client).call_anthropic_structured("s", "u")
    assert result.abstained and result.matches == [] and "incomplete" in result.abstain_reason
