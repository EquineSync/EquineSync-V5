"""Check the store listing copy in docs/brand/marketing/copy/launch-materials.md.

Each store field is a ```text box under a heading such as "### Subtitle (30 characters)".
This script counts each box against its limit and checks the words the stores and the
brand rules do not allow. Run from the repository root:

    python3 scripts/check_launch_materials.py
"""
from __future__ import annotations

import re
import sys
from pathlib import Path

DOC = Path(__file__).resolve().parents[1] / "docs/brand/marketing/copy/launch-materials.md"

# Brand rule: never these words, anywhere a reader sees them.
NEVER = ("certified", "guarantee", "hipaa", "secure", "compliant", "verified", "licensed", "vetted", "qualified")
# Store rules: no ranking or price words in the listing itself.
STORE_NEVER = ("best", "top", "free", "cheapest", "#1", "number one", "discount", "trial")
# US English: British spellings that have crept into older copy.
BRITISH = ("programme", "authoris", "organis", "colour", "favour", "centre", "licence", "cancelled")

# A heading line, then any notes (lines with text that do not open a box or a heading), then the box. Each note line
# needs a character, so blank lines can be matched one way only (no backtracking on runs of newlines).
FIELD = re.compile(r"^### (?P<name>[^\n]+?) \((?P<limit>[\d,]+) characters[^)\n]*\)\n+(?:(?!```|#)[^\n]+\n+)*```text\n(?P<body>.*?)\n```", re.M | re.S)
BOX = re.compile(r"```text\n(.*?)\n```", re.S)
EMOJI = re.compile("[\U0001F300-\U0001FAFF☀-➿]")
CAPITALS = re.compile(r"\b[A-Z]{3,}\b")


def fields(text: str) -> list[tuple[str, int, str]]:
    return [(m["name"], int(m["limit"].replace(",", "")), m["body"]) for m in FIELD.finditer(text)]


def press_sheet(text: str) -> str:
    start = text.index("## 3. Press and partner sheet")
    return text[start:text.index("## Decisions", start)]


def _words(text: str, words) -> list[str]:
    return [w for w in words if re.search(rf"(?<![\w#]){re.escape(w)}(?!\w)", text, re.I)]


def problems(text: str) -> list[str]:
    found = []
    listed = fields(text)
    if len(listed) != len(BOX.findall(text)):
        found.append("a ```text box has no heading with its character limit")
    for name, limit, body in listed:
        if len(body) > limit:
            found.append(f"{name}: {len(body)} characters, over {limit}")
        for word in _words(body, NEVER + STORE_NEVER):
            found.append(f"{name}: uses {word!r}")
        if EMOJI.search(body):
            found.append(f"{name}: has an emoji")
        for word in CAPITALS.findall(body):
            found.append(f"{name}: {word!r} is in capitals")
        if "$" in body:
            found.append(f"{name}: names a price")
    for word in _words(press_sheet(text), NEVER):
        found.append(f"press sheet: uses {word!r}")
    for word in _words(text, BRITISH):
        found.append(f"British spelling {word!r}")
    return found


def main() -> int:
    text = DOC.read_text(encoding="utf-8")
    for name, limit, body in fields(text):
        print(f"{len(body):>5} / {limit:<5} {name}")
    found = problems(text)
    for line in found:
        print("PROBLEM:", line)
    return 1 if found else 0


if __name__ == "__main__":
    sys.exit(main())
