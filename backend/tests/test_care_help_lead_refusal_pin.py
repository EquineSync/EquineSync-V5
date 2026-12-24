"""FF-09-R006: the Need help menu entry for barn staff who are not leads depends on one sentence.

frontend/src/lib/careHelp.js counts a 403 from GET /api/care-help/settings as "Need help is here" only when its
detail is the lead-only refusal routes/care_help.py gives. An older copy of the app (a tab left open across a release,
a phone build) matches that sentence letter for letter, so the sentence is written out below: checking only that the
two files agree passes when both are reworded together, and then grooms and working students on an older copy lose
the menu entry. CareNeedHelp.test.jsx checks the pair from the frontend side; this test runs with backend-only
changes too.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
# What older copies of the app compare with. Do not update it to match a reworded route.
SHIPPED_WORDS = "Barn management or a trainer reviews Need help"


def test_frontend_probe_uses_the_routes_lead_refusal_words():
    frontend = (ROOT / "frontend" / "src" / "lib" / "careHelp.js").read_text(encoding="utf-8")
    route = (ROOT / "backend" / "routes" / "care_help.py").read_text(encoding="utf-8")
    words = re.search(r'export const LEAD_REFUSAL = "([^"]+)";', frontend)
    assert words, "careHelp.js no longer exports LEAD_REFUSAL as a string literal"
    assert words.group(1) == SHIPPED_WORDS
    # The GET /care-help/settings handler only: other handlers in the file refuse with other words.
    handler = re.search(r'@router\.get\("/care-help/settings"\)(.*?)(?=\n    @router\.|\Z)', route, re.S)
    assert handler, "routes/care_help.py no longer has a GET /care-help/settings handler"
    assert re.findall(r'require_barn_lead\(user, "([^"]*)"\)', handler.group(1)) == [SHIPPED_WORDS]
