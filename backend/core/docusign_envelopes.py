"""Live DocuSign envelope sending (FF-30-R006), founder rows D1-D5, 28 Oct 2026.

Dormant: nothing is sent unless ``COMMS_FEATURES`` names ``docusign_send``,
and even then an envelope leaves the platform only in one of two modes:

* **sandbox**: the existing sandbox configuration passes
  (``document_signing.docusign_sandbox_ready``: demo hosts, sandbox flag,
  sandbox signer inbox). Every signer's email is replaced by the sandbox
  inbox, so a staging send never reaches a real participant.
* **live**: ``DOCUSIGN_LIVE_ENVELOPES_ENABLED=true`` *and* the live DocuSign
  hosts. That flag stays unset on production until the founder lifts the
  pilot stop rules ("Legal signature sends", "DocuSign production
  envelopes", PILOT_EVIDENCE_PRIVACY_PROTOCOL.md).

Founder rows:

* D1: boarding agreements, lease agreements, liability waivers and releases,
  and training and lesson contracts go to DocuSign; anything else stays an
  in-app acknowledgement (``SEND_TYPES``; the lease is ``lease_agreement``, FF-07-R002).
* D3: for a minor, any one verified guardian signs and the minor never does.
  The guardian must hold a current guardian link, checked at send through the
  same guardian guard as every other document action; an account link never
  stands in for a guardian.

What is signed is the barn's stored agreement text (FF-30-R012, core/
agreement_texts.py), the current verified version rendered to a PDF here,
never a provider-side template: the envelope records the version and the
hash of both the text and the PDF.

A request is claimed with a compare-and-set. A retry checks DocuSign for an
earlier envelope using the journal and the request's hidden custom field.
Overlapping attempts can leave extra envelopes for staff to review.
"""
from __future__ import annotations

import base64
import hashlib
import html
import io
import logging
import os
import uuid
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional
from urllib.parse import urlparse

from core import barn_scope

FEATURE = "docusign_send"
LIVE_FLAG = "DOCUSIGN_LIVE_ENVELOPES_ENABLED"
LIVE_AUTH_SERVER = "account.docusign.com"
MODE_OFF, MODE_SANDBOX, MODE_LIVE, MODE_MISCONFIGURED = "off", "sandbox", "live", "misconfigured"

# D1. Liability waivers and releases: both waiver types. Training and lesson
# contracts: the lesson program agreement and the trainer service agreement.
# Founder, 28 Oct: the media/photo release and the emergency vet
# authorization go to DocuSign too.
SEND_TYPES = frozenset({
    "boarding_facility_services_agreement",
    "media_photo_release",
    "emergency_vet_authorization",
    "general_liability_waiver",
    "minor_participant_liability_waiver",
    "lesson_program_agreement",
    "trainer_service_provider_agreement",
    "lease_agreement",
})
FACILITY_COUNTERSIGNER_ROLES = barn_scope.BARN_MANAGEMENT_ROLES

SEND_FIELD = "docusign_send"
ATTACHMENT_CHECKED = f"{SEND_FIELD}.attachment_observation_checked"
CLAIMED, SENT, FAILED = "claimed", "sent", "failed"
# An attempt that has not finished after this long is taken to have stopped;
# the next attempt looks for its envelope before creating one.
CLAIM_STALE_AFTER = timedelta(minutes=10)
REQUEST_ID_FIELD = "equinesync_request_id"
ATTEMPT_ID_FIELD = "equinesync_attempt_id"
MAX_TEXT_BYTES = 400_000


EARLIER_ATTEMPT_OTHER_ACCOUNT = ("An earlier send of this agreement was tried from another DocuSign account, so it "
                                 "can't be checked here. Nothing was sent. Please contact support.")


class SendRefused(Exception):
    """A send that must not go ahead, with the HTTP status and a stable code
    (and DocuSign's own error code, when DocuSign gave one)."""

    def __init__(self, status: int, code: str, message: str, provider_error: Optional[str] = None):
        super().__init__(message)
        self.status, self.code, self.message, self.provider_error = status, code, message, provider_error


def _sign_in_refusal(failure: "DocuSignSignInFailed", *, recovering_boarding=False) -> "SendRefused":
    outcome = "The earlier send is still unconfirmed" if recovering_boarding else "Nothing was sent"
    if failure.code == "docusign_unreachable":
        return SendRefused(502, "docusign_unreachable", f"DocuSign could not be reached to sign in. {outcome}; try again later.",
                           provider_error=failure.code)
    return SendRefused(502, "docusign_sign_in_failed",
                       f"DocuSign refused EquineSync's sign-in ({failure.code}). {outcome}.", provider_error=failure.code)


class DocuSignSignInFailed(RuntimeError):
    """DocuSign refused EquineSync's sign-in (the JWT token), so no call that
    needs it can have done anything. ``code`` is DocuSign's short error code
    (for example consent_required or invalid_grant) or one of ours
    (private_key_unreadable, credentials_incomplete, docusign_unreachable).
    Never a secret."""

    def __init__(self, code: str, missing: Optional[List[str]] = None):
        super().__init__(code)
        self.code = code
        self.missing = list(missing or [])   # setting names only, never values


def _safe_code(value: Any, fallback: str) -> str:
    import re
    text = str(value or "").strip().lower()
    return text if re.fullmatch(r"[a-z0-9_]{1,64}", text) else fallback


def enabled() -> bool:
    from core import comms_features
    return comms_features.enabled(FEATURE)


def _env(env: Optional[Mapping[str, str]]) -> Mapping[str, str]:
    return env if env is not None else os.environ


def _live_hosts(env: Mapping[str, str]) -> bool:
    """The live DocuSign REST root, read the same way by both URL parsers: a
    value the standard library and urllib3 (what requests sends to) would
    read as different hosts is refused, as is any userinfo, port or extra."""
    from urllib3.util import parse_url
    from core.document_signing import docusign_auth_server, docusign_base_url
    raw = docusign_base_url(env)
    if any(ch in raw for ch in "\\@ \t\r\n") or docusign_auth_server(env) != LIVE_AUTH_SERVER:
        return False
    try:
        base, other = urlparse(raw), parse_url(raw)
        host, port = (base.hostname or "").lower(), base.port
    except ValueError:  # urllib3's LocationParseError is a ValueError too: a malformed root is not live
        return False
    return (base.scheme == "https" and host == (other.host or "").lower() and port is None and other.port is None
            and host.endswith(".docusign.net") and host != "demo.docusign.net"
            and base.path.rstrip("/") == "/restapi" and not base.query and not base.params and not base.fragment)


def mode(env: Optional[Mapping[str, str]] = None) -> str:
    """Which envelopes this deployment may send: off, sandbox or live. A live
    flag without live hosts and full credentials is misconfigured, never a
    silent fall back to sandbox."""
    from core.document_signing import docusign_missing_required_env, docusign_sandbox_ready
    e = _env(env)
    if not enabled():
        return MODE_OFF
    if (e.get(LIVE_FLAG) or "").strip().lower() == "true":
        return MODE_LIVE if _live_hosts(e) and not docusign_missing_required_env(e) else MODE_MISCONFIGURED
    return MODE_SANDBOX if docusign_sandbox_ready(e)[0] else MODE_OFF


def _now() -> datetime:
    return datetime.now(timezone.utc)


# ------------------------------------------------------------------ signers

def is_minor(doc: Dict[str, Any], student: Optional[Dict[str, Any]]) -> bool:
    """A guardian signs when either the request or the student's own record
    says minor (or age unknown): a stored "adult" never overrides a minor
    birthdate (core/minor_safety.minor_status_for_student)."""
    from core.minor_safety import minor_status_for_student, requires_guardian
    return requires_guardian(doc.get("minor_status")) or bool(student and requires_guardian(minor_status_for_student(student)))


def countersigner_plan(doc: Dict[str, Any], sender: Dict[str, Any],
                       facility_countersigner_user_id: Optional[str]) -> Optional[Dict[str, str]]:
    """The barn's countersigner, where the document type needs one: the
    named manager, else the sender."""
    from core.document_workflows import SIGNER_FACILITY_COUNTERSIGNER
    if SIGNER_FACILITY_COUNTERSIGNER not in (doc.get("signer_roles") or []):
        return None
    return {"role": "facility_countersigner", "user_id": str(facility_countersigner_user_id or sender.get("id") or "").strip()}


async def load_signers(db, plan: List[Dict[str, str]], *, barn_id: str) -> List[Dict[str, Any]]:
    """The plan's people, in routing order. Each must be a current account
    with an email address; the countersigner is one of this barn's managers."""
    from core.account_memberships import principal_is_current
    if len({p["user_id"] for p in plan}) != len(plan):
        raise SendRefused(422, "signer_repeated", "One person cannot sign in two places on the same agreement.")
    rows = {u["id"]: u for u in await db.users.find(
        {"id": {"$in": [p["user_id"] for p in plan]}},
        {"_id": 0, "id": 1, "full_name": 1, "email": 1, "role": 1, "barn_id": 1,
         "account_status": 1, "status": 1, "role_status": 1, "disabled": 1}).to_list(len(plan))}
    signers = []
    for order, p in enumerate(plan, start=1):
        row = rows.get(p["user_id"])
        if not row or not principal_is_current(row) or not str(row.get("email") or "").strip():
            raise SendRefused(409, "signer_unavailable", "A signer's account is not current or has no email address.")
        if p["role"] == "facility_countersigner" and (
                row.get("role") not in FACILITY_COUNTERSIGNER_ROLES or row.get("barn_id") != barn_id):
            raise SendRefused(422, "countersigner_not_barn_management",
                              "The barn's countersigner is one of this barn's managers.")
        signers.append({"role": p["role"], "user_id": p["user_id"], "name": str(row.get("full_name") or row["email"]).strip(),
                        "email": str(row["email"]).strip(), "routing_order": order})
    return signers


async def resolve_signers(db, *, doc: Dict[str, Any], barn_id: str, sender: Dict[str, Any],
                          student: Optional[Dict[str, Any]],
                          facility_countersigner_user_id: Optional[str]) -> List[Dict[str, Any]]:
    """An adult's agreement: the subject signs, then the barn's countersigner
    where the document type needs one. A minor's agreement goes to every
    verified guardian instead (core/guardian_envelopes.py)."""
    if is_minor(doc, student):
        raise SendRefused(422, "minor_goes_to_guardians", "An agreement about a minor is sent to each verified guardian.")
    subject = str(doc.get("subject_user_id") or (student or {}).get("user_id") or "").strip()
    if not subject:
        raise SendRefused(422, "subject_account_required", "The person who signs needs an EquineSync account.")
    plan = [{"role": "subject", "user_id": subject}]
    counter = countersigner_plan(doc, sender, facility_countersigner_user_id)
    return await load_signers(db, plan + ([counter] if counter else []), barn_id=barn_id)


# ---------------------------------------------------------------- document

def _anchor(kind: str, order: int) -> str:
    return f"/es_{kind}_{order}/"


ANCHOR_PREFIX = "/es_"


def amendment_cover(amendment: Optional[Dict[str, Any]]) -> Optional[List[str]]:
    """An amendment's draft opens with a page saying what it amends, its dates and what changes (lead, #1999); None for
    any other request. Read from the draft's own `amendment` block (core/agreement_amendments._draft).

    The lead's review of #2009: no change number (the first change ever would read "Change 2", and declined ones use
    numbers up); the signing day only when DocuSign gave the completion's own time, and every day said to be UTC; and
    a change to a changed agreement says it is itself a change and names the first agreement of its chain."""
    if not isinstance(amendment, dict) or not amendment.get("number"):
        return None
    amends = amendment.get("amends") if isinstance(amendment.get("amends"), dict) else {}
    what = str(amends.get("display_name") or "the signed agreement")
    direct = amends.get("request_id") or amendment.get("original_request_id")
    first = amendment.get("original_request_id")
    signed = f", stored text version {amends['text_version']}" if amends.get("text_version") else ""
    # The day the whole envelope completed, which is what DocuSign reports (the lead's review of #2012, point 5).
    signed += f", completed on {amends['signed_on']} (UTC)" if amends.get("signed_on") else ""
    lines = ["A change to a signed agreement", f"It amends {what} (request {direct}){signed}."]
    if first and direct and first != direct:
        # From the third change on, the agreement amended changed the one before it, not the first (point 3).
        lines.append(f"That agreement is itself a change; the first agreement in its chain is request {first}.")
    return lines + [f"Proposed to take effect {amendment.get('effective_from')}; it takes effect on that day or the "
                    "day this is signed (UTC), whichever is later.",
                    f"What changes: {amendment.get('effects') or ''}"]


MAX_PAGES = 300   # an envelope's pages, a cover page's included
_BREAK_AFTER = 30   # a run of this many characters with no space may break: the renderer otherwise cuts it off
_MARGIN = 54   # points, on each side of the letter page
_CONTEXT = 3   # characters a mark or invisible character is checked after: its own letter and marks before it
_CLIP_SLACK = 0.5   # points a glyph's box may reach past the margin: the renderer clips the text at the margin


def _breakable(line: str) -> str:
    """A long unbroken run (a URL, say) gets a zero-width space every _BREAK_AFTER characters, where the renderer may
    wrap it; otherwise it would cut the run at the margin with no error (the lead's reviews of #2009, point 2, and of
    #2012, for the agreement's own text)."""
    import re
    return re.sub(r"\S{%d,}" % (_BREAK_AFTER + 1),
                  lambda run: "\u200b".join(run.group(0)[i:i + _BREAK_AFTER]
                                            for i in range(0, len(run.group(0)), _BREAK_AFTER)), line)


def _plain_printed(text: str) -> str:
    """Printed text as it reads: ligatures and compatibility forms folded, invisible formatting (soft hyphens,
    zero-width characters) dropped, lower case."""
    import unicodedata
    folded = unicodedata.normalize("NFKC", text)
    return "".join(ch for ch in folded if unicodedata.category(ch) != "Cf").lower()


def _marker_refusal(cover: Optional[List[str]], horse: Optional[List[str]] = None) -> "SendRefused":
    parts = (["The agreement text", "its title", "a signer's name"] + (["the cover page"] if cover else [])
             + (["the horse's name"] if horse else []))
    where = ", ".join(parts[:-1]) + " or " + parts[-1]
    return SendRefused(409, "reserved_marker_in_text", f"{where} contains '{ANCHOR_PREFIX}', which signing reserves.")


def _unprintable(where: str, chars) -> "SendRefused":
    """Names each character that can't print by its code point, since the character itself may show as nothing."""
    codes = sorted({f"U+{ord(ch):04X}" for ch in chars})
    named = ", ".join(codes[:5]) + (f" and {len(codes) - 5} more" if len(codes) > 5 else "")
    return SendRefused(422, "unprintable_character", f"{where} has a character that can't be printed: {named}. "
                                                     "Remove it or type it another way, then try again.")


def _invisible(ch: str) -> bool:
    """Prints as nothing by design, so nothing is lost when the renderer draws no glyph for it: a variation selector
    (it picks how the character before it looks, an emoji's colour form, say) or invisible formatting (a zero-width
    joiner, a direction mark, a flag's tag characters)."""
    import unicodedata
    cp = ord(ch)
    return (0xFE00 <= cp <= 0xFE0F or 0xE0100 <= cp <= 0xE01EF or 0x180B <= cp <= 0x180F
            or unicodedata.category(ch) == "Cf")


def _not_printable_as_typed(ch: str) -> bool:
    """A control character prints nothing or the wrong glyph (a NUL drops the rest of its line with no error), and a
    surrogate or a noncharacter isn't a character: it prints as the replacement mark. Line breaks and tabs are kept;
    a form feed is a line break by the time this is asked (render_pdf)."""
    import unicodedata
    cp = ord(ch)
    return ((unicodedata.category(ch) in ("Cc", "Cs") and ch not in "\n\r\t")
            or 0xFDD0 <= cp <= 0xFDEF or (cp & 0xFFFE) == 0xFFFE)


def _printed_chars(document):
    """Each glyph drawn: (its character, its glyph id, how far it reaches past either margin), page by page. A glyph
    shaped from several characters (a Devanagari conjunct, an Arabic ligature) has a real glyph id and U+FFFD as its
    character; only glyph id 0 is a character no font could draw. The text is clipped to the box it is placed in, so a
    glyph past the margin is drawn but not printed, though the page goes on: at pymupdf 1.28.2 a 90-character run's
    ink stops at the margin and the page reads it back cut short (#2028)."""
    for page in document:
        right = page.rect.width - _MARGIN
        for span in page.get_texttrace():
            for unicode, glyph, _origin, bbox in span["chars"]:
                yield unicode, glyph, max(_MARGIN - bbox[0], bbox[2] - right)


def _probe_lines(lines: List[str], style: str) -> Optional[List[int]]:
    """How many glyphs no font draws (glyph id 0) on each of these lines, each printed after an "x" and a space with the
    envelope's fonts. A line starts where an "x" is drawn at the left edge (none wraps: each is a few characters), and
    the space keeps the "x" from joining what follows. None when the lines can't be told apart."""
    import pymupdf
    content = "<html><body>" + "".join(f"<p>x {html.escape(line)}</p>" for line in lines) + "</body></html>"
    story = pymupdf.Story(html=content, user_css=style)
    output = io.BytesIO()
    writer = pymupdf.DocumentWriter(output)
    page = pymupdf.paper_rect("letter")
    try:
        more = True
        while more:
            device = writer.begin_page(page)
            more, _ = story.place(page + (_MARGIN, _MARGIN, -_MARGIN, -_MARGIN))
            story.draw(device)
            writer.end_page()
    finally:
        writer.close()
    counts, start = [], None
    with pymupdf.open(stream=output.getvalue(), filetype="pdf") as probe:
        for drawn in probe:
            for span in drawn.get_texttrace():
                for unicode, glyph, origin, _bbox in span["chars"]:
                    start = origin[0] if start is None else start
                    if unicode == ord("x") and glyph and abs(origin[0] - start) < 0.5:
                        counts.append(0)
                    elif counts:
                        counts[-1] += glyph == 0
    return counts if len(counts) == len(lines) else None


def _joins_on(ch: str) -> bool:
    """A mark or an invisible character: what it draws depends on the letter it follows."""
    import unicodedata
    return _invisible(ch) or unicodedata.category(ch).startswith("M")


def _with_its_letter(value: str, i: int) -> str:
    """The character at i, after the letter it stands on and any marks between (at most _CONTEXT before it)."""
    start = i
    while start > 0 and i - start < _CONTEXT and not value[start - 1].isspace():
        start -= 1
        if not _joins_on(value[start]):
            break
    return value[start:i + 1]


def _glyphs_in_context(sources: List[tuple], style: str):
    """(the characters that draw no glyph where they stand, how many glyph 0s the invisible ones account for).

    A letter is drawn alone. A mark, an invisible character, or a letter that draws nothing alone is drawn after the
    letter it stands on, then without it: it draws nothing when it adds a glyph 0. Alone, an Arabic mark draws nothing
    that prints on its own letter (the lead's review of #2028)."""
    from collections import Counter
    windows = Counter()
    for _, values in sources:
        for value in values:
            for i, ch in enumerate(value):
                if ord(ch) > 127:
                    windows[(ch, _with_its_letter(value, i))] += 1
    letters = sorted({ch for ch, _ in windows if not _joins_on(ch)})
    drawn = _probe_lines(letters, style) if letters else []
    if drawn is None:
        return set(), 0
    alone_lost = {ch for ch, zeros in zip(letters, drawn) if zeros}
    near = [(ch, window, times) for (ch, window), times in windows.items() if _joins_on(ch) or ch in alone_lost]
    with_it = _probe_lines([window for _, window, _ in near], style) if near else []
    without = _probe_lines([window[:-1] for _, window, _ in near], style) if near else []
    if with_it is None or without is None:
        return set(), 0
    lost, harmless = set(), 0
    for (ch, _window, times), zeros, before in zip(near, with_it, without):
        if zeros > before:
            if _invisible(ch):
                harmless += (zeros - before) * times
            else:
                lost.add(ch)
    return lost, harmless


def check_printed(pdf: bytes, *, signers: List[Dict[str, Any]], cover: Optional[List[str]] = None,
                  sources: Optional[List[tuple]] = None, style: str = "", horse: Optional[List[str]] = None) -> None:
    """What prints, not only what was typed (the lead's reviews of #2009 and #2012): the signing marker appears only in
    the signature blocks, twice for each signer; no glyph reaches past the margin, where it would be cut off; and no
    character is lost for want of a font. Text read back from the page isn't compared with what was typed: for Hindi,
    Arabic, Thai or an emoji it reads back differently while printing correctly.

    ``sources`` are (where, [texts]) as typed, to name a lost character and where it is."""
    import pymupdf
    sources = sources or []
    with pymupdf.open(stream=pdf, filetype="pdf") as printed_doc:
        printed = _plain_printed("".join(page.get_text() for page in printed_doc))
        if printed.count(ANCHOR_PREFIX) != 2 * len(signers):
            raise _marker_refusal(cover, horse)
        lost, cut_off = 0, False
        for _unicode, glyph, reach in _printed_chars(printed_doc):
            cut_off = cut_off or reach > _CLIP_SLACK
            lost += glyph == 0
    if cut_off:
        raise SendRefused(422, "line_overflow", "Part of a line is too wide for the page and would be cut off. Break "
                                                "up a very long word or web address, then try again.")
    if not lost:
        return
    missing, harmless = _glyphs_in_context(sources, style)
    for where, values in sources:
        here = [ch for ch in missing if any(ch in value for value in values)]
        if here:
            raise _unprintable(where, here)
    # Only an invisible character whose own place draws no glyph loses nothing; any glyph 0 more than those is a loss
    # not traced to one character, and it is refused all the same (the lead's review of #2028).
    if lost > harmless:
        raise SendRefused(422, "unprintable_character", "This agreement has a character that can't be printed. Remove "
                                                        "any unusual symbols, then try again.")


def render_pdf(*, title: str, text: str, reference: Dict[str, Any], signers: List[Dict[str, Any]],
               boarding_term: Optional[dict] = None, cover: Optional[List[str]] = None,
               horse_name: Optional[str] = None) -> bytes:
    """The stored agreement text, as written, with one signature block per
    signer. DocuSign places its tabs on the hidden anchors in each block, and
    on every other match, so text or a name carrying the anchor prefix is
    refused rather than signed in the wrong place. What doesn't print is
    refused too, never sent missing (check_printed).

    ``horse_name`` (the emergency veterinary care authorization, #1588): one line naming the horse the form is for,
    after the agreement's own text, checked as every other printed source is (core/emergency_vet_form.send_binding)."""
    if len(text.encode("utf-8", "surrogatepass")) > MAX_TEXT_BYTES:
        raise SendRefused(409, "agreement_text_too_large", "This agreement text is too large to send.")
    # A form feed (in text copied from a PDF, say) prints as a line break; stored text keeps it (the lead's review of
    # #2028). The offer's appearance check reads it as the whitespace it is.
    text, title = text.replace("\f", "\n"), title.replace("\f", "\n")
    cover = [line.replace("\f", "\n") for line in cover] if cover else cover
    signers = [{**s, "name": str(s["name"]).replace("\f", " ")} for s in signers]
    terms = []
    if boarding_term is not None:
        from core.boarding_agreement_terms import term_lines
        terms = list(term_lines(boarding_term))
    horse = [f"Horse: {horse_name}"] if horse_name else []
    sources = [("The agreement text", [text]), ("The agreement's title", [title]),
               ("A signer's name", [s["name"] for s in signers]), ("The cover page", list(cover or [])),
               ("The fixed term", terms), ("The horse's name", horse)]
    # Refused as typed, since it can't print (the lead's review of #2012).
    for where, values in sources:
        controls = [ch for value in values for ch in value if _not_printable_as_typed(ch)]
        if controls:
            raise _unprintable(where, controls)
    # Folded as the printed check reads it, so a marker hidden behind a soft hyphen is refused before rendering, never
    # left to make up the printed count (CodeRabbit on #2012).
    if any(ANCHOR_PREFIX in _plain_printed(value) for _, values in sources for value in values):
        raise _marker_refusal(cover, horse)
    arguments = dict(title=title, text=text, reference=reference, signers=signers, terms=terms,
                     boarding=boarding_term is not None, cover=cover, sources=sources, horse=horse)
    try:
        return _rendered(**arguments, wrap=False)
    except SendRefused as refused:
        if refused.code != "line_overflow":
            raise
    # Long runs are broken only when one would be cut off, so text that fits reads back from the page as stored (the
    # fixed-term offer's appearance check compares it word for word). A run that still can't fit is refused.
    return _rendered(**arguments, wrap=True)


def _rendered(*, title, text, reference, signers, terms, boarding, cover, sources, wrap, horse=()) -> bytes:
    import pymupdf
    fit = _breakable if wrap else (lambda value: value)
    blocks = "".join(
        f'<div class="sign"><p>{html.escape(s["role"].replace("_", " ").capitalize())}: {html.escape(fit(s["name"]))}</p>'
        f'<p>Signature: <span class="anchor">{_anchor("sig", s["routing_order"])}</span></p>'
        f'<p>Date: <span class="anchor">{_anchor("date", s["routing_order"])}</span></p></div>'
        for s in signers)
    term_block = ""
    if boarding:
        term_block = "<p>" + "<br/>".join(html.escape(line) for line in terms) + "</p>"
    horse_block = "".join(f"<p>{html.escape(fit(line))}</p>" for line in horse)
    content = (f'<html><body><h1>{html.escape(fit(title))}</h1>'
               f'<p class="ref">Agreement text version {html.escape(str(reference["version"]))} · '
               f'sha256 {html.escape(reference["sha256"])}</p>'
               f'<div class="text">{html.escape(fit(text))}</div>{term_block}{horse_block}{blocks}</body></html>')
    style = '''body { font-family: sans-serif; font-size: 10.5pt; line-height: 1.4; color: #182824; }
      h1 { font-size: 18pt; margin: 4pt 0 8pt; } .ref { font-size: 8pt; color: #555; }
      .text { white-space: pre-wrap; margin: 10pt 0 18pt; }
      .sign { border-top: .6pt solid #999; padding-top: 8pt; margin-top: 14pt; page-break-inside: avoid; }
      .anchor { color: #ffffff; font-size: 6pt; }'''
    if boarding:
        style += ".sign p { margin: 34pt 0; }"  # leave space for the completed signature and date
    story = pymupdf.Story(html=content, user_css=style)
    output = io.BytesIO()
    writer = pymupdf.DocumentWriter(output)
    page = pymupdf.paper_rect("letter")
    box = page + (_MARGIN, _MARGIN, -_MARGIN, -_MARGIN)
    pages = MAX_PAGES
    try:
        if cover:   # a page of its own, before the agreement; its line breaks kept, as the agreement text's are
            first, rest = cover[0], cover[1:]
            cover_html = (f'<html><body><h1>{html.escape(fit(first))}</h1>'
                          + "".join(f'<p style="white-space: pre-wrap">{html.escape(fit(line))}</p>'
                                    for line in rest) + "</body></html>")
            cover_story = pymupdf.Story(html=cover_html, user_css=style)
            while pages:
                pages -= 1
                device = writer.begin_page(page)
                more, _ = cover_story.place(box)
                cover_story.draw(device)
                writer.end_page()
                if not more:
                    break
        for _ in range(pages):
            device = writer.begin_page(page)
            more, _ = story.place(box)
            story.draw(device)
            writer.end_page()
            if not more:
                break
        else:
            raise SendRefused(409, "agreement_text_too_large", "This agreement text is too long to send.")
    finally:
        writer.close()
    pdf = output.getvalue()
    # Every envelope, the agreement's own text included.
    check_printed(pdf, signers=signers, cover=cover, sources=sources, style=style, horse=horse)
    return pdf


# ------------------------------------------------------------ DocuSign REST

def access_token(env: Mapping[str, str], timeout: int = 15) -> str:
    """A DocuSign access token for the API user, or DocuSignSignInFailed with
    a code that says why. The token and the key are never logged or returned
    anywhere else."""
    import requests
    from core.document_signing import (
        DOCUSIGN_JWT_GRANT_TYPE,
        build_docusign_jwt_assertion,
        docusign_auth_server,
        docusign_missing_required_env,
    )
    missing = docusign_missing_required_env(env)
    if missing:
        raise DocuSignSignInFailed("credentials_incomplete", missing=missing)
    try:
        assertion = build_docusign_jwt_assertion(env)
    except Exception:  # noqa: BLE001 - a malformed or unreadable key
        raise DocuSignSignInFailed("private_key_unreadable")
    try:
        response = requests.post(f"https://{docusign_auth_server(env)}/oauth/token", timeout=timeout,
                                 data={"grant_type": DOCUSIGN_JWT_GRANT_TYPE, "assertion": assertion})
    except Exception:  # noqa: BLE001
        raise DocuSignSignInFailed("docusign_unreachable")
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if response.status_code != 200 or not payload.get("access_token"):
        raise DocuSignSignInFailed(_safe_code(payload.get("error"), f"http_{response.status_code}"))
    return payload["access_token"]


# DocuSign's answer, grouped into what to do about it.
SIGN_IN_CATEGORIES = {
    "credentials_incomplete": "config_missing",
    "private_key_unreadable": "key_unparseable",
    "consent_required": "consent_required",
    "invalid_grant": "invalid_grant",
    "user_not_found": "user_or_account_mismatch",
    "account_not_found": "user_or_account_mismatch",
    "account_server_mismatch": "user_or_account_mismatch",
    "docusign_unreachable": "network",
    "userinfo_unavailable": "network",
    "docusign_host_refused": "base_url_refused",
}
SIGN_IN_CHECK_CACHE_SECONDS = 60
_sign_in_cache: Dict[str, Any] = {}


def _same_host(a: Any, b: Any) -> bool:
    from urllib.parse import urlparse
    try:
        return bool(a) and (urlparse(str(a)).hostname or "").lower() == (urlparse(str(b)).hostname or "").lower()
    except ValueError:
        return False


def _classified(code: str, missing: Optional[List[str]] = None) -> Dict[str, Any]:
    out: Dict[str, Any] = {"ok": False, "category": SIGN_IN_CATEGORIES.get(code, "other"), "docusign_error": code}
    if missing:
        out["missing"] = missing
    return out


def sign_in_check(env: Optional[Mapping[str, str]] = None, timeout: int = 15, *, now: Optional[float] = None) -> Dict[str, Any]:
    """Whether DocuSign accepts EquineSync's sign-in and the configured
    account belongs to the API user: {"ok": True, "category": "ok"} or
    {"ok": False, "category": ..., "docusign_error": code[, "missing": names]}.
    Sends nothing. The answer is kept for a minute, so repeated checks never
    eat into DocuSign's limit on sign-ins that real sends need."""
    import time
    import requests
    from core.document_signing import docusign_auth_server, docusign_base_url
    e = _env(env)
    stamp = time.monotonic() if now is None else now
    cached = _sign_in_cache.get("result")
    if cached is not None and stamp - _sign_in_cache.get("at", float("-inf")) < SIGN_IN_CHECK_CACHE_SECONDS:
        return {**cached, "cached": True}
    try:
        if not trusted_base(docusign_base_url(e)):   # every send would be refused: nothing is sent here either
            raise DocuSignSignInFailed("docusign_host_refused")
        token = access_token(e, timeout=timeout)
    except DocuSignSignInFailed as failure:
        result = _classified(failure.code, failure.missing)
    else:
        try:
            response = requests.get(f"https://{docusign_auth_server(e)}/oauth/userinfo", timeout=timeout,
                                    headers={"Authorization": f"Bearer {token}"})
            accounts = ((response.json() or {}).get("accounts") or []) if response.status_code == 200 else None
        except Exception:  # noqa: BLE001
            accounts = None
        account_id = str(e.get("DOCUSIGN_ACCOUNT_ID") or "").strip().lower()
        account = next((a for a in accounts or [] if str(a.get("account_id") or "").strip().lower() == account_id), None)
        if accounts is None:
            result = _classified("userinfo_unavailable")
        elif account is None:
            result = _classified("account_not_found")
        elif not _same_host(account.get("base_uri"), docusign_base_url(e)):
            # The right account on another DocuSign server: every real send would fail.
            result = _classified("account_server_mismatch")
        else:
            result = {"ok": True, "category": "ok"}
    _sign_in_cache.update(result=result, at=stamp)
    return {**result, "cached": False}


def trusted_base(base: Any) -> bool:
    """The bearer token goes only to DocuSign itself, over HTTPS (CodeRabbit on #1668). The host is the one urllib3
    (what requests connects with) reads, and a base with userinfo, a backslash or whitespace is refused outright:
    the standard library and urllib3 can read such a URL's host differently."""
    from urllib3.util import parse_url
    text = str(base or "")
    if any(c in text for c in "@\\ \t\r\n"):
        return False
    try:
        parsed, host = urlparse(text), (parse_url(text).host or "").lower()
    except Exception:  # noqa: BLE001 - unparseable is untrusted
        return False
    return (parsed.scheme == "https" and (parsed.hostname or "").lower() == host
            and (host == "docusign.net" or host.endswith(".docusign.net")))


def _session(env: Mapping[str, str]) -> Dict[str, str]:
    from core.document_signing import docusign_base_url
    base = docusign_base_url(env)
    if not trusted_base(base):
        # Checked before the sign-in, so neither it nor the token goes anywhere else (CodeRabbit on #1668).
        raise DocuSignSignInFailed("docusign_host_refused")
    token = access_token(env)
    return {"base": f"{base}/v2.1/accounts/{env['DOCUSIGN_ACCOUNT_ID'].strip()}", "auth": f"Bearer {token}"}


def find_envelopes(env: Mapping[str, str], *, request_id: str, since: datetime, timeout: int = 15,
                   undated_attempt_ids=(), require_request_echo=False) -> List[Dict[str, str]]:
    """Every envelope (not voided) an earlier attempt created for this request,
    oldest first, each with the attempt that created it. Raises RuntimeError
    when DocuSign cannot be asked."""
    import requests
    s = _session(env)
    response = requests.get(f"{s['base']}/envelopes", headers={"Authorization": s["auth"]}, timeout=timeout,
                            params={"from_date": since.strftime("%Y-%m-%dT%H:%M:%SZ"),
                                    "custom_field": f"{REQUEST_ID_FIELD}={request_id}", "include": "custom_fields"})
    if response.status_code != 200:
        raise RuntimeError("docusign_envelope_lookup_failed")
    try:
        payload = response.json()
    except ValueError:
        raise RuntimeError("docusign_envelope_lookup_failed") from None
    return _lookup_page(payload, request_id, undated_attempt_ids, require_request_echo=require_request_echo)


def _lookup_page(payload, request_id, undated_attempt_ids=(), *, require_request_echo=False):
    from core.document_workflows import PROVIDER_STATUS_TO_LOCAL_STATUS
    from core.signature_webhook_gate import envelope_status_time
    # An incomplete search cannot authorize a new send or choose the oldest
    # of several envelopes. Keep the journal for the next complete lookup.
    incomplete = RuntimeError("docusign_envelope_lookup_incomplete")
    if (not isinstance(payload, dict) or "errorCode" in payload
            or any(payload.get(key) not in ("", None) for key in ("nextUri", "previousUri"))):
        raise incomplete
    rows = payload.get("envelopes", [] if str(payload.get("totalSetSize")) == "0" else None)
    if not isinstance(rows, list):
        raise incomplete
    for field, expected in (("resultSetSize", len(rows)), ("totalSetSize", len(rows)), ("startPosition", 0)):
        if field in payload and str(payload[field]) != str(expected):
            raise incomplete
    if "endPosition" in payload:
        last = str(payload["endPosition"])
        if last != str(len(rows) - 1) and not (not rows and last == "0"):
            raise incomplete
    found = []
    seen = set()
    for row in rows:
        if not isinstance(row, dict):
            raise incomplete
        eid, status = row.get("envelopeId"), row.get("status")
        if (not isinstance(eid, str) or not eid or eid != eid.strip() or eid in seen
                or not isinstance(status, str) or not status or status != status.strip()):
            raise incomplete
        seen.add(eid)
        status = status.lower()
        if status != "deleted" and status not in PROVIDER_STATUS_TO_LOCAL_STATUS:
            raise incomplete
        custom = row.get("customFields", {})
        if not isinstance(custom, dict) or not isinstance(custom.get("textCustomFields", []), list):
            raise incomplete
        fields = {}
        for field in custom.get("textCustomFields", []):
            if not isinstance(field, dict) or not isinstance(field.get("name"), str) or not field["name"].strip():
                raise incomplete
            name = field["name"]
            if name.strip() in (REQUEST_ID_FIELD, ATTEMPT_ID_FIELD):
                value = field.get("value")
                if (name != name.strip() or name in fields or not isinstance(value, str)
                        or not value or value != value.strip()):
                    raise incomplete
                fields[name] = value
        terminal = status in {"voided", "deleted"}
        if REQUEST_ID_FIELD in fields or require_request_echo:
            if fields.get(REQUEST_ID_FIELD) != request_id:
                raise incomplete
        elif terminal:
            # On an undated filtered lookup only, a complete page can account
            # for an inactive row even when its request field isn't echoed.
            if "totalSetSize" not in payload:
                raise incomplete
            if ATTEMPT_ID_FIELD in fields and fields[ATTEMPT_ID_FIELD] not in undated_attempt_ids:
                raise incomplete
        elif len(rows) != 1 or fields.get(ATTEMPT_ID_FIELD) not in undated_attempt_ids:
            raise incomplete
        if terminal:
            continue
        found.append({"envelope_id": eid, "status": status, "attempt_id": fields.get(ATTEMPT_ID_FIELD),
                      "status_changed_at": envelope_status_time(row, status),
                      "created": row.get("createdDateTime") or ""})
    if len(found) > 1:
        from core.signature_webhook_gate import _instant
        if any(not isinstance(r["created"], str) or not _instant(r["created"]) for r in found):
            raise incomplete
        found.sort(key=lambda r: _instant(r["created"]))
    return found


def void_envelope(env: Mapping[str, str], envelope_id: str, *, reason: str, timeout: int = 15) -> str:
    """Void a sent envelope. Returns "voided", or "not_voidable" when DocuSign
    says it can no longer be voided (already completed, declined or voided).
    Raises RuntimeError when DocuSign cannot be asked."""
    import requests
    s = _session(env)
    try:
        response = requests.put(f"{s['base']}/envelopes/{envelope_id}", timeout=timeout,
                                json={"status": "voided", "voidedReason": reason[:200]},
                                headers={"Authorization": s["auth"], "Content-Type": "application/json"})
    except requests.RequestException:   # a dropped connection or a timeout: DocuSign could not be asked
        raise RuntimeError("docusign_void_failed") from None
    if response.status_code in (200, 201):
        return "voided"
    try:
        body = response.json()
    except ValueError:
        body = None
    # Read only from an object: any other answer carries no error code (CodeRabbit on #1999).
    code = str(body.get("errorCode") or "") if isinstance(body, dict) else ""
    # Final only when DocuSign says the envelope's state cannot be voided
    # (completed, declined, already voided). A token problem, a rate limit or
    # a timeout is retried.
    invalid_state = "INVALID_STATE" in code or "CANNOT_VOID" in code or code == "ENVELOPE_INVALID_STATUS"
    if response.status_code in (400, 409, 412) and invalid_state:
        return "not_voidable"
    if response.status_code == 404 or code == "ENVELOPE_DOES_NOT_EXIST":
        return "not_voidable"   # no such envelope: nothing left to void
    raise RuntimeError("docusign_void_failed")


ENVELOPE_MISSING = "missing"   # envelope_status: DocuSign has no such envelope


def envelope_status(env: Mapping[str, str], envelope_id: str, *, timeout: int = 15) -> str:
    """The envelope's status at DocuSign, in lower case (for example "voided" or "completed"), or ENVELOPE_MISSING when
    DocuSign answers 404: it has no such envelope (the lead's #1999 item 3). Raises RuntimeError when DocuSign cannot
    be asked or does not answer with one."""
    import requests
    s = _session(env)
    try:
        response = requests.get(f"{s['base']}/envelopes/{envelope_id}", headers={"Authorization": s["auth"]},
                                timeout=timeout)
    except requests.RequestException:
        raise RuntimeError("docusign_envelope_lookup_failed") from None
    if response.status_code == 404:
        return ENVELOPE_MISSING
    if response.status_code != 200:
        raise RuntimeError("docusign_envelope_lookup_failed")
    try:
        body = response.json()
    except ValueError:
        raise RuntimeError("docusign_envelope_lookup_failed") from None
    status = body.get("status") if isinstance(body, dict) else None   # only from an object (CodeRabbit on #1999)
    if not isinstance(status, str) or not status.strip():
        raise RuntimeError("docusign_envelope_lookup_failed")
    return status.strip().lower()


class EnvelopeRejected(RuntimeError):
    """DocuSign answered no (4xx): nothing was created, the attempt may be retried."""


def create_envelope(env: Mapping[str, str], body: Dict[str, Any], timeout: int = 30) -> Dict[str, str]:
    """Create and send the envelope. EnvelopeRejected when DocuSign refused it;
    any other failure leaves the outcome unknown (RuntimeError)."""
    import requests
    s = _session(env)
    response = requests.post(f"{s['base']}/envelopes", json=body, timeout=timeout,
                             headers={"Authorization": s["auth"], "Content-Type": "application/json"})
    try:
        payload = response.json()
    except ValueError:
        payload = {}
    if 400 <= response.status_code < 500:
        raise EnvelopeRejected(str(payload.get("errorCode") or "docusign_envelope_rejected"))
    if response.status_code not in (200, 201) or not payload.get("envelopeId"):
        raise RuntimeError("docusign_envelope_outcome_unknown")
    from core.signature_webhook_gate import envelope_status_time
    status = str(payload.get("status") or "").lower()
    return {"envelope_id": str(payload["envelopeId"]), "status": status,
            "status_changed_at": envelope_status_time(payload, status) if status else None}


def envelope_body(*, title: str, pdf: bytes, signers: List[Dict[str, Any]], request_id: str, attempt_id: str,
                  sandbox_inbox: Optional[str]) -> Dict[str, Any]:
    recipients = []
    for s in signers:
        order = s["routing_order"]
        recipients.append({
            "email": sandbox_inbox or s["email"], "name": s["name"],
            "recipientId": str(order), "routingOrder": str(order),
            "tabs": {"signHereTabs": [{"anchorString": _anchor("sig", order), "anchorUnits": "pixels", "anchorCaseSensitive": "true",
                                       "anchorXOffset": "0", "anchorYOffset": "0", "anchorIgnoreIfNotPresent": "false"}],
                     "dateSignedTabs": [{"anchorString": _anchor("date", order), "anchorUnits": "pixels", "anchorCaseSensitive": "true",
                                         "anchorXOffset": "0", "anchorYOffset": "0"}]},
        })
    subject = f"Please sign: {title}"
    if sandbox_inbox:
        subject = f"[Sandbox] {subject}"
    return {
        "emailSubject": subject[:100],
        "status": "sent",
        "documents": [{"documentBase64": base64.b64encode(pdf).decode("ascii"), "name": f"{title[:90]}.pdf",
                       "fileExtension": "pdf", "documentId": "1"}],
        "recipients": {"signers": recipients},
        "customFields": {"textCustomFields": [
            {"name": REQUEST_ID_FIELD, "value": request_id, "show": "false"},
            {"name": ATTEMPT_ID_FIELD, "value": attempt_id, "show": "false"},
        ]},
    }


# ------------------------------------------------------------------- send

def _prepare_envelope(doc, title, text_row, signers, send_mode, e, sandbox_inbox, attempt_id, horse_name=None):
    from core import agreement_texts as texts
    from core import boarding_agreement_terms as boarding

    term = doc.get("boarding_term")
    if term is not None and (not boarding.valid_term(term) or doc.get("document_type") != boarding.DOCUMENT_TYPE
                             or doc.get("minor_status") != "adult" or doc.get("guardian_envelope_of")
                             or [s["role"] for s in signers] != ["subject", "facility_countersigner"]):
        raise SendRefused(422, "invalid_boarding_offer", "This fixed boarding offer cannot be sent for signature.")
    amendment = doc.get("amendment")
    if isinstance(amendment, dict) and amendment.get("number") and not (
            isinstance(amendment.get("amends"), dict) and amendment.get("effects")):
        # Made before its cover page could be printed (the lead's review of #2009, point 6): nothing to print on it.
        raise SendRefused(409, "amendment_draft_outdated", "This change's draft was made before its cover page could "
                                                           "be printed. Void it and propose the change again.")
    reference = texts.reference(text_row)
    pdf = render_pdf(title=title, text=text_row["text"], reference=reference, signers=signers, boarding_term=term,
                     cover=amendment_cover(amendment), horse_name=horse_name)
    body = envelope_body(title=title, pdf=pdf, signers=signers, request_id=doc["id"], attempt_id=attempt_id,
                         sandbox_inbox=sandbox_inbox)
    contents = {"text": reference, "pdf_sha256": hashlib.sha256(pdf).hexdigest(),
                "signers": [{k: s[k] for k in ("role", "user_id", "routing_order")} for s in signers],
                "mode": send_mode, "account_id": (e.get("DOCUSIGN_ACCOUNT_ID") or "").strip() or None}
    if horse_name:
        contents["horse_name"] = horse_name   # the emergency veterinary care authorization's horse, as printed
    if term is not None:
        wording = " ".join((text_row["text"], *boarding.term_lines(term)))
        appearance = boarding.document_appearance(pdf, offered_wording=wording)
        recipients = [boarding.recipient_digest(r) for r in body["recipients"]["signers"]]
        if not appearance or None in recipients or len(set(recipients)) != 2:
            raise SendRefused(422, "boarding_proof_unavailable",
                              "The fixed term and both distinct signer positions must be identifiable before sending.")
        contents.update(boarding_term=term, attempt_id=attempt_id,
                        offer_labels=boarding.offer_labels(signers[0]["name"], signers[1]["name"]),
                        execution_proof={"appearance": appearance, "recipients": recipients})
        contents["offer_sha256"] = boarding.offer_digest(doc, contents)
    return contents, body


async def send(db, *, collection: str, doc: Dict[str, Any], title=None, text_row=None, signers=None,
               send_mode: str, extra_update: Dict[str, Any], prepare_boarding_issue=None, boarding_recovery_only=False,
               env: Optional[Mapping[str, str]] = None,
               new_envelope_refused: Optional["SendRefused"] = None,
               refused: Optional["SendRefused"] = None, fence=None,
               horse_name: Optional[str] = None) -> Dict[str, Any]:
    """Claim the request, find or create its one envelope, and record it.
    Returns the fields written. Raises SendRefused.

    An attempt whose outcome DocuSign did not confirm is kept in
    ``uncertain`` (with what it sent) until an envelope is found or the
    lookup shows there is none; claims never overwrite it. A later attempt
    looks up every envelope carrying the request id since the first
    uncertain attempt and adopts the oldest, recorded with what the attempt
    that created it sent.

    ``new_envelope_refused`` (FF-30-R001 PR A: the template isn't approved for issuing) lets an earlier attempt's
    envelope still be found and recorded, but creates none: when the lookup finds nothing, the request is put back as
    it was before this attempt (which made no provider POST) and the refusal is raised.

    A request this send refuses itself (``refused``, given by the caller, or raised while the envelope is prepared: a
    draft made before its cover page, text that won't print) is refused only once no earlier attempt's envelope is
    found (the lead's review of #2012, point 1): with an attempt in ``uncertain``, it is looked up first and recorded
    if found. When none is found, those attempts are settled as absent, as a refused or failed send settles them, so
    the request is never held by an attempt that can't be sent, recovered or voided.

    ``fence``, an async check of the caller's that raises SendRefused, runs once this attempt is written ahead and just
    before anything is posted (a guardian copy: its request must not have been voided meanwhile,
    guardian_envelopes.fan_out). When it refuses, this attempt, which posted nothing, is taken back.


    ``horse_name``: the horse an emergency veterinary care authorization is for, printed on its envelope; the caller
    reads it from the request (a guardian's copy names no horse of its own; core/emergency_vet_form.send_binding)."""
    import asyncio
    from core import agreement_text_receipts as receipts
    from core import boarding_agreement_terms as boarding
    from core.document_signing import DOCUSIGN_SANDBOX_SIGNER_EMAIL
    from core.document_workflows import provider_status_to_local_status
    from pymongo import ReturnDocument
    e = _env(env)
    sandbox_inbox = e.get(DOCUSIGN_SANDBOX_SIGNER_EMAIL, "").strip() if send_mode == MODE_SANDBOX else None
    if send_mode == MODE_SANDBOX and not sandbox_inbox:
        raise SendRefused(409, "sandbox_inbox_missing", "The sandbox signer inbox is not configured.")
    attempt_id = uuid.uuid4().hex
    contents = None
    if prepare_boarding_issue is None:
        if doc.get("boarding_term") is not None:
            raise SendRefused(422, "invalid_boarding_offer", "This boarding offer needs current signer checks.")
        if refused is None:
            try:
                contents, body = await asyncio.to_thread(_prepare_envelope, doc, title, text_row, signers,
                                                         send_mode, e, sandbox_inbox, attempt_id, horse_name)
            except SendRefused as refusal:
                refused = refusal
        if refused is not None and not (doc.get(SEND_FIELD) or {}).get("uncertain"):
            raise refused   # no earlier attempt to look for
    now = _now()
    claim = {"$set": {f"{SEND_FIELD}.state": CLAIMED, f"{SEND_FIELD}.attempt_id": attempt_id,
                      f"{SEND_FIELD}.claimed_at": now.isoformat()}, "$inc": {f"{SEND_FIELD}.attempts": 1}}
    attempt = {"attempt_id": attempt_id, "claimed_at": now.isoformat()}
    if contents is not None and new_envelope_refused is None:
        # Written ahead of the provider POST. An attempt that may only look (new envelopes refused) never posts, so it
        # leaves nothing here: only attempts that may have sent stay on record for a later lookup.
        claim["$push"] = {f"{SEND_FIELD}.uncertain": {**attempt, "contents": contents}}
    # A voided request is never claimed: a draft voided where it was made (an amendment's, FF-30-R009) has no envelope
    # id, so the envelope id alone would not stop it.
    key = {"id": doc["id"], "barn_id": doc["barn_id"], "provider_envelope_id": None, "local_status": {"$ne": "voided"}}
    mine = {**key, f"{SEND_FIELD}.attempt_id": attempt_id}
    before = await db[collection].find_one_and_update(
        {**key, "$or": [{f"{SEND_FIELD}.state": {"$nin": [CLAIMED, SENT]}},
                        {f"{SEND_FIELD}.state": CLAIMED, f"{SEND_FIELD}.claimed_at": {"$lt": (now - CLAIM_STALE_AFTER).isoformat()}}]},
        claim,
        projection={"_id": 0, SEND_FIELD: 1}, return_document=ReturnDocument.BEFORE)
    if before is None:
        current = await db[collection].find_one({"id": doc["id"], "barn_id": doc["barn_id"]},
                                                {"_id": 0, SEND_FIELD: 1, "provider_envelope_id": 1, "local_status": 1})
        if (current or {}).get("provider_envelope_id") or ((current or {}).get(SEND_FIELD) or {}).get("state") == SENT:
            raise SendRefused(409, "already_sent", "This agreement has already been sent for signature.")
        if (current or {}).get("local_status") == "voided":
            raise SendRefused(409, "request_voided", "This agreement was voided, so it can't be sent.")
        raise SendRefused(409, "send_in_progress", "This agreement is being sent. Check again in a few minutes.")
    earlier_send = before.get(SEND_FIELD) or {}
    uncertain = list(earlier_send.get("uncertain") or [])     # earlier attempts only (BEFORE this claim)

    found, sent_contents, extra = None, contents, []
    if uncertain:
        if prepare_boarding_issue and any(
                (u.get("contents") or {}).get("account_id") != (e.get("DOCUSIGN_ACCOUNT_ID") or "").strip()
                or (u.get("contents") or {}).get("mode") != send_mode for u in uncertain):
            await db[collection].update_one(mine, {"$set": {f"{SEND_FIELD}.state": "unresolved"}})
            raise SendRefused(409, "boarding_attempt_account_changed",
                              "The earlier boarding envelope must be checked in its original account.")
        in_use = (e.get("DOCUSIGN_ACCOUNT_ID") or "").strip()
        if any(str((u.get("contents") or {}).get("account_id") or "").strip() not in ("", in_use) for u in uncertain):
            # An attempt tried from another account can be checked only there (the lead on #2079, 7794555008): the
            # account in use has no such envelope, so its lookup would come back empty, and this send would make a
            # second envelope or settle that attempt as absent. Nothing is posted, the earlier attempts stay recorded,
            # and this attempt's own write-ahead entry is taken back. An attempt with no account on record is looked
            # up as before.
            await db[collection].update_one(mine, {"$set": {f"{SEND_FIELD}.state": "unresolved"},
                                                   "$pull": {f"{SEND_FIELD}.uncertain": {"attempt_id": attempt_id}}})
            raise SendRefused(409, "earlier_attempt_other_account", EARLIER_ATTEMPT_OTHER_ACCOUNT)
        since = min(datetime.fromisoformat(u["claimed_at"]) for u in uncertain) - timedelta(days=1)
        account = (e.get("DOCUSIGN_ACCOUNT_ID") or "").strip()
        undated_attempt_ids = {u["attempt_id"] for u in uncertain if u.get("attempt_id") and account
                               and prepare_boarding_issue is None and (u.get("contents") or {}).get("account_id") == account
                               and u["contents"].get("mode") == send_mode and not u["contents"].get("boarding_term")}
        by_attempt = {u["attempt_id"]: u.get("contents") for u in uncertain if u.get("attempt_id")}
        try:
            envelopes_found = await asyncio.to_thread(find_envelopes, e, request_id=doc["id"], since=since,
                                                      undated_attempt_ids=undated_attempt_ids,
                                                      require_request_echo=not bool(undated_attempt_ids))
            if prepare_boarding_issue:
                for envelope in envelopes_found:
                    original_id = envelope.get("attempt_id")
                    original = by_attempt.get(original_id)
                    if (not original or original.get("attempt_id") != original_id
                            or not boarding.valid_term(original.get("boarding_term"))
                            or original.get("offer_sha256") != boarding.offer_digest(doc, original)):
                        raise RuntimeError("docusign_envelope_lookup_incomplete")
        except DocuSignSignInFailed as failure:
            await db[collection].update_one(mine, {"$set": {f"{SEND_FIELD}.state": "unresolved"}})
            raise _sign_in_refusal(failure, recovering_boarding=prepare_boarding_issue is not None)
        except Exception:  # noqa: BLE001 - without an answer, creating could make a second envelope
            # Release at once (the uncertain attempts stay recorded), so the next try looks again.
            await db[collection].update_one(mine, {"$set": {f"{SEND_FIELD}.state": "unresolved"}})
            message = ("DocuSign could not confirm the earlier send. Try again later." if prepare_boarding_issue else
                       "DocuSign could not be checked for an earlier attempt. Nothing was sent; try again later.")
            raise SendRefused(502, "docusign_unreachable", message)
        if envelopes_found:
            found, extra = envelopes_found[0], [r["envelope_id"] for r in envelopes_found[1:]]
            sent_contents = by_attempt.get(found.get("attempt_id")) or {
                "text": None, "pdf_sha256": None, "signers": None, "mode": None,
                # Found in this account, so it is in this account.
                "account_id": (e.get("DOCUSIGN_ACCOUNT_ID") or "").strip() or None}
    if found is None:
        if boarding_recovery_only:
            # Check ends here. Keep the original attempts for another lookup
            # when the manager next confirms a plan.
            released = await db[collection].update_one(mine, {
                "$unset": {f"{SEND_FIELD}.state": "", f"{SEND_FIELD}.claimed_at": "", f"{SEND_FIELD}.attempt_id": ""}})
            if not released.matched_count:
                raise SendRefused(409, "send_superseded", "Another attempt is checking this boarding agreement.")
            raise SendRefused(409, "boarding_reconfirm_required", "No recoverable envelope was found.")
        if refused is not None or new_envelope_refused is not None:
            # This attempt wrote nothing ahead (no entry in ``uncertain``), so only its claim is put back.
            put_back = {"$inc": {f"{SEND_FIELD}.attempts": -1}}
            kept = {f"{SEND_FIELD}.{k}": earlier_send[k] for k in ("state", "claimed_at", "attempt_id") if k in earlier_send}
            gone = {f"{SEND_FIELD}.{k}": "" for k in ("state", "claimed_at", "attempt_id") if k not in earlier_send}
            if refused is not None:
                # Earlier uncertain attempts were looked up and are absent, so they are settled: nothing holds the
                # request now (an amendment's draft can be voided, core/agreement_amendments.void_draft).
                kept[f"{SEND_FIELD}.uncertain"] = []
            if kept:
                put_back["$set"] = kept
            if gone:
                put_back["$unset"] = gone
            await db[collection].update_one(mine, put_back)
            raise refused if refused is not None else new_envelope_refused
        if prepare_boarding_issue is not None:
            # Lookup was empty. Only now read current eligibility and wording.
            # A claim with no journal entry has made no provider POST.
            try:
                if not boarding.enabled():
                    raise SendRefused(409, "boarding_offers_paused", "New fixed-term boarding offers are paused.")
                title, text_row, signers = await prepare_boarding_issue()
                sent_contents, body = await asyncio.to_thread(_prepare_envelope, doc, title, text_row, signers,
                                                             send_mode, e, sandbox_inbox, attempt_id)
            except Exception:
                await db[collection].update_one(mine, {"$set": {f"{SEND_FIELD}.state": FAILED}})
                raise
            recorded = await db[collection].update_one(
                mine, {"$push": {f"{SEND_FIELD}.uncertain": {**attempt, "contents": sent_contents}}})
            if not recorded.matched_count:
                raise SendRefused(409, "send_superseded", "Another attempt is checking this boarding agreement.")
        if fence is not None:
            try:
                await fence()
            except SendRefused as stop:
                put_back = {"$inc": {f"{SEND_FIELD}.attempts": -1},
                            "$pull": {f"{SEND_FIELD}.uncertain": {"attempt_id": attempt_id}}}
                claim_keys = ("state", "claimed_at", "attempt_id")
                kept = {f"{SEND_FIELD}.{k}": earlier_send[k] for k in claim_keys if k in earlier_send}
                gone = {f"{SEND_FIELD}.{k}": "" for k in claim_keys if k not in earlier_send}
                if kept:
                    put_back["$set"] = kept
                if gone:
                    put_back["$unset"] = gone
                # A failure to take it back is logged, never the answer: the refusal stands, and the attempt stays on
                # record, claimed, so a send once the claim is stale looks it up (CodeRabbit 4986753188 on #2117).
                from pymongo.errors import PyMongoError
                try:
                    await db[collection].update_one(mine, put_back)
                except PyMongoError as error:
                    logging.getLogger(__name__).warning(
                        "request %s: attempt %s, refused before it was posted, wasn't taken back (%s); a later send "
                        "looks it up", doc["id"], attempt_id, type(error).__name__)
                raise stop
        try:
            created = await asyncio.to_thread(create_envelope, e, body)
        except DocuSignSignInFailed as failure:
            # No token, so no envelope can exist for this attempt; earlier
            # uncertain ones were looked up and are absent too.
            await db[collection].update_one(mine, {"$set": {f"{SEND_FIELD}.state": FAILED,
                                                            f"{SEND_FIELD}.failed_at": _now().isoformat(),
                                                            f"{SEND_FIELD}.uncertain": []}})
            raise _sign_in_refusal(failure)
        except EnvelopeRejected:
            # DocuSign said no, so nothing exists for this attempt; earlier
            # uncertain ones were looked up and are absent too.
            await db[collection].update_one(mine, {"$set": {f"{SEND_FIELD}.state": FAILED,
                                                            f"{SEND_FIELD}.failed_at": _now().isoformat(),
                                                            f"{SEND_FIELD}.uncertain": []}})
            raise SendRefused(502, "docusign_rejected", "DocuSign refused the envelope. Nothing was sent.")
        except Exception:  # noqa: BLE001 - already uncertain (write-ahead), so the next attempt looks first
            raise SendRefused(502, "docusign_outcome_unknown",
                              "DocuSign did not confirm the send. Try again in ten minutes to check for the earlier envelope.")
        found = {**created, "attempt_id": attempt_id}
    stamp = _now().isoformat()
    dated_boarding = prepare_boarding_issue is not None
    provider_status = found["status"] or "sent"
    local_status = provider_status_to_local_status(provider_status)
    text_ref = sent_contents.get("text")
    update = {
        "provider_envelope_id": found["envelope_id"], "provider_status": provider_status,
        "status": local_status, "local_status": local_status, "updated_at": stamp,
        f"{SEND_FIELD}.state": SENT, f"{SEND_FIELD}.sent_at": stamp, f"{SEND_FIELD}.uncertain": [],
        f"{SEND_FIELD}.sent": sent_contents, f"{SEND_FIELD}.adopted_earlier_envelope": found.get("attempt_id") != attempt_id,
        receipts.ENVELOPE_FIELD: ({"state": receipts.RECORDED, **text_ref, "provider_template_id": None, "recorded_at": stamp,
                                   "rendered_pdf_sha256": sent_contents.get("pdf_sha256")}
                                  if text_ref else {"state": receipts.LOOKUP_FAILED, "provider_template_id": None,
                                                    "recorded_at": stamp}),
        **extra_update,
    }
    if local_status == "provider_attention":
        update["provider_attention"] = True
    if not dated_boarding and doc.get("guardian_envelope_of") and found.get("attempt_id") != attempt_id:
        # A guardian's copy found at DocuSign keeps DocuSign's time for its status, as a webhook would record it: the
        # copies are settled by when each completed, and a found one has no other (CodeRabbit 4986753196 on #2117).
        # With no valid time from DocuSign, settlement falls back to when it was recorded, as before.
        from core import signature_webhook_gate as gate
        changed = found.get("status_changed_at")
        if isinstance(changed, str) and gate._instant(changed):
            update.update(provider_status_changed_at=changed.strip(),
                          provider_status_changed_basis=gate.CHANGED_AT_BASIS)
    recover_completion = dated_boarding and local_status in {"draft", "sent", "viewed", "completed"}
    observed = None
    if recover_completion:
        from core import comms_features, signature_webhook_gate as gate
        from pymongo.errors import PyMongoError

        gated = comms_features.enabled(comms_features.SIGNATURE_WEBHOOK_GATE, env)
        changed = found.get("status_changed_at")
        update.update(provider_status_changed_at=changed, provider_status_changed_basis=gate.CHANGED_AT_BASIS if changed else None)
        # An ID-only acknowledgement has no positive progress observation.
        # Keep an affirmative answer with its original attachment, even if
        # Connect has already observed completion on the same envelope.
        update[receipts.FIRST_PROGRESS] = {}
        if found["status"] and local_status in receipts.PROGRESS_STATUSES:
            update[receipts.FIRST_PROGRESS][local_status] = {"at": stamp, "changed_at": changed}
            if receipts.enabled():
                update[f"{receipts.RECEIPTS_FIELD}.{local_status}"] = receipts.boarding_receipt(update, stamp, changed)
                update[f"{receipts.RECEIPT_ENVELOPES}.{local_status}"] = found["envelope_id"]
        completed_at = changed if local_status == "completed" else None
        try:
            observed = await gate.observed_completion(db, found["envelope_id"], sent_contents["account_id"],
                                                      lookup_completed_at=completed_at)
        except PyMongoError:
            logging.getLogger(__name__).warning("Boarding completion check deferred until envelope attachment")
        if gated:
            update[ATTACHMENT_CHECKED] = bool(observed)
        if observed:
            update.update(observed)
        elif local_status == "completed" and update[f"{SEND_FIELD}.adopted_earlier_envelope"]:
            update["provider_completion_evidence"] = "provider_lookup_only"
    write = {"$set": update}
    if dated_boarding and update["local_status"] == "completed":
        from core.docusign_signed_copies import recovered_completion_update
        write = recovered_completion_update(update, found["envelope_id"], stamp, env=env)
    result = await db[collection].update_one(mine, write)
    if result.matched_count != 1:
        if found.get("attempt_id") == attempt_id:
            # This attempt's envelope exists but another attempt recorded first: keep it visible.
            await db[collection].update_one(
                {"id": doc["id"], "barn_id": doc["barn_id"], "provider_envelope_id": {"$ne": found["envelope_id"]}},
                {"$addToSet": {f"{SEND_FIELD}.extra_envelope_ids": found["envelope_id"]}})
        raise SendRefused(409, "send_superseded", "Another attempt recorded this agreement's envelope first.")
    # More than one envelope carries this request (attempts overlapped): the
    # oldest is recorded and staff see the others to void them. Edited in
    # place, never rewritten, so a late attempt's own addition is not lost,
    # and the recorded envelope is pulled last so it is never listed.
    here = {"id": doc["id"], "barn_id": doc["barn_id"]}
    others = [e for e in extra if e != found["envelope_id"]]
    if others:
        await db[collection].update_one(here, {"$addToSet": {f"{SEND_FIELD}.extra_envelope_ids": {"$each": others}}})
    await db[collection].update_one(here, {"$pull": {f"{SEND_FIELD}.extra_envelope_ids": found["envelope_id"]}})
    if recover_completion and not observed:
        # Cover an event quarantined between the first read and attachment.
        # The webhook also rechecks attachment after its quarantine write.
        try:
            observed = await gate.observed_completion(db, found["envelope_id"], sent_contents["account_id"],
                                                      lookup_completed_at=completed_at)
            binding = {**here, "provider_envelope_id": found["envelope_id"],
                       f"{SEND_FIELD}.sent.account_id": sent_contents["account_id"],
                       f"{SEND_FIELD}.sent.attempt_id": sent_contents["attempt_id"],
                       "local_status": {"$in": ["draft", "sent", "viewed", "completed"]},
                       "provider_completion_evidence": update.get("provider_completion_evidence")}
            if observed:
                from core.docusign_signed_copies import recovered_completion_update
                await db[collection].update_one(binding, recovered_completion_update(
                    {**observed, ATTACHMENT_CHECKED: True}, found["envelope_id"], stamp, env=env))
            elif gated:
                await db[collection].update_one(binding, {"$set": {ATTACHMENT_CHECKED: True}})
        except PyMongoError:
            logging.getLogger(__name__).warning("Boarding completion check deferred after envelope attachment")
    recorded = await db[collection].find_one({**here, "provider_envelope_id": found["envelope_id"]}, {"_id": 0})
    receipt_status = recorded["local_status"] if dated_boarding else local_status
    await receipts.record_receipt(db, collection, recorded, local_status=receipt_status, now=stamp)
    return update
