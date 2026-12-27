"""Deploy-workflow decisions (FF-44-R001 / FF-44-R005), used by both jobs in
``.github/workflows/deploy.yml``. Pure: it reads JSON on stdin and the
environment, prints a result, and makes no network calls (the workflow's
``curl`` steps do those, so a lost dispatch acknowledgement is still never
re-sent). Commit checks use ``EXPECTED_DEPLOY_SHA`` when supplied, and
``GITHUB_SHA`` otherwise.

``select-deploy``
    stdin: Render's deploy list for the service. Prints the id of the newest
    deploy of the expected commit created at or after ``DEPLOY_STARTED_AT`` (less a
    small clock allowance), or exits 1. Used when Render's reply to the POST
    carries no id: on 31 Oct 2026 a dispatch landed 11 s after another deploy
    of the same commit, Render queued it and replied without an id, and the
    workflow failed although the deploy later built (run 41157992955).

``check-commit``
    stdin: a ``/api/health/ready`` body. Requires its ``release.commit``
    (FF-44-R001, from ``RENDER_GIT_COMMIT``) to equal the expected commit. The
    health step already insists the answer comes from a process started after
    the deploy; this adds that the process runs the commit this workflow
    shipped.

``check-frontend``
    stdin: www's ``/version.json`` (frontend/scripts/write-version.js). Exit 0
    when it serves the expected commit; 1 when not yet (no version.json, which the
    single-page app answers with index.html, or another commit) so the
    workflow keeps waiting for Vercel; 3 when the build says it came from a
    branch other than ``release/production`` (30-31 Oct 2026: Vercel's
    production branch was ``main``), which no amount of waiting fixes.

``check-rollback-frontend``
    Requires the paired frontend commit in ``EXPECTED_DEPLOY_SHA``, the
    release/production ref and production Vercel environment in the site's version file.

``check-rollback-features``
    Checks the named TRAINING_FEATURES setting returned by Render and stops
    if it cannot verify that group lessons are disabled.
"""
from __future__ import annotations

import json
import os
import re
import sys
from datetime import datetime, timedelta, timezone
from typing import Any, Dict, List, Mapping, Optional

CLOCK_ALLOWANCE = timedelta(seconds=5)   # runner and Render clocks
_SHA = re.compile(r"[0-9a-f]{40}")


def _parse_time(value: Any) -> Optional[datetime]:
    if not isinstance(value, str) or not value:
        return None
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError:
        return None
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=timezone.utc)


def _deploy(item: Any) -> Dict[str, Any]:
    """Render list items are {"deploy": {...}, "cursor": ...}; tolerate bare deploys."""
    if isinstance(item, dict) and isinstance(item.get("deploy"), dict):
        return item["deploy"]
    return item if isinstance(item, dict) else {}


def select_deploy(deploys: Any, sha: str, started_at: datetime) -> Optional[str]:
    """The newest deploy of ``sha`` created at or after ``started_at`` (less the allowance)."""
    earliest = started_at - CLOCK_ALLOWANCE
    matches = []
    for item in deploys if isinstance(deploys, list) else []:
        deploy = _deploy(item)
        commit = deploy.get("commit") if isinstance(deploy.get("commit"), dict) else {}
        created = _parse_time(deploy.get("createdAt"))
        if isinstance(deploy.get("id"), str) and deploy["id"] and commit.get("id") == sha \
                and created is not None and created >= earliest:
            matches.append((created, deploy["id"]))
    return max(matches)[1] if matches else None


def check_commit(ready: Any, sha: str) -> str:
    """A message when the release commit is ``sha``; SystemExit otherwise."""
    release = ready.get("release") if isinstance(ready, dict) else None
    commit = release.get("commit") if isinstance(release, dict) else None
    if not isinstance(commit, str) or not _SHA.fullmatch(commit):
        raise SystemExit("Readiness reports no recognisable release.commit; cannot prove what is running.")
    if commit != sha.lower():
        raise SystemExit(f"The new instance runs {commit}, not {sha.lower()}.")
    return f"release.commit matches {commit}."


FRONTEND_REF = "release/production"
NOT_YET, WRONG_BRANCH = 1, 3   # not 2: Python itself exits 2 on its own errors


def check_frontend(version: Any, sha: str, *, require_production: bool = False) -> tuple:
    """(exit code, message) for what www serves."""
    if not isinstance(version, dict):
        return NOT_YET, "www publishes no version.json yet (or it is not JSON)."
    ref = version.get("ref")
    if isinstance(ref, str) and ref and ref != FRONTEND_REF:
        return WRONG_BRANCH, f"www's build came from {ref}, not {FRONTEND_REF}: check Vercel's production branch."
    if require_production and (ref != FRONTEND_REF or version.get("vercel_env") != "production"):
        return NOT_YET, "Cannot verify the production environment and release branch of the rollback frontend."
    commit = version.get("commit")
    if isinstance(commit, str) and commit.lower() == sha:
        return 0, f"www serves {sha}."
    shown = commit if isinstance(commit, str) and _SHA.fullmatch(commit) else "an unknown commit"
    return NOT_YET, f"www still serves {shown}, not {sha}."


def _stdin_json(stdin) -> Any:
    try:
        return json.loads(stdin.read())
    except ValueError:
        return None


def main(argv: Optional[List[str]] = None, env: Optional[Mapping[str, str]] = None, stdin=None) -> int:
    argv = sys.argv[1:] if argv is None else argv
    env = os.environ if env is None else env
    stdin = sys.stdin if stdin is None else stdin
    if argv == ["check-rollback-features"]:
        setting = _stdin_json(stdin)
        if (not isinstance(setting, dict) or setting.get("key") != "TRAINING_FEATURES"
                or not isinstance(setting.get("value"), str)):
            raise SystemExit("Cannot verify TRAINING_FEATURES for rollback.")
        if "group_lessons" in {part.strip().lower() for part in setting["value"].split(",")}:
            raise SystemExit("Group lessons must be off before rollback.")
        print("Group lessons are off.")
        return 0
    rollback_frontend = argv == ["check-rollback-frontend"]
    sha_key = "EXPECTED_DEPLOY_SHA" if rollback_frontend or "EXPECTED_DEPLOY_SHA" in env else "GITHUB_SHA"
    raw_sha = env.get(sha_key)
    if not isinstance(raw_sha, str) or not _SHA.fullmatch(raw_sha.lower()):
        raise SystemExit(f"{sha_key} must be a full commit hash.")
    sha = raw_sha.lower()
    if argv == ["select-deploy"]:
        started_at = _parse_time(env.get("DEPLOY_STARTED_AT"))
        if started_at is None:
            raise SystemExit("DEPLOY_STARTED_AT must be a UTC timestamp like 2026-10-31T02:00:50Z.")
        deploy_id = select_deploy(_stdin_json(stdin), sha, started_at)
        if not deploy_id:
            print(f"No deploy of {sha} created after {env['DEPLOY_STARTED_AT']} is listed yet.", file=sys.stderr)
            return 1
        print(deploy_id)
        return 0
    if argv == ["check-commit"]:
        ready = _stdin_json(stdin)
        if ready is None:
            raise SystemExit("The readiness body is not JSON; cannot check the release commit.")
        print(check_commit(ready, sha))
        return 0
    if argv == ["check-frontend"] or rollback_frontend:
        code, message = check_frontend(_stdin_json(stdin), sha, require_production=rollback_frontend)
        print(message, file=sys.stdout if code == 0 else sys.stderr)
        return code
    raise SystemExit("usage: render_deploy.py select-deploy | check-commit | check-frontend | "
                     "check-rollback-frontend | check-rollback-features")


if __name__ == "__main__":
    sys.exit(main())
