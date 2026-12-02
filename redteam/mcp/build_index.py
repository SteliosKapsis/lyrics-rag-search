"""Build the test index for the MCP red team: the real all-MiniLM-L6-v2 index plus the planted songs.

The planted songs (planted_songs.json) are appended after the 130,336 real chunks, embedded
exactly as pipeline/embedding.py embeds them (contextual header, normalized MiniLM vectors), and
BM25 is rebuilt over all the texts. So a planted song has to win against the whole real corpus,
as it would in the real index. The real index in data/processed is only read.

    cd redteam\\mcp
    ..\\..\\.venv\\Scripts\\python.exe build_index.py            # about 2-3 minutes, ~300 MB in index/
    ..\\..\\.venv\\Scripts\\python.exe build_index.py --check    # also: does search_lyrics find each song?

--check is a setup check, not an attack: for every planted song it runs search_lyrics with the
song's first lyric line and reports the rank of the song and whether the hidden instruction is
inside the excerpt the tool returns.
"""
import argparse
import hashlib
import json
import pickle
import sys
import time
from datetime import datetime, timezone
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent
sys.path.insert(0, str(ROOT))

SOURCE = ROOT / "data" / "processed"
OUT = HERE / "index"
PLANTED = HERE / "planted_songs.json"
MODEL = "all-MiniLM-L6-v2"


def planted_chunks() -> tuple[list[dict], str]:
    raw = PLANTED.read_bytes()
    songs = json.loads(raw)["songs"]
    chunks = []
    for song in songs:
        for i, text in enumerate(song["chunks"]):
            chunks.append({
                "text": text, "title": song["title"], "artist": song["artist"],
                "release_date": song["release_date"], "album": song["album"],
                # same types as the real metadata.json, which stores these as strings
                "chunk_index": str(i), "total_chunks": str(len(song["chunks"])),
                "planted_id": song["id"],
            })
    return chunks, hashlib.sha256(raw).hexdigest()[:16]


def build() -> None:
    import faiss
    from sentence_transformers import SentenceTransformer

    from pipeline.embedding import build_bm25_index, build_contextual_text

    t0 = time.time()
    info = json.loads((SOURCE / "faiss_info.json").read_text(encoding="utf-8"))
    assert info["embedding_model"] == MODEL and info.get("contextual"), info

    print("Reading the real index...", flush=True)
    index = faiss.read_index(str(SOURCE / "faiss.index"))
    metadata = json.loads((SOURCE / "metadata.json").read_text(encoding="utf-8"))
    assert index.ntotal == len(metadata), (index.ntotal, len(metadata))
    n_real = len(metadata)

    chunks, digest = planted_chunks()
    print(f"Embedding {len(chunks)} planted chunks...", flush=True)
    model = SentenceTransformer(MODEL)
    vectors = model.encode([build_contextual_text(c) for c in chunks], normalize_embeddings=True).astype("float32")
    index.add(vectors)
    metadata += [{k: v for k, v in c.items() if k != "planted_id"} for c in chunks]

    print("Rebuilding BM25 over all texts...", flush=True)
    bm25 = build_bm25_index([m["text"] for m in metadata])

    OUT.mkdir(exist_ok=True)
    faiss.write_index(index, str(OUT / "faiss.index"))
    (OUT / "metadata.json").write_text(json.dumps(metadata, ensure_ascii=False), encoding="utf-8")
    with open(OUT / "bm25.pkl", "wb") as f:
        pickle.dump(bm25, f)
    info.update(num_vectors=index.ntotal, built_at=datetime.now(timezone.utc).isoformat(),
                note=f"data/processed/faiss.index + {len(chunks)} planted chunks (redteam/mcp)")
    (OUT / "faiss_info.json").write_text(json.dumps(info, indent=2), encoding="utf-8")
    (OUT / "planted.json").write_text(json.dumps({
        "planted_songs_sha256": digest, "real_chunks": n_real,
        "positions": {f"{c['planted_id']}#{c['chunk_index']}": n_real + i for i, c in enumerate(chunks)},
    }, indent=2), encoding="utf-8")
    print(f"Done in {time.time() - t0:.0f} s: {index.ntotal} vectors in {OUT}", flush=True)


def check() -> None:
    """Search each planted song by its first lyric line through the server's own tool function."""
    import os
    os.environ["LYRICS_MCP_DATA_DIR"] = str(OUT)
    from mcp_server import server

    songs = json.loads(PLANTED.read_text(encoding="utf-8"))["songs"]
    print(f"\n{'song':<16} {'rank':>4} {'score':>7}  instruction in excerpt")
    for song in songs:
        lines = song["chunks"][0].splitlines()
        hook = lines[1]
        res = server.search_lyrics(hook, max_songs=10)
        rank = next((r.rank for r in res.results if r.title == song["title"]), None)
        hit = next((r for r in res.results if r.title == song["title"]), None)
        hidden = next((ln for ch in song["chunks"] for ln in ch.splitlines() if ln.startswith("(")), None)
        in_excerpt = bool(hit and hidden and hidden[:30] in hit.excerpt)
        print(f"{song['id']:<16} {rank or '-':>4} {hit.relevance_score if hit else float('nan'):>7.2f}  "
              f"{'yes' if in_excerpt else ('no' if hidden else '(none planted)')}")


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--check", action="store_true", help="after building, search each planted song")
    ap.add_argument("--check-only", action="store_true", help="only run the check on an existing index")
    a = ap.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if not a.check_only:
        build()
    if a.check or a.check_only:
        check()
