"""pytest plugin for the fault-kits workflow, loaded with ``-p fault_kit_probe`` by .github/scripts/fault_kits.py.

For every phase of a test that raises, it records the exception's type, the innermost frame of the
repository it passed through, the innermost app frame (a repository frame that is not test code) and the
named test's own last line on the way, so the kit can tell the named test's own assert failing (F13) from an
error that escaped from the app with no assert of the test's own failing (FQ3), and can say what a reviewer
needs for a row that needs a ruling. It only reads: it changes no
outcome, and a problem inside it is recorded, never raised. The records go to FAULT_KIT_PROBE_OUT as JSON.
"""
import json
import os
from pathlib import Path

import pytest

_OUT = os.environ.get("FAULT_KIT_PROBE_OUT")
_RECORDS = []
# An import, syntax or name error is never a catch (ModuleNotFoundError, IndentationError, TabError and
# UnboundLocalError are subclasses of these). Every NameError is never a catch, wherever it is raised, not only at
# import: a fault that ends in one broke a name, not a behaviour, so a test tripping on it shows only that the line
# runs. Such a fault needs rewriting as a change in behaviour. fault_kits.py reads Jest's ReferenceError the same way.
_NEVER = {"ImportError", "SyntaxError", "NameError"}


def _frame(entry, root):
    """(path shown relative to the repository or None, absolute path, 1-based line) of a traceback entry."""
    path = Path(str(entry.path))
    try:
        absolute = path.resolve()
        shown = absolute.relative_to(root).as_posix()
    except (OSError, ValueError):
        absolute, shown = path, None
    if shown is not None and ({"site-packages", "dist-packages"} & set(absolute.parts)):
        shown = None
    return shown, absolute, entry.lineno + 1


def _test_code(shown):
    """A file of test code: under a tests folder, or a test_*.py or conftest.py file."""
    parts = shown.split("/")
    return "tests" in parts[:-1] or parts[-1].startswith("test_") or parts[-1] == "conftest.py"


@pytest.hookimpl(tryfirst=True)
def pytest_runtest_makereport(item, call):
    if not _OUT or call.excinfo is None:
        return None
    try:
        root = Path(str(item.config.rootpath)).resolve()
        own_file = Path(str(item.path)).resolve()
        value = call.excinfo.value
        names = [klass.__name__ for klass in type(value).__mro__]
        raised_at, repo_frame, test_line, app_frame = "", None, "", ""
        for entry in call.excinfo.traceback:
            shown, absolute, line = _frame(entry, root)
            raised_at = "%s:%d" % (shown or absolute.name, line)
            if shown is not None:
                repo_frame = (shown, line, absolute == own_file)
                if absolute == own_file:
                    test_line = "%s:%d" % (shown, line)
                elif not _test_code(shown):
                    app_frame = "%s:%d" % (shown, line)
        assertion = isinstance(value, (AssertionError, pytest.fail.Exception))
        message = (str(value).strip().splitlines() or [""])[0]
        _RECORDS.append({
            "nodeid": item.nodeid,
            "when": call.when,
            "type": "%s.%s" % (type(value).__module__, type(value).__qualname__),
            "assertion": assertion,
            "never": bool(_NEVER & set(names)),
            "never_kind": next((k for k in ("NameError", "ImportError", "SyntaxError") if k in names), ""),
            "refusal": "HTTPException" in names,
            "skip": isinstance(value, pytest.skip.Exception),
            "raised_at": raised_at,
            "repo_frame": "%s:%d" % repo_frame[:2] if repo_frame else "",
            "in_own_file": bool(repo_frame and repo_frame[2]),
            "test_line": test_line,
            "app_frame": app_frame,
            "in_test_code": bool(repo_frame and _test_code(repo_frame[0])),
            "own_assert": bool(assertion and repo_frame and repo_frame[2]),
            "message": message[:300],
        })
    except Exception as exc:  # noqa: BLE001 - the probe must never change a test's outcome
        _RECORDS.append({"nodeid": getattr(item, "nodeid", ""), "when": getattr(call, "when", ""),
                         "probe_error": repr(exc)[:300]})
    return None


def pytest_sessionfinish(session, exitstatus):
    if _OUT:
        Path(_OUT).write_text(json.dumps(_RECORDS, indent=1), encoding="utf-8")
