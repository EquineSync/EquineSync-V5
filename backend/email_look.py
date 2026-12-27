"""The look every email shares: light card, lilac accents, the brand's colours (docs/brand/brand-colors.json).

The templates in email_templates/ write the same values out by hand, because an email's styles have to be on the
elements themselves. tests/test_email_look.py checks that both use only these colours, that text is readable on its
ground and that nothing is under 14px. Standard library only: notifications.py and core modules import it.
"""
from __future__ import annotations

import html
import os
import re
from functools import lru_cache
from pathlib import Path

PAGE = "#E8E3EF"      # Lilac Atmosphere, its lighter end
CARD = "#FFFFFF"
PANEL = "#F7F5FA"     # the app's light canvas
LILAC = "#B8AECF"     # buttons and the line along the top of the card
LINE = "#D8D2E3"      # Frosted Lavender Gray
HEADING = "#1E2128"   # Rich Charcoal
TEXT = "#2A2A32"
MUTED = "#666674"
ACCENT = "#6E5A99"    # Deep Lilac: links, small labels and "Sync"

SANS = "-apple-system,BlinkMacSystemFont,'Segoe UI',Roboto,Helvetica,Arial,sans-serif"
SERIF = "Georgia,'Times New Roman',serif"

#: The logo on its own white plate, so it stays readable where a mail app turns the card dark.
LOGO_PATH = "/brand/email/signature-lockup-512.png"
LOGO_WIDTH = 230   # no height: EMAIL_LOGO_URL may name a picture of another shape

P = f"margin:0 0 18px 0;font-family:{SANS};font-size:16px;line-height:1.6;color:{TEXT};"
LINK = f"color:{ACCENT};text-decoration:underline;"
LABEL = f"font-family:{SANS};font-size:14px;letter-spacing:1px;text-transform:uppercase;color:{ACCENT};"
TITLE = f"margin:0 0 18px 0;font-family:{SERIF};font-size:30px;font-weight:400;line-height:1.2;color:{HEADING};"
SMALL = f"font-family:{SANS};font-size:14px;line-height:1.6;color:{MUTED};"

WORDMARK = (f'<span style="color:{TEXT};">Equine</span>'
            f'<span class="sync" style="color:{ACCENT};">Sync</span>')

_FRAME = Path(__file__).parent / "email_templates" / "_frame.html"


def logo_address() -> str:
    """Where the logo picture is served: EMAIL_LOGO_URL, or the app's own copy. A setting that still names an app
    icon, the earlier default, gets the new picture: those icons are dark squares."""
    def address(*names: str) -> str:
        value = next((v for v in (os.environ.get(n, "").strip().rstrip("/") for n in names) if v), "")
        return value if value.startswith(("https://", "http://")) else ""

    chosen = address("EMAIL_LOGO_URL")
    if chosen and not re.search(r"/(?:icon-\d+|apple-touch-icon)\.png(?:[?#]|$)", chosen, re.I):
        return html.escape(chosen, quote=True)
    return html.escape((address("APP_BASE_URL", "PUBLIC_APP_URL") or "https://www.equine-sync.com") + LOGO_PATH, quote=True)


def logo(logo_url: str) -> str:
    """The logo picture, or the name in type when there is no address to load it from. With pictures blocked, the
    picture's own words ("EquineSync") show in the same type."""
    if not logo_url:
        return f'<span style="font-family:{SERIF};font-size:26px;line-height:1.2;">{WORDMARK}</span>'
    return (f'<img src="{logo_url}" alt="EquineSync" width="{LOGO_WIDTH}" '
            f'style="display:block;width:{LOGO_WIDTH}px;max-width:100%;height:auto;border:0;'
            f'font-family:{SERIF};font-size:26px;line-height:1.2;color:{TEXT};" />')


@lru_cache(maxsize=1)
def _frame() -> str:
    return _FRAME.read_text(encoding="utf-8")


def page(content: str) -> str:
    """A whole email: ``content``, which is HTML, on the card. Adds no words of its own."""
    return _frame().replace("{content}", content)


def message(content: str, *, picture: bool = True) -> str:
    """The logo above a short message written as plain ``<p>`` and ``<a href>`` tags, in the shared look. Its words are unchanged.

    ``picture=False`` writes the name in type instead: an email that must hold no web address has no logo to load."""
    styled = content.replace("<p>", f'<p style="{P}">').replace("<a href=", f'<a style="{LINK}" href=')
    return page(f'{logo(logo_address() if picture else "")}<div style="margin:20px 0 24px 0;border-top:1px solid {LINE};font-size:0;line-height:0;">'
                f"&nbsp;</div>{styled}")
