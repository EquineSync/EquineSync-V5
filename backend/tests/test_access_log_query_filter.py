"""The uvicorn access line keeps method, path and status, never the query string
(lead, 9 Nov 2026): a query can carry an assist search for an email or name, or
a reason sent by an older client. The service starts as ``uvicorn server:app``,
whose access logger is configured before the app is imported, so the filter is
installed on that logger by ``configure_logging()`` at import."""
from __future__ import annotations

import io
import logging
import sys
from pathlib import Path

import pytest

_BACKEND = Path(__file__).resolve().parents[1]
if str(_BACKEND) not in sys.path:
    sys.path.insert(0, str(_BACKEND))

from core import logging_config  # noqa: E402

ACCESS_FORMAT = '%s - "%s %s HTTP/%s" %d'  # uvicorn 0.25 h11_impl / httptools_impl


@pytest.fixture
def access_logger():
    logger = logging.getLogger(logging_config.ACCESS_LOGGER)
    saved = (list(logger.filters), list(logger.handlers), logger.propagate, logger.level)
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(logging.Formatter("%(message)s"))
    logger.filters.clear()
    logger.handlers[:] = [handler]
    logger.propagate = False
    logger.setLevel(logging.INFO)
    logging_config.install_access_log_filter()
    yield logger, stream
    logger.filters[:], logger.handlers[:], logger.propagate, _ = saved[0], saved[1], saved[2], None
    logger.setLevel(saved[3])


def test_a_query_string_never_reaches_the_access_line(access_logger):
    logger, stream = access_logger
    logger.info(ACCESS_FORMAT, "10.0.0.1:5000", "GET",
                "/api/admin/portal/assist/search?q=zoe%40example.com", "1.1", 200)
    line = stream.getvalue().strip()
    assert line == '10.0.0.1:5000 - "GET /api/admin/portal/assist/search HTTP/1.1" 200'
    assert "zoe" not in line and "?" not in line


def test_a_line_without_a_query_is_unchanged(access_logger):
    logger, stream = access_logger
    logger.info(ACCESS_FORMAT, "10.0.0.1:5000", "POST", "/api/horses", "1.1", 201)
    assert stream.getvalue().strip() == '10.0.0.1:5000 - "POST /api/horses HTTP/1.1" 201'


def test_other_shapes_pass_through(access_logger):
    logger, stream = access_logger
    logger.info("plain message ?with a question mark")
    logger.info("%s and %s", "a?b", "c")
    assert stream.getvalue().splitlines() == ["plain message ?with a question mark", "a?b and c"]


def test_configure_logging_installs_it_once_on_the_uvicorn_access_logger(monkeypatch):
    logger = logging.getLogger(logging_config.ACCESS_LOGGER)
    saved_filters, root = list(logger.filters), logging.getLogger()
    saved_root = (list(root.handlers), root.level)
    try:
        logger.filters.clear()
        logging_config.configure_logging()
        logging_config.configure_logging()
        assert sum(isinstance(f, logging_config.AccessLogQueryFilter) for f in logger.filters) == 1
    finally:
        logger.filters[:] = saved_filters
        root.handlers[:], _ = saved_root[0], None
        root.setLevel(saved_root[1])


def test_the_app_wires_logging_at_import():
    server = (_BACKEND / "server.py").read_text(encoding="utf-8")
    assert "from core.logging_config import configure_logging" in server
    assert "\nconfigure_logging()\n" in server
