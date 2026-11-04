"""FF-28-R006 and R007: a broadcast's bell notice must open a real page. Notices stored /broadcasts/received/{id} and
/broadcast-threads/{id}, which were not frontend routes, so "Open" landed on the home page and the recipient could never
read the body. Every link core/broadcasts writes must match a route in frontend/src/App.js."""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]


def _links():
    source = (REPO / "backend" / "core" / "broadcasts.py").read_text(encoding="utf-8")
    return [re.sub(r"\{[^}]*\}", ":param", m) for m in re.findall(r'link=f?"(/[^"]+)"', source)]


def _routes():
    app = (REPO / "frontend" / "src" / "App.js").read_text(encoding="utf-8")
    return [re.sub(r":[A-Za-z]+", ":param", m) for m in re.findall(r'<Route path="(/[^"]+)"', app)]


def test_core_broadcasts_writes_links():
    assert _links(), "the pattern here no longer finds core/broadcasts.py's links"


def test_every_broadcast_bell_link_is_a_real_page():
    routes = _routes()
    assert not [link for link in _links() if link not in routes]
