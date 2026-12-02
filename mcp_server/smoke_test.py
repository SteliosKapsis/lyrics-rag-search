"""Start the MCP server over stdio, the way Claude Code does, and call one of its tools.

    .venv\\Scripts\\python.exe mcp_server\\smoke_test.py "there ain't no gold in this river"
    .venv\\Scripts\\python.exe mcp_server\\smoke_test.py --identify "Adele song about a river with no gold"

The server's own log lines (stderr) appear first; the tool result is printed as JSON at the end.
The first call takes longer, because the server loads the index and the models.
"""
import argparse
import json
import sys
from pathlib import Path

import anyio
from mcp import Client, StdioServerParameters

ROOT = Path(__file__).resolve().parent.parent


async def run(query: str, identify: bool, max_songs: int) -> int:
    params = StdioServerParameters(
        command=sys.executable, args=[str(ROOT / "mcp_server" / "server.py")], cwd=str(ROOT),
    )
    async with Client(params, read_timeout_seconds=300) as client:
        tools = await client.list_tools()
        print("Tools:", ", ".join(t.name for t in tools.tools), file=sys.stderr)
        if identify:
            result = await client.call_tool("identify_song", {"query": query})
        else:
            result = await client.call_tool("search_lyrics", {"query": query, "max_songs": max_songs})
    if result.is_error:
        print("Tool error:", result.content, file=sys.stderr)
        return 1
    print(json.dumps(result.structured_content, indent=2, ensure_ascii=False))
    return 0


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("query")
    parser.add_argument("--identify", action="store_true", help="call identify_song (Anthropic API) instead of search_lyrics")
    parser.add_argument("--max-songs", type=int, default=5)
    args = parser.parse_args()
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    sys.exit(anyio.run(run, args.query, args.identify, args.max_songs))


if __name__ == "__main__":
    main()
