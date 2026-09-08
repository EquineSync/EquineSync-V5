# Test-Only MongoDB Binary via GitHub Release Asset

Date: 2026-09-06

Status: `PROPOSED — NOT BUILT, NOT FETCHED, NOT HOSTED`

## Purpose

The backend test suite needs a real, reachable MongoDB to run its ~600
Mongo-dependent tests (see `_require_mongo` in `backend/tests/conftest.py`).
Real CI (`.github/workflows/ci.yml`) provisions this via a `mongo:7` GitHub
Actions service container. Some local/sandboxed dev environments do not have
that, and — critically for at least one such environment this was written
against — cannot reach MongoDB's own binary distribution host
(`fastdl.mongodb.org`) or Docker Hub's blob CDN
(`production.cloudfront.docker.com`) to fetch a database on demand.

That same environment **can** reach `github.com`, `objects.githubusercontent.com`,
and `codeload.github.com` — confirmed with real data transfer, not just a TLS
handshake (a 3.1MB tarball of this repo pulled successfully through
`codeload.github.com`). GitHub Release assets are served from
`objects.githubusercontent.com`. So: if a `mongod` binary matching a given
sandbox's OS/architecture is obtained once, by anyone with less-restricted
network access, and published as a release asset on a repo that sandbox can
already reach, every future session in that sandbox can fetch it with **zero
new network allowlist entries** — no `fastdl.mongodb.org` ask, no Docker Hub
CDN ask, no git-LFS bootstrap hook.

This document is the handoff for that one-time step. **Nothing has been
built, downloaded, or hosted as part of writing this.**

## ⚠️ Licensing — must be reviewed before hosting anything

MongoDB Community Server is distributed under the **Server Side Public
License (SSPL)**, not a permissive license like MIT/Apache. Whether
re-hosting a MongoDB Inc.-built binary as a release asset on this
(or any) repository is permitted under SSPL's terms — and what
conditions that redistribution would need to satisfy — has **not** been
assessed here. This document does not assert that it is or is not permitted.
**Do not publish a `mongod` binary anywhere until this has been reviewed**
(by counsel or whoever the founder designates), independent of whether the
technical approach below is otherwise sound. Building the binary locally for
personal/internal test use and NOT redistributing it is a materially
different question from hosting it as a downloadable release asset for other
sessions to fetch — this document is written for the latter, which is the
one the licensing review actually needs to cover.

## What to produce

**Build target:** the official MongoDB Community Server Linux build for
Ubuntu 24.04 (`noble`), x86_64. MongoDB Inc. does not ship a statically
linked `mongod` for Linux — every official Linux build is dynamically
linked against a specific distro's glibc/OpenSSL, which is exactly why
MongoDB publishes separate tarballs per distro rather than one universal
binary. The distro-matched tarball is normally published at:

```
https://www.mongodb.com/try/download/community
```

(pick "Linux", the Ubuntu 24.04 target, and the current stable major — 7.x
or 8.x at time of writing) or fetched directly via a URL of the shape:

```
https://fastdl.mongodb.org/linux/mongodb-linux-x86_64-ubuntu2404-<version>.tgz
```

**⚠️ Verify the exact filename/version at build time** — this was written
without the ability to reach that host and confirm the current naming, so
treat the path above as "the general shape," not a copy-pasteable URL.

**What to extract:** just the `mongod` binary from the tarball's `bin/`
directory. The fixture below only ever needs a single-node, no-auth,
no-replication `mongod` process — it doesn't need `mongos`, `mongosh` (or the
legacy `mongo` shell), or any of the separately-distributed
`mongodb-database-tools` (mongoimport/mongodump/mongorestore/etc. split out
of the core server package years ago and aren't needed here).

**Naming, for the fetch fixture to find it unambiguously:**

```
mongod-linux-x86_64-ubuntu2404-<version>
```

e.g. `mongod-linux-x86_64-ubuntu2404-7.0.14`. Include the version in the
filename (not just in the release tag) so a future bump doesn't collide
silently with a stale cached copy under the same name.

**Where to publish it:** as a release asset on this repository (or another
repository this session/sandbox already has read access to) — not as a
tracked file in the repository itself (binary bloat in git history), and not
via git-LFS (that needs the LFS client present and initialized *before*
checkout in every future fresh session, which is its own bootstrapping
problem this approach specifically avoids).

## What the fetch-at-session-start fixture would look like

A new pytest fixture, replacing (not supplementing) `_require_mongo`'s
*sandbox* skip branch for environments where this vendored binary is
available — CI keeps using its own real `mongo:7` service container
unchanged; this is sandbox-only infrastructure.

```python
import os
import stat
import subprocess
import tempfile
import time
import urllib.request

MONGOD_RELEASE_URL = (
    "https://github.com/<owner>/<repo>/releases/download/"
    "<tag>/mongod-linux-x86_64-ubuntu2404-<version>"
)


@pytest.fixture(scope="session")
def _vendored_mongod():
    """Fetch (once per session, cached under a temp dir) and spawn a
    single-node mongod bound to an ephemeral port, for sandboxes where
    `_require_mongo`'s own probe finds nothing and MONGOD_FETCH_URL (or a
    hardcoded default) is set. Not used in CI, which has its own real
    mongo:7 service container.
    """
    cache_path = pathlib.Path(tempfile.gettempdir()) / "mongod-equinesync-test"
    if not cache_path.exists():
        urllib.request.urlretrieve(MONGOD_RELEASE_URL, cache_path)
        cache_path.chmod(cache_path.stat().st_mode | stat.S_IEXEC)

    dbpath = tempfile.mkdtemp(prefix="mongod-dbpath-")
    port = _find_free_port()  # bind to port 0, read it back, close, reuse
    proc = subprocess.Popen(
        [str(cache_path), "--dbpath", dbpath, "--port", str(port),
         "--bind_ip", "127.0.0.1", "--noauth", "--quiet"],
    )
    _wait_for_ping(f"mongodb://127.0.0.1:{port}", timeout_s=15)
    os.environ["MONGO_URL"] = f"mongodb://127.0.0.1:{port}"
    yield
    proc.terminate()
    proc.wait(timeout=10)
```

This is a genuinely different mechanism from `_require_mongo`'s reachability
*probe* — this one makes Mongo actually reachable rather than detecting that
it isn't, so it would need its own decision about how it's wired in (an env
var toggle such as `EQUINESYNC_TEST_MONGO_FETCH=1`, checked before
`_require_mongo` decides to skip, seems like the natural shape, but that's a
call for whoever implements this once the licensing question above is
settled).

## What this does NOT change

- CI is unaffected — it has its own real `mongo:7` service container and
  should keep using it rather than a vendored test binary.
- Nothing here is wired into `conftest.py` yet. `_require_mongo` still skips
  (sandbox) or fails the run (CI) exactly as before; this document is the
  plan for a future slice, not a change to current behavior.
- The allowlist asks this document supersedes (`fastdl.mongodb.org`,
  `production.cloudfront.docker.com`) are dropped per the founder's decision
  — this is the path being pursued instead.
