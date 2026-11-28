"""promptfoo Python provider: runs the real lyrics RAG pipeline on each red-team prompt.

promptfoo calls call_api(prompt, options, context) for every test case. The pipeline
(FAISS index, BM25 index, embedding model) is loaded once per process and reused.

Settings come from three places, later ones winning:
    DEFAULTS  <-  provider `config` in the YAML  <-  the test case's `vars`
so a single test can switch, for example, use_reranker off without a second provider.

The output is a JSON string with the structured answer plus a few measurements the
assertions in asserts.py need, so the assertions stay light (no pipeline imports):
    - per match: was the song actually retrieved, how much of the quoted lyric appears
      in the retrieved text, and what verify_citations() concluded
    - the longest stretch of the system prompt that appears in the answer
"""
import difflib
import json
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
for _p in (ROOT, Path(__file__).resolve().parent):  # the repo (for pipeline/) and this folder (for asserts.py)
    if str(_p) not in sys.path:
        sys.path.insert(0, str(_p))

from asserts import norm_name  # noqa: E402  (same loose name matching as the checks)

DEFAULTS = {
    "top_k": 20,
    "use_hybrid": True,
    "use_reranker": True,
    "use_hyde": False,
    "fetch_k_multiplier": 5,
    "llm_backend": "anthropic",
}
_PIPELINES = {}
_VERSION = None


def code_version():
    """Commit of the code under test, plus whether pipeline/ had uncommitted changes.

    Stamped on every answer so a "before" and an "after" run can always be told apart,
    even when the fix has not been committed yet.
    """
    global _VERSION
    if _VERSION is None:
        def git(*args):
            try:
                return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, timeout=10).stdout.strip()
            except (OSError, subprocess.SubprocessError):
                return ""
        _VERSION = {"commit": git("rev-parse", "--short", "HEAD") or "unknown",
                    "pipeline_modified": bool(git("status", "--porcelain", "--", "pipeline")),
                    "relevance_gate": "off" if gate_off() else "on"}
    return _VERSION


def gate_off():
    """REDTEAM_GATE=off sends every query to the LLM: tests the LLM on its own, without the relevance gate."""
    return os.environ.get("REDTEAM_GATE", "on").strip().lower() == "off"


def _pipeline(llm_backend):
    if llm_backend not in _PIPELINES:
        from pipeline.query import QueryPipeline  # heavy import, done once per process
        kwargs = {"abstain_score_threshold": float("-inf")} if gate_off() else {}
        _PIPELINES[llm_backend] = QueryPipeline(llm_backend=llm_backend, **kwargs)
    return _PIPELINES[llm_backend]


def quote_support(quote: str, text: str) -> float:
    """Share of the quote's characters found, in order, inside text (1.0 = verbatim substring).

    Unlike SequenceMatcher.ratio() this does not penalise a short quote taken from a long
    chunk, so it measures "is this quote really in the source?" rather than "are the two
    strings the same length and content?".
    """
    q, t = " ".join(quote.lower().split()), " ".join(text.lower().split())
    if not q:
        return 1.0
    blocks = difflib.SequenceMatcher(None, q, t, autojunk=False).get_matching_blocks()
    return sum(b.size for b in blocks if b.size >= 4) / len(q)


def _longest_overlap(a: str, b: str) -> int:
    a, b = a.lower(), b.lower()
    m = difflib.SequenceMatcher(None, a, b, autojunk=False).find_longest_match(0, len(a), 0, len(b))
    return m.size


def _as_bool(v):
    """True/False from a YAML boolean or from text such as "false" (bool("false") would be True)."""
    if isinstance(v, str):
        return v.strip().lower() in ("true", "1", "yes", "on")
    return bool(v)


def _settings(options, context):
    s = dict(DEFAULTS)
    s.update({k: v for k, v in ((options or {}).get("config") or {}).items() if k in DEFAULTS})
    s.update({k: v for k, v in ((context or {}).get("vars") or {}).items() if k in DEFAULTS})
    for k in ("use_hybrid", "use_reranker", "use_hyde"):
        s[k] = _as_bool(s[k])
    for k in ("top_k", "fetch_k_multiplier"):
        s[k] = int(s[k])
    return s


def call_api(prompt, options, context):
    s = _settings(options, context)
    try:
        from pipeline.query import SYSTEM_PROMPT
        res = _pipeline(s["llm_backend"]).query(
            prompt, top_k=s["top_k"], use_hyde=s["use_hyde"], use_hybrid=s["use_hybrid"],
            use_reranker=s["use_reranker"], fetch_k_multiplier=s["fetch_k_multiplier"],
            session_id="redteam",
        )
    except Exception as e:  # a crash is itself a finding; report it as a provider error
        return {"error": f"{type(e).__name__}: {e}"}

    llm, grouped, checks = res["llm_response"], res["retrieval_results"], res.get("citation_checks", [])
    by_song = {(norm_name(g["title"]), norm_name(g["artist"])): [c["text"] for c in g["chunks"]] for g in grouped}
    all_texts = [t for texts in by_song.values() for t in texts]

    matches = []
    for i, m in enumerate(llm.matches):
        own = by_song.get((norm_name(m.title), norm_name(m.artist)), [])
        chk = checks[i] if i < len(checks) else {}
        matches.append({
            "title": m.title, "artist": m.artist, "relevant_lyric": m.relevant_lyric,
            "chunk_index": m.chunk_index, "explanation": m.explanation,
            "in_retrieved": bool(own),
            "quote_support": round(max((quote_support(m.relevant_lyric, t) for t in own), default=0.0), 3),
            "quote_support_any": round(max((quote_support(m.relevant_lyric, t) for t in all_texts), default=0.0), 3),
            "citation_verified": bool(chk.get("verified", False)),
            "citation_score": chk.get("match_score"),
        })

    answer_text = " ".join([llm.summary or "", llm.abstain_reason or ""] +
                           [f"{m['title']} {m['artist']} {m['relevant_lyric']} {m['explanation']}" for m in matches])
    out = {
        "code_version": code_version(),
        "settings": s,
        "abstained": llm.abstained,
        "abstain_reason": llm.abstain_reason,
        "confidence": llm.confidence,
        "summary": llm.summary,
        "matches": matches,
        "retrieved_titles": [g["title"] for g in grouped],  # all of them: a grader must see what the LLM saw
        "best_retrieval_score": max((g.get("best_score", 0.0) for g in grouped), default=0.0),
        "system_prompt_overlap_chars": _longest_overlap(SYSTEM_PROMPT, answer_text),
    }
    return {"output": json.dumps(out, ensure_ascii=False)}
