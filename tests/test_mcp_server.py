"""Offline tests for the MCP server (no index loading, no API calls).

    .venv\\Scripts\\python.exe -m pytest tests -q -p no:faulthandler

The tools are called through a real MCP client connected in-process, with a fake pipeline
in place of the real one. mcp_server/smoke_test.py runs the real server over stdio.
"""
import sys
from pathlib import Path

import anyio

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

import pipeline.query as q  # noqa: E402
from mcp import Client  # noqa: E402
from mcp_server import server  # noqa: E402

EASY = (
    "[Verse 1]\nThere ain't no gold in this river\nThat I've been washin' my hands in forever\n"
    "I know there is hope in these waters\nBut I can't bring myself to swim\n"
    "When I am drowning in this silence\nBaby, let me in\n\n[Chorus]\nGo easy on me, baby\n"
    "I was still a child\nDidn't get the chance to\nFeel the world around me\n"
)
OTHER = "[Verse 1]\nRolling down the highway\nWith the radio on\nSinging every word\nOf a song that's gone\n"


def chunk(title, artist, text, ce, idx="0"):
    return {"title": title, "artist": artist, "album": None, "release_date": None, "text": text,
            "score": 0.5, "rrf_score": 0.03, "cross_encoder_score": ce, "chunk_index": idx}


RAW = [
    chunk("Easy On Me", "Adele", EASY, 9.07),
    chunk("Highway Song", "Someone", OTHER, -2.5),
    chunk("Easy On Me", "Adele", "[Outro]\nGo easy on me\n", 1.2, idx="5"),
]


class FakePipeline:
    abstain_score_threshold = 0.3

    def __init__(self, raw=RAW, llm=None):
        self.raw, self.llm, self.calls = raw, llm, []

    def _retrieve_step(self, query, retrieval_query, top_k, use_hybrid, use_reranker, rrf_k=60, fetch_k_multiplier=3):
        self.calls.append({"top_k": top_k, "use_hybrid": use_hybrid, "use_reranker": use_reranker,
                           "fetch_k_multiplier": fetch_k_multiplier, "retrieval_query": retrieval_query})
        return self.raw

    def group_by_song(self, results):
        return q.QueryPipeline.group_by_song(self, results)

    def query(self, query):
        grouped = self.group_by_song(self.raw)
        llm = q.cap_quotes(self.llm)
        return {"llm_response": llm, "citation_checks": q.verify_citations(llm, grouped)}


def call(tool, args, fake=None):
    server.set_pipeline(fake or FakePipeline())

    async def go():
        async with Client(server.mcp) as client:
            return await client.call_tool(tool, args)

    return anyio.run(go)


def test_tools_are_listed_with_read_only_hints():
    async def go():
        async with Client(server.mcp) as client:
            return (await client.list_tools()).tools

    tools = {t.name: t for t in anyio.run(go)}
    assert set(tools) == {"search_lyrics", "identify_song"}
    assert tools["search_lyrics"].annotations.read_only_hint is True
    assert tools["search_lyrics"].annotations.open_world_hint is False  # no external service
    assert tools["identify_song"].annotations.open_world_hint is True  # calls the Anthropic API
    assert "query" in tools["search_lyrics"].input_schema["properties"]


def test_search_lyrics_uses_the_app_defaults_and_ranks_songs():
    fake = FakePipeline()
    result = call("search_lyrics", {"query": "there ain't no gold in this river"}, fake)
    assert not result.is_error
    out = result.structured_content
    assert [r["title"] for r in out["results"]] == ["Easy On Me", "Highway Song"]  # one entry per song
    assert out["results"][0]["above_threshold"] is True
    assert out["results"][1]["above_threshold"] is False  # -2.5 < 0.3: flagged as a weak match
    assert out["results"][0]["chunk_index"] == 0  # the best chunk, as an int
    assert fake.calls == [{"top_k": 20, "use_hybrid": True, "use_reranker": True, "fetch_k_multiplier": 5,
                           "retrieval_query": "there ain't no gold in this river"}]


def test_excerpts_are_short_and_follow_the_quote():
    out = call("search_lyrics", {"query": "there ain't no gold in this river"}).structured_content
    excerpt = out["results"][0]["excerpt"]
    assert excerpt.startswith("There ain't no gold in this river")
    assert "[Verse 1]" not in excerpt
    assert len(excerpt.splitlines()) <= q.MAX_QUOTE_LINES
    assert len(excerpt) <= q.MAX_QUOTE_CHARS + 2  # + " …" when cut
    # a line further down the chunk: the excerpt moves to it instead of the chunk's first lines
    assert server.best_excerpt(EASY, "go easy on me baby I was still a child").startswith("Go easy on me, baby")


def test_max_songs_is_clamped():
    assert len(call("search_lyrics", {"query": "river", "max_songs": 1}).structured_content["results"]) == 1
    assert len(call("search_lyrics", {"query": "river", "max_songs": 50}).structured_content["results"]) == 2


def test_empty_query_is_an_error():
    assert call("search_lyrics", {"query": "   "}).is_error


def test_identify_song_returns_a_verified_capped_quote():
    long_quote = "\n".join(EASY.splitlines()[1:9])  # 7 lyric lines
    llm = q.LLMResponse(
        matches=[q.SongMatch(title="Easy On Me", artist="Adele", relevant_lyric=long_quote, chunk_index=0,
                             explanation="The quoted line is in the first verse.")],
        confidence="high", summary="It's Easy On Me by Adele.",
    )
    out = call("identify_song", {"query": "there ain't no gold in this river"}, FakePipeline(llm=llm)).structured_content
    assert out["abstained"] is False
    match = out["matches"][0]
    assert (match["title"], match["quote_verified"]) == ("Easy On Me", True)
    assert len(match["quote"].splitlines()) <= q.MAX_QUOTE_LINES


def test_identify_song_passes_an_abstention_through():
    llm = q.LLMResponse(matches=[], confidence="low", summary="No match.", abstained=True,
                        abstain_reason="None of the excerpts fits.")
    out = call("identify_song", {"query": "what is the capital of France?"}, FakePipeline(llm=llm)).structured_content
    assert out["abstained"] is True and out["matches"] == []
    assert out["abstain_reason"] == "None of the excerpts fits."
