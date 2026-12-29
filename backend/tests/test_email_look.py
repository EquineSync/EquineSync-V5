"""Every email is in the light look: the brand's colours, readable text, nothing under 14px. Pure rendering."""
import ast
import re
from html.parser import HTMLParser
from pathlib import Path

import pytest

import email_look
import mailer
from owner_digest import render_digest_html, render_weekly_recap_html

BACKEND = Path(__file__).resolve().parents[1]
TEMPLATES = sorted(p.stem for p in (BACKEND / "email_templates").glob("[a-z]*.html"))
BRAND = BACKEND.parent / "docs/brand/brand-colors.json"


def _approved():
    found = {c.upper() for c in re.findall(r"#[0-9A-Fa-f]{6}", BRAND.read_text(encoding="utf-8"))}
    return found


def _emails():
    for name in TEMPLATES:
        for base in ("_base", "_base_auth"):
            yield f"{name} in {base}", mailer.render(name, {}, base=base)
    section = {"horse_id": "h", "horse_name": "Halo", "lines": ["Halo had breakfast."]}
    for url in ("", "https://app.example.com"):
        yield f"daily digest {url}", render_digest_html({"sections": [section], "owner_updates": [{"title": "T"}]}, url)
        yield f"weekly recap {url}", render_weekly_recap_html({"sections": [section], "upcoming_count": 2}, url)
    yield "a short message", email_look.message('<p>Hi Robin,</p><p><a href="https://app.example.com">Open</a></p>')


EMAILS = dict(_emails())


def _light(colour):
    part = [int(colour[i:i + 2], 16) / 255 for i in (1, 3, 5)]
    part = [c / 12.92 if c <= 0.03928 else ((c + 0.055) / 1.055) ** 2.4 for c in part]
    return 0.2126 * part[0] + 0.7152 * part[1] + 0.0722 * part[2]


def contrast(a, b):
    high, low = sorted((_light(a), _light(b)), reverse=True)
    return (high + 0.05) / (low + 0.05)


class _Words(HTMLParser):
    """Each run of words with the colour, ground and size it is drawn in."""
    VOID = {"meta", "br", "img", "hr", "link", "input"}

    def __init__(self):
        super().__init__()
        self.stack, self.found = [("", {"color": "#000000", "ground": "#FFFFFF", "size": 16.0})], []

    def _style(self, attrs):
        look = dict(self.stack[-1][1])
        for part in (dict(attrs).get("style") or "").split(";"):
            name, _, value = part.partition(":")
            name, value = name.strip(), value.strip()
            if name == "color":
                look["color"] = value
            elif name in ("background", "background-color"):
                look["ground"] = value
            elif name == "font-size" and value.endswith("px"):
                look["size"] = float(value[:-2])
        return look

    def handle_starttag(self, tag, attrs):
        look = self._style(attrs)
        if tag == "img":
            self.found.append((dict(attrs).get("alt"), look))
        if tag not in self.VOID:
            self.stack.append((tag, look))

    def handle_startendtag(self, tag, attrs):
        self.handle_starttag(tag, attrs)
        if tag not in self.VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag):
        assert self.stack[-1][0] == tag, f"{tag} closes {self.stack[-1][0]}"
        self.stack.pop()

    def handle_data(self, data):
        if data.replace("\xa0", " ").strip() and not any(tag in ("title", "style") for tag, _ in self.stack):
            self.found.append((data.strip(), self.stack[-1][1]))


def words(html):
    reader = _Words()
    reader.feed(html)
    reader.close()
    assert len(reader.stack) == 1, "a tag is left open"
    return reader.found


@pytest.mark.parametrize("name", sorted(EMAILS))
def test_colours_contrast_and_size(name):
    check_look(name, EMAILS[name])


def check_look(name, html):
    used = {c.upper() for c in re.findall(r"#[0-9A-Fa-f]{3,8}\b(?=[;\"])", html)}
    assert used and used <= _approved(), used - _approved()
    grounds = re.findall(r"(?:background(?:-color)?:|bgcolor=\")\s*(#[0-9A-Fa-f]{6})", html)
    assert grounds and all(_light(g) > 0.4 for g in grounds), f"a dark ground in {name}"
    runs = words(html)
    assert len(runs) >= 3
    for text, look in runs:
        assert contrast(look["color"], look["ground"]) >= 4.5, (text, look)
        assert look["size"] >= 14, (text, look)
    assert "/icon-192.png" not in html   # the app icon is a dark square


def test_the_checks_catch_the_old_look():
    old = '<div style="background:#232734;color:#F7F8FA;"><span style="font-size:12px;color:#7a7a7a;">small</span></div>'
    (text, look), = words(old)
    assert (text, look["size"]) == ("small", 12.0) and contrast(look["color"], look["ground"]) < 4.5
    assert _light(look["ground"]) < 0.4 and "#7A7A7A" not in _approved()


#: Product files that write HTML for something other than an email, or are the look itself.
HTML_NOT_FOR_EMAIL = {
    "core/docusign_envelopes.py": "agreement PDFs",
    "core/invoice_documents.py": "invoice PDFs",
    "core/readiness_rubric.py": "a table in a report",
    "email_look.py": "the look itself",
    "owner_digest.py": "the digests, rendered in full above",
}
TAG = re.compile(r"<(?:p|div|a|span|table|html|body|ul|ol|li|br|strong|em|h[1-6])(?:\s[^<>]*)?/?(?:>|$)", re.I)


def _product_files():
    for path in sorted(BACKEND.rglob("*.py")):
        name = path.relative_to(BACKEND)
        if not {"tests", "scripts", ".venv"} & set(name.parts):
            yield str(name), path.read_text(encoding="utf-8")


def _messages(tree):
    return [n for n in ast.walk(tree) if isinstance(n, ast.Call) and ast.unparse(n.func) == "email_look.message"]


def _bare_html(source):
    """The lines where HTML is written in code but not inside ``email_look.message(...)``."""
    tree = ast.parse(source)
    skip = {id(part) for call in _messages(tree) for part in ast.walk(call)}
    skip |= {id(n.value) for n in ast.walk(tree) if isinstance(n, ast.Expr)}   # docstrings
    return [n.lineno for n in ast.walk(tree) if isinstance(n, ast.Constant) and isinstance(n.value, str)
            and id(n) not in skip and TAG.search(n.value)]


def test_no_email_is_written_outside_the_look():
    """A file that writes HTML of its own is named here: send it through email_look, or say above what it is for."""
    bare = {name: lines for name, source in _product_files() if (lines := _bare_html(source))}
    assert {name: lines for name, lines in bare.items() if name not in HTML_NOT_FOR_EMAIL} == {}


@pytest.mark.parametrize("source", [
    'send(html=f"<p>{x}</p>")', 'send(\n    html=(\n        f"<p>Hi {x}</p>"\n        "y"),\n)', 'html = """\n<div style=\'\'>"""',
    'body_html = f"<p>{x}</p>"\nsend(html=body_html)', 'send(**{"html": "<P>x</P>"})', 'html += "a<br/>b"',
    'def build(x):\n    return "<ul><li>" + x'])
def test_the_bare_email_check_sees_each_way_of_writing_one(source):
    assert _bare_html(source)


def test_the_bare_email_check_passes_the_look():
    assert not _bare_html('send(html=email_look.message(f"<p>{x}</p>") if a else None)')


class _Blanks(ast.NodeTransformer):
    """The words filled in when an email is sent become "Robin"; the look's own styles stay."""
    def visit_FormattedValue(self, node):
        return node if ast.unparse(node.value).startswith("email_look.") else ast.Constant("Robin")


def _written_messages():
    for name, source in _product_files():
        for call in _messages(ast.parse(source)):
            content = _Blanks().visit(call.args[0])
            code = compile(ast.fix_missing_locations(ast.Expression(content)), name, "eval")
            yield name, email_look.message(eval(code, {"email_look": email_look}))


def test_every_message_written_in_code_is_in_the_look():
    seen = []
    for name, html in _written_messages():
        check_look(name, html)
        seen.append(name)
    assert sorted(seen) == ["core/document_handoff_notices.py", "core/event_estimate_reviews.py",
                            "core/event_estimate_reviews.py", "core/guardian_first_joins.py",
                            "core/minor_communication.py", "core/provider_kyc.py", "core/tack_loans.py",
                            "notifications.py", "routes/auth.py", "routes/owner_record_links.py"]


def test_a_short_message_keeps_its_words():
    html = email_look.message("<p>Robin &amp; Halo</p><p>— EquineSync</p>")
    assert [text for text, _ in words(html)] == ["EquineSync", "Robin & Halo", "— EquineSync"]


def test_a_message_without_the_picture_holds_no_web_address():
    html = email_look.message("<p>Robin</p>", picture=False)
    assert "http" not in html and "<img" not in html and [t for t, _ in words(html)][:2] == ["Equine", "Sync"]


@pytest.mark.parametrize("setting, expected", [
    (None, "https://app.example.com/brand/email/signature-lockup-512.png"),
    ("https://cdn.example.com/icon-192.png", "https://app.example.com/brand/email/signature-lockup-512.png"),
    ("https://cdn.example.com/icon-192.png?v=2", "https://app.example.com/brand/email/signature-lockup-512.png"),
    ("https://cdn.example.com/apple-touch-icon.png", "https://app.example.com/brand/email/signature-lockup-512.png"),
    ("https://cdn.example.com/logo.png", "https://cdn.example.com/logo.png"),
    ("not an address", "https://app.example.com/brand/email/signature-lockup-512.png"),
])
def test_where_the_logo_comes_from(monkeypatch, setting, expected):
    monkeypatch.setenv("APP_BASE_URL", "https://app.example.com/")
    monkeypatch.setenv("EMAIL_LOGO_URL", setting) if setting else monkeypatch.delenv("EMAIL_LOGO_URL", raising=False)
    assert email_look.logo_address() == expected
    assert (BACKEND.parent / "frontend/public" / email_look.LOGO_PATH.lstrip("/")).exists()
