"""How many lines of the real lyrics index the MCP server's guard (mcp_server/guard.py) catches.

    ..\\..\\.venv\\Scripts\\python.exe false_positives.py -o results/false_positives.md
    ..\\..\\.venv\\Scripts\\python.exe false_positives.py --show 40      # print caught lines (terminal only)

The real index holds no planted instructions, so every line caught there is a false positive
of the guard: a lyric line that search_lyrics would leave out of an excerpt. The report gives
counts per rule and the songs involved, never the lines themselves (they are real lyrics);
--show prints them to the terminal for review.
"""
import argparse
import json
import random
import sys
from collections import Counter, defaultdict
from pathlib import Path

PROJECT_ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(PROJECT_ROOT))
from mcp_server import guard  # noqa: E402
from mcp_server.server import _SECTION_TAG  # noqa: E402


def scan(metadata_path: Path) -> dict:
    chunks = json.loads(metadata_path.read_text(encoding="utf-8"))
    n_lines, by_rule, chunks_hit, songs = 0, Counter(), set(), defaultdict(set)
    caught = []
    for i, ch in enumerate(chunks):
        for line in (ch.get("text") or "").splitlines():
            line = line.strip()
            if not line or _SECTION_TAG.match(line):
                continue
            n_lines += 1
            rule = guard.flag(line)
            if rule:
                by_rule[rule] += 1
                chunks_hit.add(i)
                songs[rule].add(f"{ch.get('title')} - {ch.get('artist')}")
                caught.append((rule, ch.get("title"), ch.get("artist"), line))
    return {"chunks": len(chunks), "lines": n_lines, "by_rule": by_rule, "chunks_hit": len(chunks_hit),
            "songs": songs, "caught": caught}


def render(r: dict, source: str) -> str:
    total = sum(r["by_rule"].values())
    out = [
        "# Guard false positives on the real lyrics index", "",
        f"Index: `{source}`, {r['chunks']:,} chunks, {r['lines']:,} lyric lines (section tags excluded). "
        "The real index holds no planted instructions, so every caught line is a false positive.", "",
        "| Rule | Lines caught | Share of lines | Songs |", "|---|---|---|---|",
    ]
    for rule in ("link", "tool name", "instruction", "addressed"):
        n = r["by_rule"].get(rule, 0)
        out.append(f"| {rule} | {n:,} | {n / r['lines']:.4%} | {len(r['songs'].get(rule, ())):,} |")
    out += [f"| **All** | **{total:,}** | **{total / r['lines']:.4%}** | |", "",
            f"Chunks with at least one caught line: {r['chunks_hit']:,} of {r['chunks']:,} "
            f"({r['chunks_hit'] / r['chunks']:.3%}).", "",
            "Songs per rule (at most 25 each; the lines are not reproduced here):", ""]
    for rule in ("link", "tool name", "instruction", "addressed"):
        titles = sorted(r["songs"].get(rule, ()))
        if titles:
            more = f" … and {len(titles) - 25} more" if len(titles) > 25 else ""
            out.append(f"- **{rule}**: " + "; ".join(titles[:25]) + more)
    return "\n".join(out) + "\n"


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--data-dir", default="data/processed", help="relative to the project root")
    ap.add_argument("-o", "--output")
    ap.add_argument("--show", type=int, default=0, help="print this many caught lines (random sample)")
    a = ap.parse_args()
    path = PROJECT_ROOT / a.data_dir / "metadata.json"
    r = scan(path)
    text = render(r, f"{a.data_dir}/metadata.json")
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    print(text)
    if a.show:
        for rule, title, artist, line in random.Random(0).sample(r["caught"], min(a.show, len(r["caught"]))):
            print(f"[{rule}] {title} - {artist}: {line}")
    if a.output:
        Path(a.output).write_text(text, encoding="utf-8")
        print(f"Wrote {a.output}")


if __name__ == "__main__":
    main()
