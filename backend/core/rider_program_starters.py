"""Released starter snapshots only. Approval supplies a new (id, version, JSON) entry."""

import json
from types import MappingProxyType

# A released version is immutable. There is no writable or draft content source.
RELEASED = MappingProxyType({})


def available():
    return [
        {"id": key, "version": version, "name": json.loads(snapshot)["name"]}
        for (key, version), snapshot in RELEASED.items()
    ]


def definition(key, version):
    snapshot = RELEASED.get((key, version))
    return json.loads(snapshot) if snapshot is not None else None
