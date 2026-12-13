"""The sample barn: a fully populated, fictional barn for marketing screenshots.

Seeded and removed by ``scripts/seed_sample_barn.py``. It is separate from
``scripts/seed_demo_account.py`` and shares nothing with it.

What holds for every module in this package:

- It never runs against production (``locks``: two independent locks, no
  override flag).
- Every row it leaves is tagged (``tags``) and the teardown removes every
  tagged row and nothing else (``teardown``).
- Rows are written by the app's own routes, called in-process (``driver``), so
  a row is only ever in a state the app can produce.
- The people and horses are input, not source: a cast file named when the
  seed is run (``cast``). The building they stand in is ``layout``.
- Every date hangs off one anchor, today in the barn's time zone (``clock``).
- Nothing is sent: no mail, no text, no push (``sends``).
- Passwords come from the environment and are never printed (``settings``).

This module imports nothing from the app, so the locks can be checked before
the app (which connects to the database when it is imported) is loaded.
"""
from __future__ import annotations

#: Stored on every row as ``sample_barn_version``. Bump it when the seeded
#: shape changes, so rows left by an older seed can be told apart. The
#: teardown removes every version.
VERSION = "sample-barn-1"
