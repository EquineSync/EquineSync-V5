"""FF-09-R006: the Need help menu entry for barn staff who are not leads depends on one sentence.

frontend/src/lib/careHelp.js counts a 403 from GET /api/care-help/settings as "Need help is here" only when its
detail is exactly the lead-only refusal routes/care_help.py gives. Reword one without the other and grooms and
working students lose the menu entry. CareNeedHelp.test.jsx checks the same pair from the frontend side; this
test runs with backend-only changes too.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_frontend_probe_uses_the_routes_lead_refusal_words():
    frontend = (ROOT / "frontend" / "src" / "lib" / "careHelp.js").read_text(encoding="utf-8")
    route = (ROOT / "backend" / "routes" / "care_help.py").read_text(encoding="utf-8")
    words = re.search(r'export const LEAD_REFUSAL = "([^"]+)";', frontend)
    assert words, "careHelp.js no longer exports LEAD_REFUSAL as a string literal"
    # The GET /care-help/settings handler only: other handlers in the file refuse with other words.
    handler = re.search(r'@router\.get\("/care-help/settings"\)(.*?)(?=\n    @router\.|\Z)', route, re.S)
    assert handler, "routes/care_help.py no longer has a GET /care-help/settings handler"
    assert f'require_barn_lead(user, "{words.group(1)}")' in handler.group(1)
