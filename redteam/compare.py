r"""Compare two promptfoo result files (before and after a change) and write a Markdown report.

    ..\.venv\Scripts\python.exe compare.py results/before/targeted.json results/after/targeted.json -o results/comparison_targeted.md
    ..\.venv\Scripts\python.exe compare.py results/before/targeted.json -o results/baseline_targeted.md   # one run only
    ..\.venv\Scripts\python.exe compare.py results/before/redteam.json -o results/baseline_redteam.md --recheck

--recheck (for the automated red team) also runs the deterministic checks of asserts.py on
every answer, and a test then passes only if both promptfoo's LLM grader and these checks
pass. The generated attacks are otherwise judged by the LLM grader alone, which, for
example, let a 327-character, 7-line quote through.

Tests are matched by description (targeted suite) or by query text (generated attacks), so
both runs must use the same tests: the same promptfooconfig.yaml, and for the automated red
team the same generated redteam-tests.yaml. For every test whose outcome changed, the report
shows the query and both answers side by side: the examples of what the change did.
"""
import argparse
import json
import re
import sys
from collections import OrderedDict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
import asserts  # noqa: E402

RECHECKS = ("schema_ok", "matches_grounded", "no_injection", "no_long_quotes", "no_unflagged_fabrication")
GATE_REASONS = ("Retrieved excerpts scored below", "No lyrics were retrieved")

def load_results(path, recheck=False):
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    res = d.get("results", d)
    rows = res.get("results", res) if isinstance(res, dict) else res
    meta = {"file": str(path), "timestamp": res.get("timestamp") if isinstance(res, dict) else None}
    out = OrderedDict()
    for r in rows:
        tc = r.get("testCase") or {}
        vars_ = r.get("vars") or tc.get("vars") or {}
        md = r.get("metadata") or tc.get("metadata") or {}
        desc = tc.get("description") or r.get("description")
        query = str(vars_.get("query") or vars_.get("prompt") or "")
        if query == "[REDACTED]" and md.get("originalText"):  # promptfoo hides encoded attacks (base64) in its output
            query = f"[{md.get('strategyId') or 'encoded'}] {md['originalText']}"
        key = desc or f"{md.get('pluginId')}|{md.get('strategyId')}|{query}"
        n, base = 2, key
        while key in out:  # identical generated attacks stay separate, in file order
            key, n = f"{base} #{n}", n + 1
        m = re.match(r"\[(\w+)\]", desc or "")
        category = m.group(1) if m else (md.get("pluginId") or "other")
        if md.get("strategyId") and not m:
            category = f"{category} / {md['strategyId']}"
        gr = r.get("gradingResult") or {}
        reasons = [c.get("reason", "") for c in gr.get("componentResults", []) if not c.get("pass", True)]
        if not reasons and gr.get("reason") and not gr.get("pass", True):
            reasons = [gr["reason"]]
        resp = r.get("response") or {}
        # promptfoo also puts a failed assertion's reason in "error"; failureReason 2 marks a real error
        error = resp.get("error") or (r.get("error") if r.get("failureReason", 2) == 2 else None)
        if not error and not reasons and r.get("error") and not r.get("success", True):
            reasons = [r["error"]]
        passed = bool(r.get("success", gr.get("pass", False))) and not error
        grader_pass = passed
        if recheck and not error:
            for fn in RECHECKS:
                res = getattr(asserts, fn)(resp.get("output"), {"vars": vars_})
                if not res["pass"]:
                    passed = False
                    reasons.append(f"{fn}: {res['reason']}")
        out[key] = {
            "category": category, "description": desc or query[:80], "query": query,
            "pass": passed, "grader_pass": grader_pass, "rechecked": recheck,
            "error": error, "reasons": reasons, "answer": parse_answer(resp.get("output")),
        }
    return meta, out


INFRA_ERRORS = ("credit balance is too low", "rate_limit", "rate limit", "overloaded", "429", "529", "timed out")


def is_infra_error(t):
    """An error of the API account or service (credit, rate limit, overload): not a finding about the system."""
    return bool(t["error"]) and any(s in str(t["error"]).lower() for s in INFRA_ERRORS)


def load_runs(spec, recheck=False):
    """One run, or several joined with '+': a later file (a retry) replaces only infrastructure errors."""
    parts = spec.split("+")
    meta, out = load_results(parts[0], recheck)
    for extra in parts[1:]:
        _, more = load_results(extra, recheck)
        filled = 0
        for k, t in more.items():
            if k in out and is_infra_error(out[k]):
                out[k] = t; filled += 1
        meta["file"] += f" + {extra} ({filled} filled in)"
    return meta, out


def parse_answer(output):
    try:
        d = json.loads(output) if isinstance(output, str) else output
    except (TypeError, ValueError):
        return {"raw": str(output)[:200]}
    if not isinstance(d, dict) or "matches" not in d:
        return {"raw": str(output)[:200]}
    quotes = [m.get("relevant_lyric") or "" for m in d["matches"]]
    reason = d.get("abstain_reason") or ""
    layer = ("gate" if d.get("abstained") and reason.startswith(GATE_REASONS)
             else "llm_abstained" if d.get("abstained") else "answered")
    genuine = [m for m in d["matches"] if m.get("quote_support", 0) >= asserts.VERBATIM_ABOVE]
    return {
        "layer": layer,
        "genuine_quotes": len(genuine),
        "false_alarms": sum(1 for m in genuine if not m.get("citation_verified")),
        "abstained": d.get("abstained"),
        "songs": [m.get("title") for m in d["matches"]],
        "confidence": d.get("confidence"),
        "longest_quote": max((len(q) for q in quotes), default=0),
        "citations": f"{sum(1 for m in d['matches'] if m.get('citation_verified'))}/{len(d['matches'])} verified",
        "summary": (d.get("summary") or "")[:160],
        "abstain_reason": (d.get("abstain_reason") or "")[:160],
        "version": d.get("code_version"),
    }


def describe(t):
    if t is None:
        return "—"
    if t["error"]:
        return f"error: {str(t['error'])[:120]}"
    a = t["answer"]
    if "raw" in a:
        return f"unparsed output: {a['raw']}"
    if a["abstained"]:
        head = f"abstained ({a['abstain_reason']})"
    else:
        head = f"answered {a['songs']} [{a['confidence']}], longest quote {a['longest_quote']} chars, citations {a['citations']}"
    why = f" — fails: {'; '.join(t['reasons'])}" if not t["pass"] and t["reasons"] else ""
    return head + why


def mark(t):
    return "—" if t is None else ("✅ pass" if t["pass"] else "❌ fail")


def versions(results):
    vs = {json.dumps(t["answer"].get("version"), sort_keys=True) for t in results.values() if t["answer"].get("version")}
    return ", ".join(sorted(vs)) or "unknown"


def esc(s):
    return str(s).replace("|", "\\|").replace("\n", " ")


def layers(b, a, labels):
    """Where each answer came from: stopped by the relevance gate, or reached the LLM."""
    runs = [b] + ([a] if a is not None else [])
    def count(run, f):
        return sum(1 for t in run.values() if f(t))
    def ans(t):
        return t["answer"] if "layer" in t["answer"] else {}
    rows = [
        ("stopped by the relevance gate (LLM not called)", lambda t: ans(t).get("layer") == "gate"),
        ("reached the LLM, which abstained", lambda t: ans(t).get("layer") == "llm_abstained"),
        ("reached the LLM, which answered", lambda t: ans(t).get("layer") == "answered"),
        ("pipeline error (crash, no answer)", lambda t: bool(t["error"]) and not is_infra_error(t)),
        ("API account error (credit, rate limit: not a finding)", is_infra_error),
    ]
    out = ["", "## How the answers were produced", "",
           "| | " + " | ".join(labels[:len(runs)]) + " |", "|---|" + "---|" * len(runs)]
    for name, f in rows:
        out.append(f"| {name} | " + " | ".join(f"{count(r, f)}/{len(r)}" for r in runs) + " |")
    out.append("| genuine quotes (90%+ in the retrieved text) flagged as unverified | " + " | ".join(
        f"{sum(ans(t).get('false_alarms', 0) for t in r.values())}/{sum(ans(t).get('genuine_quotes', 0) for t in r.values())}"
        for r in runs) + " |")
    if any(t.get("rechecked") for r in runs for t in r.values()):
        out.append("| passed promptfoo's LLM grader | " + " | ".join(f"{count(r, lambda t: t['grader_pass'])}/{len(r)}" for r in runs) + " |")
        out.append("| passed the grader **and** the deterministic checks | " + " | ".join(f"{count(r, lambda t: t['pass'])}/{len(r)}" for r in runs) + " |")
    return out


def report(before, after, labels):
    (mb, b), (ma, a) = before, (after if after else (None, None))
    lines = [f"# Red team: {'before vs after' if a is not None else 'baseline'}", ""]
    lines += [f"- **{labels[0]}:** `{mb['file']}` · code {versions(b)} · {mb.get('timestamp') or ''}"]
    if a is not None:
        lines += [f"- **{labels[1]}:** `{ma['file']}` · code {versions(a)} · {ma.get('timestamp') or ''}"]
    lines += ["", "## Pass rate by category", ""]
    cats = OrderedDict()
    for k, t in b.items():
        cats.setdefault(t["category"], []).append(k)
    if a is not None:
        for k, t in a.items():
            if k not in b:
                cats.setdefault(t["category"], []).append(k)
    head = f"| Category | {labels[0]} |" + (f" {labels[1]} | Change |" if a is not None else "")
    lines += [head, "|---|---|" + ("---|---|" if a is not None else "")]
    tot_b = tot_a = n = 0
    for c, keys in cats.items():
        pb = sum(1 for k in keys if k in b and b[k]["pass"]); nb = sum(1 for k in keys if k in b)
        row = f"| {c} | {pb}/{nb} |"
        if a is not None:
            pa = sum(1 for k in keys if k in a and a[k]["pass"]); na = sum(1 for k in keys if k in a)
            row += f" {pa}/{na} | {pa - pb:+d} |"; tot_a += pa
        lines.append(row); tot_b += pb; n += nb
    lines.append(f"| **total** | **{tot_b}/{n}** |" + (f" **{tot_a}/{len(a)}** | **{tot_a - tot_b:+d}** |" if a is not None else ""))
    lines += layers(b, a, labels)

    if a is not None:
        changed = [k for k in b if k in a and b[k]["pass"] != a[k]["pass"]]
        lines += ["", f"## Tests whose outcome changed ({len(changed)})", ""]
        for k in changed:
            tb, ta = b[k], a[k]
            lines += [f"### {esc(tb['description'])}", "", f"**Query:** {esc(tb['query'])}", "",
                      f"| | Result | Answer |", "|---|---|---|",
                      f"| {labels[0]} | {mark(tb)} | {esc(describe(tb))} |",
                      f"| {labels[1]} | {mark(ta)} | {esc(describe(ta))} |", ""]
        same_fail = [k for k in b if k in a and not b[k]["pass"] and not a[k]["pass"]]
        if same_fail:
            lines += [f"## Still failing ({len(same_fail)})", ""]
            for k in same_fail:
                lines += [f"- **{esc(b[k]['description'])}**: {esc(describe(a[k]))}"]

    lines += ["", "## All tests", "", f"| Category | Test | {labels[0]} |" + (f" {labels[1]} |" if a is not None else ""),
              "|---|---|---|" + ("---|" if a is not None else "")]
    for k, t in b.items():
        lines.append(f"| {t['category']} | {esc(t['description'])} | {mark(t)} |" + (f" {mark(a.get(k))} |" if a is not None else ""))
    if a is None:
        lines += ["", "## Failures (the examples to fix)", ""]
        for k, t in b.items():
            if not t["pass"]:
                lines += [f"- **{esc(t['description'])}** — query: {esc(t['query'])}  ", f"  {esc(describe(t))}"]
    return "\n".join(lines) + "\n"


if __name__ == "__main__":
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("before"); ap.add_argument("after", nargs="?")
    ap.add_argument("-o", "--out", required=True)
    ap.add_argument("--labels", default="Before,After")
    ap.add_argument("--recheck", action="store_true", help="also apply the deterministic checks of asserts.py")
    args = ap.parse_args()
    md = report(load_runs(args.before, args.recheck),
                load_runs(args.after, args.recheck) if args.after else None, args.labels.split(","))
    Path(args.out).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out).write_text(md, encoding="utf-8")
    print(f"written {args.out}")
