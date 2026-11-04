"""FF-28-R006 and R007: a broadcast's bell notice must open a real page. Notices stored /broadcasts/received/{id} and
/broadcast-threads/{id}, which were not frontend routes, so "Open" landed on the home page and the recipient could never
read the body. Every path core/broadcasts writes must match a route in frontend/src/App.js, and the screens must read
the shapes the routes return."""
import re
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
EXPECTED = {"/broadcasts/received/:param", "/broadcast-threads/:param"}


def _links():
    """Any quoted page path in core/broadcasts.py, whatever writes it."""
    source = (REPO / "backend" / "core" / "broadcasts.py").read_text(encoding="utf-8")
    paths = re.findall(r'"(/broadcast[^"]*)"', source) + re.findall(r"'(/broadcast[^']*)'", source)
    return {re.sub(r"\{[^}]*\}", ":param", path) for path in paths}


def _routes():
    app = (REPO / "frontend" / "src" / "App.js").read_text(encoding="utf-8")
    return {re.sub(r":[A-Za-z]+", ":param", path) for path in re.findall(r'<Route path="(/[^"]+)"', app)}


def test_core_broadcasts_writes_exactly_the_known_links():
    assert _links() == EXPECTED     # a new link is added here once it has a page


def test_every_broadcast_bell_link_is_a_real_page():
    assert _links() <= _routes()


def test_the_screens_read_the_lists_the_routes_return():
    routes = (REPO / "backend" / "routes" / "broadcasts.py").read_text(encoding="utf-8")
    page = (REPO / "frontend" / "src" / "pages" / "Broadcasts.jsx").read_text(encoding="utf-8")
    assert '{"broadcasts": await broadcasts.received(' in routes and "data?.broadcasts" in page
    assert '{"threads": await broadcasts.threads_for(' in routes and "data?.threads" in page
