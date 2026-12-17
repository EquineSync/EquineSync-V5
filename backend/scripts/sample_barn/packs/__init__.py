"""Data packs: one per feature area.

A pack is a module with:

``NAME``      a short name for reports.
``ROWS``      the screen rows (``screens.SCREENS``) it supplies.
``SWITCHES``  the feature switches its routes sit behind (``Switch``). Empty
              means the routes are always mounted. A pack whose switch is off
              in the target is not built: its rows are reported as gaps, never
              faked.
``NEEDS``     optional: the names of packs that must have been built first.
              Where one was not, this pack is not built either.
``PARTS``     the parts of the story (``cast.PARTS``) it reads from the cast. A
              part a pack of the run needs and the file does not have stops
              the run before any write; a part the file gives as null is left
              out, and the pack builds the rest.
``PRODUCTION_BRANCHES``
              the routes the pack calls whose result depends on
              ``core.config.is_production()``, each with what differs. The
              seed's own shell is never production (lock one), so it always
              takes the other branch: a state only that branch can produce
              is not seeded, and each entry says why the rows are the same
              either way.
``build``     ``build(run)`` builds the pack's rows through the app's own
              routes, as the sample people themselves.
``not_built`` optional: ``not_built(cast)`` gives what the run's report says
              of the cast's own words the pack would have recorded, when the
              pack is not built. Counts only.

``all_packs`` lists them in the order they are built. A later pack may read what
an earlier one left in ``run.made``.
"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Mapping, Optional, Tuple

_TRUE = ("1", "true", "yes", "on")


@dataclass(frozen=True)
class Switch:
    """One feature switch: a name in a comma-separated family setting
    (``FACILITY_FEATURES=locations``), or a setting of its own that is on or
    off (``feature`` left out)."""
    setting: str
    feature: Optional[str] = None

    def on(self, env: Mapping[str, str]) -> bool:
        raw = env.get(self.setting) or ""
        if self.feature is None:
            return raw.strip().lower() in _TRUE
        # Read as the app's own family modules read one (core/*_features.enabled).
        return self.feature in {part.strip().lower() for part in raw.split(",") if part.strip()}

    def __str__(self) -> str:
        return f"{self.setting}={self.feature}" if self.feature else self.setting


def switches_off(pack, env: Mapping[str, str]) -> Tuple[Switch, ...]:
    """The pack's switches that are off in ``env``."""
    return tuple(switch for switch in pack.SWITCHES if not switch.on(env))


def to_build(env: Mapping[str, str]) -> Tuple:
    """The packs a run in ``env`` builds, in order: each whose switches are
    on and whose needed packs are built too."""
    built = []
    for pack in all_packs():
        if not switches_off(pack, env) and all(name in {entry.NAME for entry in built}
                                               for name in getattr(pack, "NEEDS", ())):
            built.append(pack)
    return tuple(built)


def all_packs() -> Tuple:
    """Every pack, in build order. The sale and the transfer come last: each move is the last write about its
    horse, and the transfer takes its horse from the first barn once every other pack has written about it."""
    from scripts.sample_barn.packs import (grounds, group, herd, history, intake, lessons, messages, orders, outdoors,
                                           people, places, quirks, sale, show, today, transfer, updates)

    return (people, grounds, places, herd, outdoors, quirks, history, today, updates, lessons, group, show, messages,
            orders, intake, sale, transfer)
