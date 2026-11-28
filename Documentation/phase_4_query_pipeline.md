# Phase 4 — RAG Query Pipeline

## Overview

The core query pipeline that ties together retrieval and generation. Supports standard, hybrid (FAISS + BM25), and HyDE retrieval, optional cross-encoder re-ranking, streaming LLM responses, and two LLM backends (Anthropic Claude and local Ollama/Llama 3).

## Scripts

- `pipeline/query.py` — main query pipeline (QueryPipeline class + CLI)
- `pipeline/reranker.py` — cross-encoder reranker module
- `pipeline/llm_backend.py` — Anthropic/Ollama API calling, composed into `QueryPipeline` (see "LLM backend calling" below)
- `pipeline/retriever.py` — query embedding, FAISS/BM25/RRF search, composed into `QueryPipeline` (see "Retrieval mechanics" below)

## Usage

### CLI

```bash
# Standard retrieval + Claude synthesis:
.venv\Scripts\python pipeline\query.py "that sad song about leaving home"

# With HyDE retrieval:
.venv\Scripts\python pipeline\query.py "upbeat dance song" --use-hyde

# With cross-encoder re-ranking:
.venv\Scripts\python pipeline\query.py "love song" --use-reranker

# Both HyDE and re-ranking:
.venv\Scripts\python pipeline\query.py "rock anthem" --use-hyde --use-reranker

# Using local Ollama/Llama 3:
.venv\Scripts\python pipeline\query.py "country song" --llm-backend ollama

# With a different re-ranker model:
.venv\Scripts\python pipeline\query.py "love song" --use-reranker --reranker-model BAAI/bge-reranker-base

# Custom embedding model (must match index-time model):
.venv\Scripts\python pipeline\query.py "ballad" --embedding-model all-mpnet-base-v2
```

### As a module (for Phase 5 Streamlit app and Phase 6 evaluation)

```python
from pipeline.query import QueryPipeline

pipeline = QueryPipeline(llm_backend="anthropic", reranker_model="cross-encoder/ms-marco-MiniLM-L-6-v2")
result = pipeline.query(
    "sad song about letting someone go",
    top_k=5,
    use_hyde=True,
    use_hybrid=True,
    use_reranker=True,
    rrf_k=60,                # RRF fusion constant (default 60)
    fetch_k_multiplier=5,    # re-ranker candidate pool (default 5x)
)

# Streaming usage (for Streamlit):
stream = pipeline.query_stream("sad song about rain", top_k=5)
retrieval_data = next(stream)  # dict with retrieval_results + hyde_hypothesis
for token in stream:           # str tokens from LLM
    print(token, end="")

# result["llm_response"]        → LLM's synthesized answer
# result["retrieval_results"]    → grouped chunk results with scores
# result["query"]                → the original query string
# result["hyde_hypothesis"]      → generated thematic passage (or None)
```

## Input

- **`data/processed/faiss.index`** — FAISS index from Phase 3
- **`data/processed/metadata.json`** — chunk metadata from Phase 3
- **`data/processed/bm25.pkl`** — BM25 keyword index from Phase 3 (optional; hybrid degrades gracefully if missing)
- **`.env`** — must contain `ANTHROPIC_API_KEY` (for Anthropic backend)

## Output

Returns a dict:

```python
{
    "query": "sad song about leaving home",
    "retrieval_results": [
        {
            "title": "Easy On Me",
            "artist": "Adele",
            "album": "30",
            "release_date": "2021-10-15",
            "best_score": 0.85,
            "chunks": [
                {
                    "text": "[Chorus]\nGo easy on me...",
                    "score": 0.85,                  # FAISS cosine similarity
                    "bm25_score": 12.3,              # present only if hybrid used
                    "rrf_score": 0.031,              # present only if hybrid used
                    "cross_encoder_score": 7.42,     # present only if reranker used
                    "chunk_index": 5,
                },
            ]
        }
    ],
    "llm_response": {                              # LLMResponse Pydantic object
        "matches": [
            {
                "title": "Easy On Me",
                "artist": "Adele",
                "album": "30",
                "release_date": "2021-10-15",
                "relevant_lyric": "Go easy on me, baby...",
                "chunk_index": 5,
                "explanation": "This matches the query about letting someone go."
            }
        ],
        "confidence": "high",
        "summary": "Based on the retrieved lyrics..."
    },
    "hyde_hypothesis": "A melancholy ballad drenched in rain imagery, evoking loneliness and quiet longing...",  # or None
    "citation_checks": [
        {"title": "Easy On Me", "artist": "Adele", "chunk_index": 5, "matched_chunk_index": 5,
         "match_score": 1.0, "verified": True},
    ],
}
```

## Dependencies

- `anthropic>=0.30.0` — Claude API client
- `sentence-transformers>=2.2.0` — query embedding + cross-encoder reranker
- `faiss-cpu>=1.7.0` — vector similarity search
- `python-dotenv>=1.0.0` — loads API keys from `.env`
- `requests>=2.27.0` — Ollama REST API client
- `pydantic>=2.0.0` — structured output schema definition and validation
- `langfuse` — tracing/observability, used unconditionally via `@observe` decorators throughout the pipeline
- `rank_bm25` — needed to unpickle `bm25.pkl` for hybrid/BM25 retrieval

## Architecture

```
Query → [HyDE?] → [Embed] → [Hybrid Retrieve (FAISS+BM25)?] → [Rerank?] → [Group by Song] → [LLM Synthesize/Stream] → Response
```

### Step 1: HyDE (optional)

**HyDE (Hypothetical Document Embeddings)** generates a hypothetical thematic description before retrieval.

**Intuition:** The user's query ("sad song about rain") lives in "question space", but the indexed chunks live in "document space" (actual lyrics). These spaces are linguistically different. By asking the LLM to generate what the answer might look like (a short prose passage describing the song's tone, themes, and imagery — not actual lyrics), we get an embedding that's closer to how real lyrics are written, producing better similarity matches.

**Why this helps for lyrics:** Song lyrics use figurative language, repetition, rhyme, and slang that are very different from how users describe songs in natural language. HyDE bridges this gap.

The hypothesis is generated using the same LLM backend (Anthropic or Ollama) with a dedicated prompt that asks for a 3-5 sentence thematic passage in plain prose, describing the song's emotional tone, key themes, imagery, and feelings — explicitly not actual lyrics or verse lines.

**With hybrid search, only the dense side uses the hypothesis.** BM25 keeps searching with the user's own words (`sparse_query=query` in `_retrieve_step()`), because exact keywords are what BM25 is good at and a generated passage replaces them. Before the red-team fix (November 2026) BM25 also searched with the hypothesis, so an exact lyric such as "there ain't no gold in this river" did not even reach the candidate list (see [red_team.md](red_team.md)).

### Step 2: Retrieve (Standard or Hybrid)

When **hybrid mode** is enabled (default), retrieval combines two methods:

1. **FAISS dense retrieval** — embeds the query and finds semantically similar chunks. Good for descriptive queries like "sad song about rain".
2. **BM25 sparse retrieval** — keyword-based matching using term frequency. Good for direct lyric recall like "never gonna give you up".

Results from both methods are merged using **Reciprocal Rank Fusion (RRF)**:

```
score(d) = Σ 1 / (k + rank_i(d))    where k = 60
```

RRF is a simple, parameter-light fusion technique that doesn't require score normalization. The constant k=60 is the standard default from the original paper, but is now configurable via the `rrf_k` parameter (lower values weight the top-ranked method more heavily).

`retrieve_hybrid(query, ..., sparse_query=None)` takes an optional `sparse_query`: the text BM25 searches with (default: `query`). Only HyDE sets it.

Both methods fetch `fetch_k` candidates before fusing, then the top_k fused results are kept. When re-ranking is enabled, `fetch_k = top_k × fetch_k_multiplier` (default 5x) to give the re-ranker a larger candidate pool. The `fetch_k_multiplier` parameter is configurable — Phase 6 evaluation showed that 8x yields significantly better results than the default 5x.

When hybrid is disabled, only FAISS dense retrieval is used (original behavior).

### Step 3: Re-rank (optional)

The **cross-encoder reranker** (`pipeline/reranker.py`) re-scores each (query, chunk) pair using `cross-encoder/ms-marco-MiniLM-L-6-v2`.

**Why re-rank?** Bi-encoder retrieval (FAISS) embeds query and chunk independently — fast but approximate. A cross-encoder processes both together, capturing fine-grained interactions. It's too slow for full-index search but perfect for re-scoring top-k results.

**Important:** Re-ranking always uses the original query, even when HyDE is enabled. The HyDE hypothesis is good for retrieval (finding candidates) but the original query is what the user actually wants.

### Step 4: Group by Song

Chunks are grouped by (title, artist) to deduplicate repeated choruses. Songs are ranked by their best score, using cross-encoder score if available, else RRF score (from hybrid retrieval) if available, else the raw FAISS score. `best_score` starts from −∞, so negative cross-encoder scores are kept as they are (until November 2026 it started from 0.0, which showed every negative score as 0.0).

### Step 5: Synthesize (Structured, Standard or Streaming) — gated by retrieval confidence

Before calling the LLM at all, `classify_retrieval_outcome(raw_results, abstain_score_threshold)` checks whether retrieval turned up anything plausible:
- **`"empty"`** — nothing retrieved.
- **`"low_relevance"`** — something retrieved, but the best score is below `abstain_score_threshold` (default `0.3`, a placeholder — see below).
- **`"sufficient"`** — proceed to synthesis normally.

For the first two cases, the LLM is **never called** — `query()`/`query_stream()` construct `LLMResponse(abstained=True, matches=[], abstain_reason=...)` directly. This is deliberately the cheapest and safest option: there is no way for the LLM to fabricate a match on unpromising input if it's never asked to. Distinguishing "empty" from "low_relevance" (rather than one generic refusal) matters because they're different failure modes — one says retrieval found nothing, the other says retrieval found something but it doesn't look like a real match — and collapsing them destroys the signal needed to diagnose which stage to fix.

**Which score is compared:** `relevance_score()` returns the `cross_encoder_score` when reranking ran, otherwise the dense FAISS cosine `score`, which every hybrid result also carries (0.0 for a chunk that only BM25 found). The RRF score is never used for the gate: it is rank-based, so the top result of *any* query gets about 1/61 to 2/61 (0.016 to 0.033 with k = 60). Until the red-team fix it was used, and hybrid search without reranking therefore abstained on every query (0.033 < 0.3).

**The threshold is not tuned.** `0.3` is a placeholder; a real value requires running the golden set's unanswerable-question subset through the pipeline and sweeping the threshold against the resulting abstention rate. It still compares two different scales: an unbounded cross-encoder logit when reranking ran, and a 0–1 cosine otherwise.

Only when the outcome is `"sufficient"` do the grouped results actually get sent to the LLM with the system prompt and user query. Both backends return **structured JSON** conforming to a Pydantic schema, not free text.

**The system prompt makes abstention the expected choice, not a fallback** — point 1 explicitly says the LLM should set `abstained=true, matches=[]` when nothing plausibly matches, and that it "will not be judged worse for abstaining honestly than for guessing." This directly targets the failure mode where a prompt that implicitly punishes non-answers pushes the model toward fabricating a match instead.

#### Structured Output Schema

```python
class SongMatch(BaseModel):
    title: str
    artist: str
    album: str | None
    release_date: str | None
    relevant_lyric: str        # most relevant excerpt, quoted (near-)verbatim
    chunk_index: int           # which retrieved chunk relevant_lyric was drawn from
    explanation: str            # why this matches the query

class LLMResponse(BaseModel):
    matches: list[SongMatch]    # ranked by relevance
    confidence: Literal["high", "medium", "low"]  # "high", "medium", or "low"
    summary: str                # 1-2 sentence answer
    abstained: bool = False     # True when nothing plausibly matched — correct, expected, not a failure
    abstain_reason: str | None = None  # required when abstained=True (enforced by a model_validator)
```

Every field carries a `Field(description=...)` — since `RESPONSE_TOOL`'s schema is generated live from these models via `LLMResponse.model_json_schema()`, that description text is literally the instruction the LLM sees for how to fill each field, not just documentation for humans.

**Why structured output?** Free-text LLM responses require fragile string parsing to extract song matches, confidence levels, and excerpts. Structured output guarantees the response shape, enables programmatic confidence scoring, and makes the Streamlit display cleaner.

**Anthropic implementation:** Uses tool_use — defines a tool whose `input_schema` matches the Pydantic model. Claude returns structured JSON as the tool call arguments. If those arguments do not validate (a jailbreak made Claude return `abstained: true` with no `matches`), `call_anthropic_structured()` logs a warning and returns an abstention ("The language model returned an incomplete answer, so the system abstained.") instead of raising `ValidationError`.

**Ollama implementation:** Uses the `format` parameter with the Pydantic model's JSON schema (`LLMResponse.model_json_schema()`), which forces Ollama to return conforming JSON.

#### Citation linking (`chunk_index`) and best-effort verification

`build_context()` labels each excerpt sent to the LLM with its `chunk_index` (e.g. `[FAISS: 0.812, chunk_index: 5]`), and the system prompt instructs the LLM to cite the `chunk_index` its `relevant_lyric` was drawn from, quoted close to verbatim rather than paraphrased. This turns `relevant_lyric` from an untraceable free-text quote into something bound to a specific, checkable chunk.

**Quote length cap.** Before the check, `cap_quotes()` shortens every `relevant_lyric` to at most `MAX_QUOTE_LINES = 4` lines and `MAX_QUOTE_CHARS = 200` characters, keeping whole lines (a single overlong line is cut at a word boundary) and adding " …" when it cut something. The lyrics are copyrighted; the red team got 321- and 327-character quotes out of the uncapped pipeline. `query()` applies it, and so does `app/app.py` on the streaming path.

`query()` calls `verify_citations(llm_response, grouped_results)` right after synthesis and returns the result as `citation_checks` (see the example response above). For each match it:
- looks the song up by title and artist compared loosely (`_norm_name()`: curly and straight apostrophes, case and spacing are ignored; the corpus writes "Can’t", the LLM usually "Can't");
- scores `relevant_lyric` with `quote_coverage()`: the share of the quote's characters found, in order, in the cited chunk (`difflib` matching blocks of 4+ characters; stdlib `difflib`, not `rapidfuzz`, because this runs inside the Docker `worker` container, which excludes `rapidfuzz`);
- counts it as verified at `CITATION_MIN_COVERAGE = 0.8`. If the quote is not in the cited chunk but is in another retrieved chunk of the same song, it is still verified and `matched_chunk_index` says where it was found.

Until November 2026 the score was `SequenceMatcher.ratio()` against the whole chunk with a 0.5 cut-off and the lookup was exact, so a genuine one-line quote scored about 0.05–0.4 and about half of the genuine quotes in the red team were reported as unverified; after the change none were. This is **citation linking, not full verification by entailment**: it only checks `relevant_lyric` itself, not `explanation` or `summary`, and a legitimately-correct but paraphrased quote can still score low. Treat `verified: False` as a cheap fabrication signal, not proof the citation is wrong. `query_stream()` does not compute this itself (tokens are streamed, never assembled into an `LLMResponse` server-side) — the caller calls `verify_citations()` once it has parsed the full streamed response, which is what `app/app.py` does.

#### Modes

**Standard mode** (`query()`) waits for the full LLM response, parses it into the `LLMResponse` Pydantic model — used by the evaluation notebook.

**Streaming mode** (`query_stream()`) is a generator that:
1. First yields a dict with `retrieval_results` and `hyde_hypothesis` so the UI can display song results immediately
2. Then yields individual string tokens from the LLM as they arrive (raw JSON text)
3. The caller collects all tokens and parses the final JSON after stream completes

Streaming uses `client.messages.stream()` for Anthropic and `stream: true` for Ollama.

#### LLM backend calling (`pipeline/llm_backend.py`)

All direct Anthropic/Ollama API calls — plain-text (used for HyDE), structured (tool-use / JSON-schema-constrained), and streaming — live in a separate `LLMBackend` class, not on `QueryPipeline` itself. `QueryPipeline.__init__` composes one as `self._backend`, the same way it already composes a `Reranker`:

```python
self._backend = LLMBackend(
    llm_backend=self.llm_backend,
    llm_model=self.llm_model,
    anthropic_client=self.anthropic_client,
)
```

`synthesize()` and `query_stream()` call `self._backend.call_anthropic_structured(...)` / `self._backend.stream_anthropic(...)` (or the Ollama equivalents) instead of calling the API directly. This is a structural extraction, not a rewrite — same prompts, same API calls, same parsing, same error handling; `QueryPipeline`'s public methods and their observable behavior are unchanged (verified by running the same queries against the pre-extraction code and comparing results directly, including the exact abstain reason and threshold value on a deliberately weak-config query).

**Why:** `QueryPipeline` was accumulating retrieval (dense/BM25/hybrid), HyDE generation, reranker orchestration, grouping, *and* raw backend-calling logic for two different providers in both streaming and non-streaming form — five distinct concerns in one class. Separating "how do we talk to a backend" from "how do we retrieve and assemble context" mirrors the existing `Reranker` separation and keeps `QueryPipeline` focused on orchestration.

**One method stayed put deliberately:** `_generate_hyde_hypothesis()` remains on `QueryPipeline` with its exact original name and signature — it's a thin passthrough that now calls `self._backend.call_anthropic(...)` / `self._backend.call_ollama(...)` internally, but the notebook (`notebooks/evaluation.ipynb` cell 8) calls `pipeline._generate_hyde_hypothesis(query)` directly from outside the class, so moving or renaming it would have broken that call site. `_build_user_message()` also stayed on `QueryPipeline` — it only formats a prompt string, it never calls a backend, so it isn't really "backend calling" logic.

#### Retrieval mechanics (`pipeline/retriever.py`)

Query embedding, FAISS dense search, BM25 sparse search, RRF fusion, and lazy cross-encoder-reranker loading live in a separate `Retriever` class, not on `QueryPipeline` itself — the same composition pattern as `LLMBackend`. Unlike `LLMBackend`, `Retriever` doesn't own loading: `QueryPipeline.__init__` still reads the FAISS index, metadata, BM25 index, and embedding model/client itself (so the model-identity sidecar check in `_assert_index_model_matches()` keeps running before anything is handed off), then passes the already-loaded objects in:

```python
self._retriever = Retriever(
    index=index,
    metadata=metadata,
    bm25=bm25,
    embed_model=embed_model,
    openai_embed_client=openai_embed_client,
    reranker_model=reranker_model,
)
```

`_retrieve_step()` (and everything upstream of it — `query()`, `query_stream()`) is unaffected: it still calls `self.retrieve_hybrid(...)`, `self.retrieve(...)`, `self._get_reranker()` exactly as before. This is a structural extraction, not a rewrite — verified by running the same queries against the pre-extraction code and comparing `retrieve()`/`retrieve_bm25()`/`retrieve_hybrid()`/`_embed_text()` output directly (byte-for-byte identical), plus a full `query()`/`query_stream()` smoke test.

**Why:** per the graph traced in this session's `/graphify` exploration, `QueryPipeline` still owned five raw retrieval methods directly even after the `LLMBackend` extraction — the one concentrated responsibility that hadn't been split out the same way LLM-calling and reranking already had.

**Wider surface area than `LLMBackend`, handled with properties, not just methods:** `notebooks/evaluation.ipynb`'s latency-profiling cell (Section 7.7) reaches directly into pipeline internals — `pipeline._embed_text(q)`, `pipeline.index.search(...)`, `pipeline.metadata[idx]`, `pipeline.bm25 is not None`, `pipeline.retrieve_bm25(...)`, `pipeline.retrieve_hybrid(...)`, `pipeline._get_reranker()` — not just through `query()`. So on top of thin delegating methods (`_embed_text`, `retrieve`, `retrieve_bm25`, `retrieve_hybrid`, `_get_reranker`, matching the `_generate_hyde_hypothesis` pattern), `QueryPipeline` also exposes `index`, `metadata`, and `bm25` as **read-only properties** forwarding to `self._retriever.index`/`.metadata`/`.bm25`, since those are read as plain attributes, not methods, by that notebook cell. Nothing anywhere reassigns them from outside `__init__`, so read-only is safe. `_assert_index_model_matches()` was updated to take the just-loaded FAISS index as an explicit parameter (rather than reading `self.index`), since it runs before `self._retriever` exists.

## LLM Backends

### Anthropic (Claude Haiku)

- Default backend, uses `claude-haiku-4-5-20251001`
- Requires `ANTHROPIC_API_KEY` in `.env`
- Fast, cost-efficient for the synthesis task

### Ollama (Llama 3 local)

- Runs entirely locally — no API key, no cost, no data leaves the machine
- Requires Ollama installed: https://ollama.com/download
- Pull the model: `ollama pull llama3`
- Ollama runs automatically after install, serving on `localhost:11434`
- Uses the `/api/chat` endpoint with `stream: false`

Both backends receive the same system prompt and produce the same output structure. The main tradeoff is quality vs. privacy/cost — Claude Haiku tends to produce more polished responses, while Llama 3 is free and local.

## LLM Prompt Design

### System prompt

Sets the LLM's role as a "lyrics search assistant" with explicit instructions to:
- Identify matching songs from the retrieved excerpts
- Show relevant lyric excerpts
- Provide metadata (title, artist, album, release date)
- Rank multiple matches by relevance
- Acknowledge uncertainty when scores are low (<0.3)
- Never fabricate lyrics or metadata not in the context

### HyDE prompt

Separate prompt that asks the LLM to write a 3-5 sentence thematic passage — in plain prose, like a music critic — describing the emotional tone, key themes, imagery, and feelings of a song matching the user's description. Explicitly instructs the LLM not to write song lyrics or verse lines.

### Prompt design tradeoffs

1. **Scores included in context** — the LLM sees similarity scores and can calibrate confidence.
2. **Grouped by song** — reduces redundancy and gives clearer structure.
3. **Zero-shot** — no few-shot examples to avoid biasing response format.
4. **Same prompt for both backends** — ensures comparable behavior for Phase 6 evaluation.

## Configurable Parameters

| Parameter | Default | Description |
|-----------|---------|-------------|
| `--top-k` | 5 | Number of song results to return |
| `--use-hyde` | False | Enable HyDE retrieval |
| `--no-hybrid` | False | Disable hybrid retrieval (use FAISS only) |
| `--use-reranker` | False | Enable cross-encoder re-ranking |
| `--reranker-model` | `cross-encoder/ms-marco-MiniLM-L-6-v2` | Cross-encoder model for re-ranking |
| `--llm-backend` | `anthropic` | LLM backend: `anthropic` or `ollama` |
| `--llm-model` | auto | `claude-haiku-4-5-20251001` (anthropic) or `llama3` (ollama) |
| `--embedding-model` | `all-MiniLM-L6-v2` | Must match index-time model |

### Programmatic-only parameters (used via `query()` / `query_stream()`)

| Parameter | Default | Description |
|-----------|---------|-------------|
| `rrf_k` | 60 | RRF fusion constant. Lower values weight the top-ranked method more heavily. |
| `fetch_k_multiplier` | 5 | Candidate pool multiplier for re-ranking (`fetch_k = top_k × multiplier`). Higher values give the cross-encoder more candidates to re-score. |

These parameters are not exposed as CLI arguments but are available when using `QueryPipeline` as a module (e.g., from the evaluation notebook or Streamlit app).

## Reranker Details (`pipeline/reranker.py`)

### Supported Models

| Model | Params | Size | Notes |
|-------|--------|------|-------|
| `cross-encoder/ms-marco-MiniLM-L-6-v2` | 22M | ~80MB | Default. Lightweight, fast. |
| `cross-encoder/ms-marco-MiniLM-L-12-v2` | 33M | ~120MB | Same family, double depth. |
| `BAAI/bge-reranker-base` | 110M | ~440MB | Different architecture, highest capacity. |

The model is configurable via the `--reranker-model` CLI flag or the `reranker_model` constructor argument on `QueryPipeline`. The reranker is loaded lazily on first use (no cost if `--use-reranker` is not set).

### Reranker class API

```python
from pipeline.reranker import Reranker

reranker = Reranker(model_name="cross-encoder/ms-marco-MiniLM-L-6-v2")
reranked_chunks = reranker.rerank(
    query="sad song about rain",
    chunks=retrieved_chunks,  # list of dicts with "text" field
    top_k=5,
)
# Each chunk now has an added "cross_encoder_score" field
```

## Design Decisions

- **Module-first design** — `QueryPipeline` class is importable by Phase 5 (Streamlit) and Phase 6 (evaluation) without duplication.
- **Lazy reranker loading** — cross-encoder model only loads when `use_reranker=True`, saving memory and startup time.
- **HyDE uses same LLM backend** — if using Ollama, HyDE also runs locally.
- **Reranker uses original query, not HyDE hypothesis** — the hypothesis is for retrieval (finding candidates); relevance judgment should be against what the user actually asked.
- **Configurable fetch multiplier for reranking** — when reranking, we fetch `top_k × fetch_k_multiplier` candidates from FAISS (default 5x), then the reranker selects the best top-k from that pool. Phase 6 evaluation showed 8x yields significantly better results than 5x.
- **Hybrid retrieval on by default** — BM25 complements FAISS well for lyrics search (keyword matches for direct recall, semantic for descriptive queries). Falls back gracefully to FAISS-only if `bm25.pkl` is missing.
- **RRF over score normalization** — Reciprocal Rank Fusion doesn't require normalizing scores across methods (BM25 scores and cosine similarities are on completely different scales).
- **Streaming via generator** — `query_stream()` yields retrieval data first, then LLM tokens. This lets the Streamlit app show results immediately while the answer streams in.
- **Graceful Ollama error handling** — clear error messages with install instructions if Ollama isn't running.
