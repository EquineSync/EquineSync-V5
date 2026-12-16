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
    html = EMAILS[name]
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


def _code_built_html(source):
    """Each piece of HTML written in code and given the name ``html``: a keyword argument or a variable."""
    for node in ast.walk(ast.parse(source)):
        value = node.value if isinstance(node, ast.keyword) and node.arg == "html" else None
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "html" for t in node.targets):
            value = node.value
        if value is None:
            continue
        if isinstance(value, ast.Call) and ast.unparse(value.func).startswith("email_look."):
            continue
        texts = [n.value for n in ast.walk(value) if isinstance(n, ast.Constant) and isinstance(n.value, str)]
        if any(re.search(r"<(p|div|a|span|table|body|h\d)\b", text) for text in texts):
            yield node.value.lineno


def test_no_email_is_sent_outside_the_look():
    """An email's HTML built in code goes through email_look. A new one that does not is named here."""
    bare = [f"{path.relative_to(BACKEND)}:{line}" for path in sorted(BACKEND.rglob("*.py"))
            if not {"tests", "scripts", ".venv"} & set(path.relative_to(BACKEND).parts)
            for line in _code_built_html(path.read_text(encoding="utf-8"))]
    assert bare == []


@pytest.mark.parametrize("source", [
    'send(html=f"<p>{x}</p>")', 'send(\n    html=(\n        f"<p>Hi {x}</p>"\n        "<p>y</p>"),\n)',
    'html = f"""\n<div style=\'color: #232734;\'>Hi</div>"""', 'send(html="<p>a</p>" + tail)'])
def test_the_bare_email_check_sees_every_way_of_writing_one(source):
    assert list(_code_built_html(source))
    assert not list(_code_built_html('send(html=email_look.message(f"<p>{x}</p>"))'))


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
    ("https://cdn.example.com/logo.png", "https://cdn.example.com/logo.png"),
    ("not an address", "https://app.example.com/brand/email/signature-lockup-512.png"),
])
def test_where_the_logo_comes_from(monkeypatch, setting, expected):
    monkeypatch.setenv("APP_BASE_URL", "https://app.example.com/")
    monkeypatch.setenv("EMAIL_LOGO_URL", setting) if setting else monkeypatch.delenv("EMAIL_LOGO_URL", raising=False)
    assert email_look.logo_address() == expected
    assert (BACKEND.parent / "frontend/public" / email_look.LOGO_PATH.lstrip("/")).exists()
