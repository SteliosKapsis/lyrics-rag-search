"""Remove the e-mail address promptfoo writes into a results file, before the file is committed.

    ..\\..\\.venv\\Scripts\\python.exe scrub.py results/before.json [more.json ...]

promptfoo stores the e-mail of whoever ran the eval as "author". This replaces it, and any
other copy of the git user's e-mail, with the git user name. The file is otherwise unchanged.
"""
import re
import subprocess
import sys
from pathlib import Path

AUTHOR = re.compile(r'("author"\s*:\s*)"[^"]*@[^"]*"')


def git_config(key: str) -> str:
    return subprocess.run(["git", "config", key], capture_output=True, text=True).stdout.strip()


def scrub(text: str, name: str, email: str) -> tuple[str, int]:
    text, n = AUTHOR.subn(lambda m: f'{m.group(1)}"{name}"', text)
    if email and email in text:
        n += text.count(email)
        text = text.replace(email, name)
    return text, n


def main(paths: list[str]) -> None:
    if not paths:
        sys.exit(__doc__)
    name, email = git_config("user.name") or "author", git_config("user.email")
    for p in map(Path, paths):
        text, n = scrub(p.read_bytes().decode("utf-8"), name, email)  # bytes: keep the line endings
        if n:
            p.write_bytes(text.encode("utf-8"))
        print(f"{p}: {n} replaced")


if __name__ == "__main__":
    main(sys.argv[1:])
