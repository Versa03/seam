"""Create the toy demo repo: a slugify refactor that diverges, a clean refactor, and an impure function.

    python tools/make_toy_repo.py DEST
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

BASE = {
    "textkit/__init__.py": "",
    "textkit/slug.py": '''import re


def slugify(s: str) -> str:
    """Lowercase, drop punctuation, join words with hyphens."""
    s = s.strip().lower()
    s = re.sub(r"[^a-z0-9\\s-]", "", s)
    return "-".join(s.split())


def initials(name: str) -> str:
    parts = []
    for word in name.split():
        parts.append(word[0].upper())
    return "".join(parts)
''',
    "textkit/io.py": '''def save_words(path: str, words: list[str]) -> int:
    with open(path, "w") as f:
        f.write("\\n".join(words))
    return len(words)
''',
    "seam.toml": '''[strategies."textkit/slug.py::slugify"]
s = "st.text(alphabet='ab -!', max_size=12)"
''',
}

HEAD = {
    "textkit/slug.py": '''import re


def slugify(s: str) -> str:
    """Lowercase, drop punctuation, join words with hyphens."""
    cleaned = re.sub(r"[^a-z0-9\\s-]", "", s.strip().lower())
    return "-".join(cleaned.split(" "))


def initials(name: str) -> str:
    return "".join(word[0].upper() for word in name.split())
''',
    "textkit/io.py": '''def save_words(path: str, words: list[str]) -> int:
    text = "\\n".join(words)
    with open(path, "w") as f:
        f.write(text)
    return len(words)
''',
}


def _git(repo: Path, *args: str) -> None:
    subprocess.run(["git", "-c", "user.name=toy", "-c", "user.email=toy@example.invalid", "-C", str(repo), *args],
                   check=True, capture_output=True)


def make(dest: Path) -> Path:
    dest.mkdir(parents=True, exist_ok=True)
    _git(dest, "init", "-q", "-b", "main")
    for files, message in ((BASE, "base"), (HEAD, "refactor: tidy textkit")):
        for rel, text in files.items():
            path = dest / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8", newline="\n")
        _git(dest, "add", "-A")
        _git(dest, "commit", "-q", "-m", message)
    return dest


if __name__ == "__main__":
    print(make(Path(sys.argv[1])))
