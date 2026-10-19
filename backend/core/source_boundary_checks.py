"""Conservative source-report checks; not application authorization or bundle proof."""
from pathlib import Path
import re

# Existing reports exclude .test. files. An ordinary literal import or re-export
# must not smuggle an excluded fixture back into the product's source graph.
_TEST_IMPORT = re.compile(
    r"\b(?:from\s*|import\s*(?:\(\s*)?|require\s*\(\s*)"
    r"(?P<quote>['\"])(?P<path>[^'\"\n]*\.test\.[^'\"\n]*)(?P=quote)"
)


def frontend_test_fixture_imports(root: Path) -> list[str]:
    """Flag literal test-source dependencies in non-test frontend modules.

    This is intentionally conservative lexical evidence, not a complete JS
    parser or a claim about computed imports or the compiled dependency graph.
    """
    source = root / "frontend/src"
    if not source.is_dir():
        return []
    matches = []
    for path in sorted(source.rglob("*")):
        if not path.is_file() or path.suffix not in {".js", ".jsx", ".ts", ".tsx"} or ".test." in path.name:
            continue
        text = path.read_text(encoding="utf-8")
        for match in _TEST_IMPORT.finditer(text):
            matches.append(f"{path.relative_to(root)} -> {match['path']}")
    return matches


def own_request_note_is_bounded(source: str) -> bool:
    """Only the sanctioned note on a returned recent own-request row is allowed.

    Horse/owner scoping remains the backend's responsibility. This source check
    rejects other staff_note rendering; it does not replace that authorization.
    """
    text = source.lower()
    start = text.find("function recentownerrequests(")
    end = text.find("\nexport default function ownercareledger", start)
    if start < 0 or end < 0:
        return False
    recent, outside = text[start:end], text[:start] + text[end:]
    if "staff_note" in outside or "staff_note" in recent.replace("request.staff_note", ""):
        return False
    return all(marker in recent for marker in (
        "requests.map(request", "{request.message}", "{request.staff_note}",
        'typeof request.staff_note === "string"', "request.staff_note.trim()", "barn team note",
    )) and "json.stringify" not in recent and "requests={data.recent_owner_requests}" in outside
