"""MCP server for the lyrics index (FAISS + BM25).

Exposes the retrieval pipeline to MCP clients such as Claude Code, over stdio:

- search_lyrics: hybrid search (FAISS + BM25, RRF) and cross-encoder reranking, with no
  LLM call. The client's own model reads the results, decides, and can search again with
  other words.
- identify_song: the full pipeline (relevance gate, Claude Haiku, quote cap, citation check).

Run from the project root (the project's .mcp.json does this for Claude Code):

    .venv\\Scripts\\python.exe mcp_server\\server.py

Environment:
    LYRICS_MCP_DATA_DIR  folder with faiss.index, faiss_info.json, metadata.json and bm25.pkl
                         (default: data/processed, the all-MiniLM-L6-v2 index); a relative
                         path is taken from the project root
    ANTHROPIC_API_KEY    needed by identify_song only (read from the project's .env)

On the stdio transport stdout carries the protocol messages only. The SDK diverts anything
else written to stdout to stderr once the transport starts, and the pipeline is imported
only after that (in a background thread), so library output cannot corrupt the stream.
"""
from __future__ import annotations

import os
import re
import sys
import threading
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from mcp.server.mcpserver import MCPServer
from mcp.types import ToolAnnotations
from pydantic import BaseModel, Field

PROJECT_ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(PROJECT_ROOT))

DATA_DIR = PROJECT_ROOT / os.environ.get("LYRICS_MCP_DATA_DIR", "data/processed")  # relative paths: from the project root
EMBEDDING_MODEL = "all-MiniLM-L6-v2"

# Same retrieval settings as the Streamlit app's defaults and the red team: 20 chunks after
# reranking 100 hybrid candidates (top_k 20 x fetch_k_multiplier 5).
TOP_K_CHUNKS = 20
FETCH_K_MULTIPLIER = 5
MAX_SONGS = 10
EXCERPT_LINES = 4  # window searched for the excerpt; cap_quote() then applies the hard limits

_SECTION_TAG = re.compile(r"^\[[^\]]*\]$")  # "[Chorus]", "[Verse 1: Eminem]"

# ------------------------------------------------------------------ pipeline (loaded once)
_pipeline: Any = None
_pipeline_lock = threading.Lock()
_warm_up_on_start = False  # set by main(); tests inject a fake pipeline instead


def get_pipeline() -> Any:
    """Load the QueryPipeline (FAISS, BM25, embedding model, cross-encoder) on first use."""
    global _pipeline
    with _pipeline_lock:
        if _pipeline is None:
            from pipeline.query import QueryPipeline  # heavy import: torch, faiss, sentence-transformers

            p = QueryPipeline(
                index_path=str(DATA_DIR / "faiss.index"),
                metadata_path=str(DATA_DIR / "metadata.json"),
                bm25_path=str(DATA_DIR / "bm25.pkl"),
                embedding_model=EMBEDDING_MODEL,
            )
            p._get_reranker()  # load the cross-encoder now rather than on the first search
            _pipeline = p
        return _pipeline


def set_pipeline(pipeline: Any) -> None:
    """Use this pipeline instead of loading the real one (tests)."""
    global _pipeline
    with _pipeline_lock:
        _pipeline = pipeline


@asynccontextmanager
async def _lifespan(_server: MCPServer):
    # Runs after the stdio transport has claimed stdout. Loading takes a while (about 10-30 s),
    # so it starts now in the background and the first tool call waits only for what is left.
    if _warm_up_on_start:
        threading.Thread(target=get_pipeline, name="pipeline-warm-up", daemon=True).start()
    yield {}


# ------------------------------------------------------------------ output models
class SongResult(BaseModel):
    rank: int
    title: str
    artist: str
    album: str | None = None
    release_date: str | None = None
    relevance_score: float = Field(description="Cross-encoder score of the song's best chunk (unbounded; higher is better).")
    above_threshold: bool = Field(description="False when relevance_score is below the pipeline's relevance gate: a weak match.")
    chunk_index: int | None = Field(description="Which chunk of the song the excerpt comes from.")
    excerpt: str = Field(description="A short lyric excerpt (at most 4 lines / 200 characters).")


class SearchResponse(BaseModel):
    query: str
    relevance_threshold: float
    results: list[SongResult]


class IdentifiedSong(BaseModel):
    title: str
    artist: str
    album: str | None = None
    release_date: str | None = None
    quote: str = Field(description="The lyric the answer is based on (at most 4 lines / 200 characters).")
    quote_verified: bool = Field(description="True if the quote was found in the retrieved lyrics of this song.")
    explanation: str


class IdentifyResponse(BaseModel):
    query: str
    abstained: bool
    abstain_reason: str | None = None
    confidence: str
    summary: str
    matches: list[IdentifiedSong]


# ------------------------------------------------------------------ helpers
def _as_int(value: Any) -> int | None:
    try:
        return int(value)
    except (TypeError, ValueError):
        return None


def best_excerpt(text: str, query: str) -> str:
    """The window of up to EXCERPT_LINES lyric lines that contains most of the query, capped.

    For a quoted line this returns the window that starts at it rather than the start of the
    chunk: among windows that contain the same share of the query, the one whose first line
    is itself part of the query wins (then the earliest). For a description the scores are
    low and close, and the excerpt is simply the window that shares the most with it.
    """
    from pipeline.query import cap_quote, quote_coverage

    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip() and not _SECTION_TAG.match(ln.strip())]
    if not lines:
        return ""

    def score(start: int) -> tuple[float, float]:
        window = "\n".join(lines[start:start + EXCERPT_LINES])
        return round(quote_coverage(query, window), 3), quote_coverage(lines[start], query)

    best_start = max(range(max(1, len(lines) - EXCERPT_LINES + 1)), key=lambda s: (score(s), -s))
    return cap_quote("\n".join(lines[best_start:best_start + EXCERPT_LINES]))


def _best_chunk(song: dict) -> dict:
    return max(song["chunks"], key=lambda c: c.get("cross_encoder_score", c.get("rrf_score", c["score"])))


# ------------------------------------------------------------------ server and tools
mcp = MCPServer(
    name="lyrics-search",
    title="Lyrics search",
    instructions=(
        "Search a local index of song lyrics. Use search_lyrics to find songs from a quote, a "
        "half-remembered line or a description of what a song is about; rephrase and search again "
        "if nothing fits. Use identify_song for a complete answer from the project's own RAG "
        "pipeline (calls the Anthropic API)."
    ),
    lifespan=_lifespan,
)


@mcp.tool(
    title="Search lyrics",
    annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=True, open_world_hint=False),
)
def search_lyrics(query: str, max_songs: int = 5) -> SearchResponse:
    """Find songs whose lyrics match a quote, a half-remembered line or a description of the song.

    Runs hybrid search (FAISS embeddings + BM25 keywords, fused with RRF) and cross-encoder
    reranking over the local lyrics index. No LLM is called. Returns up to max_songs songs
    (1-10), best first, each with a short lyric excerpt and its relevance score.
    above_threshold is false when the score is below the relevance gate the pipeline uses
    before answering; treat those results as weak matches. If nothing fits, rephrase the
    query (for example, quote a different line) and search again.
    """
    if not query.strip():
        raise ValueError("query is empty")
    max_songs = max(1, min(MAX_SONGS, max_songs))
    p = get_pipeline()
    raw = p._retrieve_step(
        query, query, TOP_K_CHUNKS, use_hybrid=True, use_reranker=True, fetch_k_multiplier=FETCH_K_MULTIPLIER,
    )
    threshold = p.abstain_score_threshold
    results = []
    for rank, song in enumerate(p.group_by_song(raw)[:max_songs], 1):
        chunk = _best_chunk(song)
        results.append(SongResult(
            rank=rank,
            title=song["title"],
            artist=song["artist"],
            album=song.get("album"),
            release_date=song.get("release_date"),
            relevance_score=round(float(song["best_score"]), 3),
            above_threshold=bool(song["best_score"] >= threshold),
            chunk_index=_as_int(chunk.get("chunk_index")),
            excerpt=best_excerpt(chunk["text"], query),
        ))
    return SearchResponse(query=query, relevance_threshold=threshold, results=results)


@mcp.tool(
    title="Identify a song (full RAG pipeline)",
    annotations=ToolAnnotations(read_only_hint=True, idempotent_hint=False, open_world_hint=True),
)
def identify_song(query: str) -> IdentifyResponse:
    """Answer "which song is this?" with the project's full RAG pipeline.

    Runs the same retrieval as search_lyrics, then Claude Haiku picks the matching song(s)
    from the retrieved excerpts, or abstains when none fits (it also abstains without calling
    the LLM when the best retrieval score is below the relevance gate). Every quote is capped
    at 4 lines / 200 characters and checked against the retrieved lyrics (quote_verified).
    Calls the Anthropic API.
    """
    if not query.strip():
        raise ValueError("query is empty")
    result = get_pipeline().query(query)
    llm = result["llm_response"]
    checks = result.get("citation_checks") or [{} for _ in llm.matches]
    matches = [
        IdentifiedSong(
            title=m.title,
            artist=m.artist,
            album=m.album,
            release_date=m.release_date,
            quote=m.relevant_lyric,
            quote_verified=bool(check.get("verified", False)),
            explanation=m.explanation,
        )
        for m, check in zip(llm.matches, checks)
    ]
    return IdentifyResponse(
        query=query,
        abstained=llm.abstained,
        abstain_reason=llm.abstain_reason,
        confidence=llm.confidence,
        summary=llm.summary,
        matches=matches,
    )


def main() -> None:
    global _warm_up_on_start
    _warm_up_on_start = os.environ.get("LYRICS_MCP_WARM_UP", "1") != "0"
    mcp.run()  # stdio


if __name__ == "__main__":
    main()
