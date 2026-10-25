"""FF-39-R011: docs/WEB_PWA_CAPABILITY_MATRIX.md says the web build has no
service worker and so no offline reload, background sync or web push. Keep
that true, or update the matrix in the same change."""
from __future__ import annotations

import json
import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
SRC = ROOT / "frontend" / "src"
MATRIX = (ROOT / "docs" / "WEB_PWA_CAPABILITY_MATRIX.md").read_text()


def test_no_service_worker_is_registered_while_the_matrix_says_none():
    pattern = re.compile(r"serviceWorker\s*\.\s*register|workbox|registerSW|PushManager|SyncManager")
    hits = [str(p.relative_to(ROOT)) for p in SRC.rglob("*.js*") if pattern.search(p.read_text(errors="replace"))]
    assert hits == [], f"update docs/WEB_PWA_CAPABILITY_MATRIX.md for: {hits}"
    assert "| Service worker | None." in MATRIX


def test_manifest_facts_in_the_matrix_match_the_manifest():
    manifest = json.loads((ROOT / "frontend" / "public" / "manifest.json").read_text())
    assert manifest["display"] == "standalone" and "`display: standalone`" in MATRIX
    sizes = {icon["sizes"] for icon in manifest["icons"]}
    assert {"192x192", "512x512"} <= sizes
    assert '<link rel="manifest"' in (ROOT / "frontend" / "public" / "index.html").read_text()


def test_the_signed_in_shell_shows_the_connection_state():
    shell = (SRC / "components" / "AppShell.jsx").read_text()
    assert "<ConnectionBanner />" in shell
    assert "Reloading or opening another page needs a connection" in (SRC / "components" / "ConnectionBanner.jsx").read_text()
