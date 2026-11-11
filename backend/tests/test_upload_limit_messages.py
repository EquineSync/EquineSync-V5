"""FF-31-R012: an upload refusal says what is accepted, and the screens say it first.

The server's refusal names the accepted types and the limit in MB. The
frontend states the same before a file is chosen (frontend/src/lib/uploadLimits.js),
and that copy must stay in step with storage.ALLOWED_MIME / MAX_BYTES.
"""
from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi import HTTPException

import storage

ROOT = Path(__file__).resolve().parents[2]
LIMITS_JS = (ROOT / "frontend" / "src" / "lib" / "uploadLimits.js").read_text(encoding="utf-8")
SCREENS = ("frontend/src/components/HorseDocumentsSection.jsx",
           "frontend/src/features/dashboards/ServiceProviderDashboard.jsx",
           "frontend/src/components/LeaseeGrantsPanel.jsx")


def _refusal(kind, mime, size):
    with pytest.raises(HTTPException) as caught:
        storage.validate_upload(kind, mime, size)
    assert caught.value.status_code == 400
    return caught.value.detail


@pytest.mark.parametrize("kind,words,mb", [
    ("document", "PDF, JPEG or PNG", 20),
    ("horse_photo", "JPEG, PNG, WebP or HEIC", 8),
    ("owner_upload", "PDF, JPEG, PNG or WebP", 10),
    ("provider_logo", "JPEG, PNG or WebP", 2),
])
def test_a_refusal_names_the_accepted_types_and_the_limit_in_mb(kind, words, mb):
    assert _refusal(kind, "application/x-msdownload", 10) == f"This file type is not accepted here. Use a {words} file."
    over = storage.MAX_BYTES[kind] + 1
    assert _refusal(kind, sorted(storage.ALLOWED_MIME[kind])[0], over) == \
        f"This file is {mb + 0.1:g} MB; files here can be up to {mb} MB."
    assert _refusal(kind, sorted(storage.ALLOWED_MIME[kind])[0], 0) == "This file is empty. Choose the file again."
    storage.validate_upload(kind, sorted(storage.ALLOWED_MIME[kind])[0], storage.MAX_BYTES[kind])


def test_a_refusal_never_echoes_the_type_the_client_sent():
    assert "<script>" not in _refusal("document", "<script>", 10)


def test_the_frontend_copy_of_the_document_limits_matches_the_server():
    accept = re.search(r'accept:\s*"([^"]+)"', LIMITS_JS).group(1)
    types = re.search(r'types:\s*"([^"]+)"', LIMITS_JS).group(1)
    max_mb = int(re.search(r"maxMb:\s*(\d+)", LIMITS_JS).group(1))
    assert set(accept.split(",")) == storage.ALLOWED_MIME["document"]
    assert types == storage.allowed_types_label("document")
    assert max_mb == storage.max_megabytes("document")
    # The client's own refusal uses the server's words.
    assert "This file type is not accepted here. Use a ${DOCUMENT_UPLOAD.types} file." in LIMITS_JS
    assert "files here can be up to ${DOCUMENT_UPLOAD.maxMb} MB." in LIMITS_JS


@pytest.mark.parametrize("screen", SCREENS)
def test_each_document_screen_takes_its_limits_from_the_shared_copy(screen):
    src = (ROOT / screen).read_text(encoding="utf-8")
    assert 'accept="application/pdf' not in src
    assert "accept={DOCUMENT_UPLOAD.accept}" in src and "documentFileProblem(" in src and "documentUploadHint" in src
