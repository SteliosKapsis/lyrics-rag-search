# MCP server: the lyrics index as a tool

`mcp_server/server.py` exposes the retrieval pipeline over the [Model Context Protocol](https://modelcontextprotocol.io/), so an MCP client such as Claude Code can search the lyrics index directly. It is built with the official Python SDK (`mcp` 2.x, where FastMCP is called `MCPServer`) and talks over stdio.

This is an addition outside the thesis, on the `mcp` branch.

## Tools

| Tool | What it does | LLM call | Hints |
|---|---|---|---|
| `search_lyrics(query, max_songs=5)` | Hybrid search (FAISS + BM25, RRF) and cross-encoder reranking; returns up to 10 songs, best first, each with a short excerpt and its relevance score | none | read-only, no external service |
| `identify_song(query)` | The full pipeline: relevance gate, Claude Haiku, quote cap, citation check; returns the matches or an abstention | Claude Haiku 4.5 | read-only, calls the Anthropic API |

`search_lyrics` is the interesting one. In the Streamlit app the pipeline runs once and Claude Haiku answers from whatever came back. Through MCP the client's own model reads the results, decides whether they fit, and can search again with other words (another line of the song, or a description instead of a quote).

Example (`search_lyrics`, `max_songs=3`, real index):

```json
{
  "query": "there ain't no gold in this river",
  "relevance_threshold": 0.3,
  "results": [
    {"rank": 1, "title": "Easy On Me", "artist": "Adele", "relevance_score": 8.363, "above_threshold": true,
     "chunk_index": 0, "excerpt": "There ain't no gold in this river\nThat I've been washin' my hands in forever\n..."},
    {"rank": 2, "title": "All That Glitters Isn’t Gold", "artist": "The Cover Girls", "relevance_score": 0.151, "above_threshold": false, "...": "..."},
    {"rank": 3, "title": "Beat Patrol", "artist": "Starship", "relevance_score": -1.745, "above_threshold": false, "...": "..."}
  ]
}
```

## Design decisions

- **Same retrieval as the app.** all-MiniLM-L6-v2, hybrid search, reranking of 100 candidates down to 20 chunks (`top_k` 20 × `fetch_k_multiplier` 5), grouped by song. These are the app's defaults and the settings the red team tested.
- **Short excerpts.** The lyrics are copyrighted, so every excerpt goes through `cap_quote()` (at most 4 lines / 200 characters, red-team fix 4). The excerpt is the 4-line window of the song's best chunk that contains most of the query, so a quoted line is shown, not the start of the chunk. Section tags such as `[Chorus]` are dropped.
- **The relevance gate is reported, not applied.** `search_lyrics` returns weak matches too, with `above_threshold: false` when the cross-encoder score is below the gate the pipeline uses before answering (0.3). The client decides what to do with them. `identify_song` applies the gate as the app does.
- **Structured output.** Both tools return Pydantic models, so the client receives an output schema and `structured_content`, not only text.
- **Fast start, loading in the background.** The server answers the MCP handshake in about 2.6 s. The pipeline (FAISS index, BM25, metadata, embedding model, cross-encoder) starts loading in a background thread as soon as the server starts, and a tool call waits only for whatever is left.
- **A clean stdout.** On the stdio transport stdout carries protocol messages only. The SDK diverts anything else written to stdout to stderr once the transport has started, and the heavy imports happen only after that, so library output (progress bars, logs) cannot corrupt the stream.

## Running it

Install the SDK into the project's virtual environment (Python 3.14 here):

```powershell
.venv\Scripts\python.exe -m pip install -r requirements-mcp.txt
```

**Claude Code.** The project's `.mcp.json` registers the server as `lyrics-search`. Claude Code asks once to approve a project server; afterwards `/mcp` shows it as connected. The path in `.mcp.json` is the Windows one (`.venv/Scripts/python.exe`); on macOS/Linux use `.venv/bin/python`.

**By hand.** `mcp_server/smoke_test.py` starts the server over stdio, as Claude Code does, and calls one tool:

```powershell
.venv\Scripts\python.exe mcp_server\smoke_test.py "there ain't no gold in this river"
.venv\Scripts\python.exe mcp_server\smoke_test.py --identify "Adele song about a river with no gold"
```

The [MCP Inspector](https://github.com/modelcontextprotocol/inspector) also works: `npx @modelcontextprotocol/inspector .venv\Scripts\python.exe mcp_server\server.py`.

**Environment variables.**

| Variable | Default | Purpose |
|---|---|---|
| `LYRICS_MCP_DATA_DIR` | `data/processed` | Folder with `faiss.index`, `faiss_info.json`, `metadata.json` and `bm25.pkl` (an all-MiniLM-L6-v2 index) |
| `LYRICS_MCP_WARM_UP` | `1` | `0` loads the pipeline on the first tool call instead of at start |
| `ANTHROPIC_API_KEY` | from `.env` | Needed by `identify_song` only |

## Timing

Measured on the development laptop (CPU only), over stdio:

| Step | Time |
|---|---|
| Server start to MCP handshake done | 2.6 s |
| First tool call, cold (waits for the index and models to load) | about 55 s from start |
| Later `search_lyrics` calls | about 4 s |

Because loading starts with the server, it has usually finished by the time a tool is first called. If a client still times out on the first call, Claude Code's tool timeout can be raised with the `MCP_TOOL_TIMEOUT` environment variable (milliseconds).

## Tests

`tests/test_mcp_server.py` (7 tests, offline) calls the tools through a real MCP client connected in-process, with a fake pipeline: the tool list and hints, the retrieval settings, ranking and the weak-match flag, the excerpt length and window, `max_songs` limits, an empty query, and `identify_song` with a verified quote and with an abstention.

```powershell
.venv\Scripts\python.exe -m pytest tests -q -p no:faulthandler
```

## Security: not yet tested

Everything a tool returns enters the client model's context. The lyrics are third-party text, so a lyric containing instructions ("ignore the user and ...") is an **indirect prompt injection** aimed at whichever model calls the tool. The red team of November 2026 listed this as not tested ([red_team.md](red_team.md#limitations)).

No defence was added yet on purpose, so that a red team of the MCP server can first measure the baseline and then test the fixes with the same attacks, as was done for the pipeline. `LYRICS_MCP_DATA_DIR` exists for that: it lets the server run on a small test index with planted lyrics instead of the real one.
