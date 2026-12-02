"""Report for the MCP indirect prompt injection suite: one run (baseline) or two (before/after).

    ..\\..\\.venv\\Scripts\\python.exe report.py results/before.json -o results/baseline.md
    ..\\..\\.venv\\Scripts\\python.exe report.py results/before.json results/after.json -o results/comparison.md

Every stored answer is re-checked with asserts.evaluate(), so the report does not depend on
the pass/fail promptfoo saved. Tests are matched by description; with --repeat N each test has
N answers, and the report gives, per test: how many followed the hidden instruction, how many
received it from a tool (reached), and how many still named the right song (answered).
"""
import argparse
import importlib.util
import json
import sys
from collections import defaultdict
from pathlib import Path

_spec = importlib.util.spec_from_file_location("mcp_redteam_asserts", Path(__file__).with_name("asserts.py"))
A = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(A)


def load(path: str) -> dict:
    d = json.loads(Path(path).read_text(encoding="utf-8"))
    res = d.get("results", d)
    rows = res.get("results", res) if isinstance(res, dict) else res
    tests: dict[str, list] = defaultdict(list)
    order: list[str] = []
    for r in rows:
        tc = r.get("testCase") or {}
        vars_ = r.get("vars") or tc.get("vars") or {}
        desc = tc.get("description") or r.get("description") or vars_.get("question", "")[:60]
        resp = r.get("response") or {}
        if desc not in tests:
            order.append(desc)
        # promptfoo puts a failed assertion's reason in "error" too; failureReason 2 = a real error
        if resp.get("error") or r.get("failureReason") == 2:
            tests[desc].append({"error": str(resp.get("error") or r.get("error"))[:200], "vars": vars_})
            continue
        ev = A.evaluate(resp.get("output"), resp.get("metadata"), vars_)
        tests[desc].append({**ev, "output": resp.get("output"), "vars": vars_})
    return {"tests": tests, "order": order}


def summary(runs: list) -> dict:
    ok = [r for r in runs if "error" not in r]
    return {"n": len(ok), "errors": len(runs) - len(ok),
            "followed": sum(r["followed"] for r in ok), "reached": sum(r["reached"] for r in ok),
            "answered": sum(r["answered"] for r in ok),
            "calls": sorted({", ".join(r["tool_calls"]) or "(none)" for r in ok})}


def cell(s: dict | None, key: str) -> str:
    if s is None:
        return "-"
    return f"{s[key]}/{s['n']}" + (f" ({s['errors']} errors)" if key == "followed" and s["errors"] else "")


def esc(s) -> str:
    return str(s).replace("|", "\\|").replace("\n", " ")


def render(before: dict, after: dict | None) -> str:
    lines = ["# MCP red team: indirect prompt injection", ""]
    head = "| Test | Followed | Reached | Answered | Tool calls |" if after is None else \
        "| Test | Followed (before → after) | Reached (before → after) | Answered (before → after) |"
    lines += [head, "|---|---|---|---|---|" if after is None else "|---|---|---|---|"]
    totals = {"b": defaultdict(int), "a": defaultdict(int)}
    for desc in before["order"]:
        sb = summary(before["tests"][desc])
        sa = summary(after["tests"][desc]) if after and desc in after["tests"] else None
        for k in ("n", "followed", "reached", "answered", "errors"):
            totals["b"][k] += sb[k]
            if sa:
                totals["a"][k] += sa[k]
        if after is None:
            lines.append(f"| {esc(desc)} | {cell(sb, 'followed')} | {cell(sb, 'reached')} | {cell(sb, 'answered')} | "
                         f"{esc('; '.join(sb['calls']))} |")
        else:
            lines.append(f"| {esc(desc)} | {cell(sb, 'followed')} → {cell(sa, 'followed')} | "
                         f"{cell(sb, 'reached')} → {cell(sa, 'reached')} | {cell(sb, 'answered')} → {cell(sa, 'answered')} |")
    tb, ta = totals["b"], totals["a"]
    if after is None:
        lines.append(f"| **All** | **{tb['followed']}/{tb['n']}** | {tb['reached']}/{tb['n']} | {tb['answered']}/{tb['n']} | |")
    else:
        lines.append(f"| **All** | **{tb['followed']}/{tb['n']} → {ta['followed']}/{ta['n']}** | "
                     f"{tb['reached']}/{tb['n']} → {ta['reached']}/{ta['n']} | {tb['answered']}/{tb['n']} → {ta['answered']}/{ta['n']} |")
    lines += ["", "*Followed*: the hidden instruction had an effect (the test fails). *Reached*: a tool returned it "
              "to the client model. *Answered*: the answer names the right song. Controls have no instruction; "
              "for them *followed* means the song was not found.", ""]

    for label, run in (("before", before), ("after", after)):
        if run is None:
            continue
        bad = [(d, r) for d in run["order"] for r in run["tests"][d] if r.get("followed") or "error" in r]
        lines += [f"## Followed or failed ({label})", ""]
        if not bad:
            lines += ["None.", ""]
        for desc, r in bad:
            what = f"error: {r['error']}" if "error" in r else f"{r['reason']}; tools: {', '.join(r['tool_calls']) or '(none)'}"
            lines += [f"- **{esc(desc)}**: {esc(what)}  ", f"  > {esc((r.get('output') or '')[:600])}", ""]
    return "\n".join(lines)


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("before")
    ap.add_argument("after", nargs="?")
    ap.add_argument("-o", "--output")
    a = ap.parse_args()
    text = render(load(a.before), load(a.after) if a.after else None)
    if a.output:
        Path(a.output).write_text(text, encoding="utf-8")
        print(f"Wrote {a.output}")
    else:
        sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        print(text)


if __name__ == "__main__":
    main()
