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
    pattern = re.compile(r"serviceWorker\s*(?:\?\.|\.)\s*register|[\"']serviceWorker[\"']\s*\]|workbox|registerSW|PushManager|SyncManager")
    web = ROOT / "frontend" / "public"
    sources = [p for base in (SRC, web) for p in base.rglob("*")
               if p.suffix in {".js", ".jsx", ".ts", ".tsx", ".mjs", ".cjs", ".html"} and "node_modules" not in p.parts]
    hits = [str(p.relative_to(ROOT)) for p in sources if pattern.search(p.read_text(errors="replace"))]
    workers = [str(p.relative_to(ROOT)) for p in web.rglob("*.js") if re.search(r"(^|[-_.])(sw|service-?worker|worker)([-_.]|$)", p.stem)]
    assert hits == [] and workers == [], f"update docs/WEB_PWA_CAPABILITY_MATRIX.md for: {hits + workers}"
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
    assert "reloading or opening another page needs a connection" in (SRC / "components" / "ConnectionBanner.jsx").read_text()
