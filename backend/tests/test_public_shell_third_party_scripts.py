"""The public shell (frontend/public/index.html) loads no script from a third-party host.

Founder decision, 12 Sep 2026: the Emergent builder's preview logger
(https://assets.emergent.sh/scripts/emergent-main.js) was removed from the page. It wrapped
fetch and XMLHttpRequest, captured console output and up to 500 characters of every API
response body, and posted them to the parent frame with a wildcard target origin. Outside
the builder's preview panel that data went nowhere, but it was remotely changeable code
running inside the web app and the Capacitor shell (docs/PILOT_EVIDENCE_PRIVACY_PROTOCOL.md).
"""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
INDEX_HTML = ROOT / "frontend" / "public" / "index.html"
INDEX_CSS = ROOT / "frontend" / "src" / "index.css"


def _script_sources(html: str) -> list[str]:
    return re.findall(r"<script[^>]*\ssrc=[\"']([^\"']+)[\"']", html, flags=re.IGNORECASE)


def test_public_shell_loads_no_third_party_script():
    html = INDEX_HTML.read_text(encoding="utf-8")
    external = [src for src in _script_sources(html) if re.match(r"(?i)^(https?:)?//", src)]
    assert external == [], f"third-party script tags in the public shell: {external}"


def test_public_shell_carries_no_emergent_remnants():
    html = INDEX_HTML.read_text(encoding="utf-8")
    assert "emergent" not in html.lower()
    assert "DataCloneError" not in html  # the inline shim existed only to swallow the logger's errors
    assert "emergent.sh" not in INDEX_CSS.read_text(encoding="utf-8")  # the badge-hiding rule
