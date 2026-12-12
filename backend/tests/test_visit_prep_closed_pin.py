"""FF-26-R004: the horse's visit-prep panel stops offering answers on a closed list by the server's own words.

frontend/src/components/HorseVisitPrepPanel.jsx recognises the 409 that core/provider_visit_prep.py record() gives
when the provider no longer holds a grant for the horse, by its exact detail, and then shows that sentence in place of
the list's Record and Answer buttons. Reword one without the other and the panel goes back to offering a save that is
always refused. HorseVisitPrepPanel.test.jsx checks the frontend side; this test runs with backend-only changes too.
"""
from __future__ import annotations

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def test_panel_uses_the_servers_closed_words():
    frontend = (ROOT / "frontend" / "src" / "components" / "HorseVisitPrepPanel.jsx").read_text(encoding="utf-8")
    core = (ROOT / "backend" / "core" / "provider_visit_prep.py").read_text(encoding="utf-8")
    words = re.search(r'export const VISIT_PREP_CLOSED = "([^"]+)";', frontend)
    assert words, "HorseVisitPrepPanel.jsx no longer exports VISIT_PREP_CLOSED as a string literal"
    record = re.search(r"\nasync def record\((.*?)(?=\nasync def |\ndef |\Z)", core, re.S)
    assert record, "core/provider_visit_prep.py no longer has record()"
    assert f'raise HTTPException(409, "{words.group(1)}")' in record.group(1)
