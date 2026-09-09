#!/usr/bin/env python3
"""Accession a Stead artifact by exact bytes (FD-2026-09-09-04).

Founder decision, 9 Sep 2026: Stead is authorized as V5 scope; the V0.3.1
component must be accessioned by exact bytes if used, otherwise it is
explicitly superseded by the V5 implementation record before any launch
claim references Stead. docs/STEAD_DECISION_NOTE.md records the decision
and the supersession that is in effect until an accession record exists.

This script produces that record: every file under the artifact path with
its byte length and SHA-256, and one digest over the sorted manifest that
identifies the accession as a whole. It reads the artifact and writes one
JSON file; it never modifies the artifact, the repository, or the network.

    python backend/scripts/stead_accession.py --artifact /path/to/stead-v0.3.1 \\
        --version 0.3.1 --output docs/stead/STEAD_V0.3.1_ACCESSION.json
"""
from __future__ import annotations

import argparse
import hashlib
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List

COMPONENT = "Stead"
DECISION = "FD-2026-09-09-04"
CHUNK = 1024 * 1024


def sha256_of(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(CHUNK), b""):
            digest.update(chunk)
    return digest.hexdigest()


def manifest_digest(files: List[Dict[str, Any]]) -> str:
    """One digest over ``path:sha256:bytes`` lines in path order, so the
    same bytes under the same names always give the same accession id."""
    lines = [f"{f['path']}:{f['sha256']}:{f['bytes']}" for f in sorted(files, key=lambda f: f["path"])]
    return hashlib.sha256("\n".join(lines).encode("utf-8")).hexdigest()


def walk(artifact: Path) -> List[Dict[str, Any]]:
    if artifact.is_file():
        return [{"path": artifact.name, "bytes": artifact.stat().st_size, "sha256": sha256_of(artifact)}]
    files: List[Dict[str, Any]] = []
    for path in sorted(p for p in artifact.rglob("*") if p.is_file()):
        files.append({"path": path.relative_to(artifact).as_posix(), "bytes": path.stat().st_size,
                      "sha256": sha256_of(path)})
    return files


def build_record(artifact: Path, *, version: str, now: datetime | None = None) -> Dict[str, Any]:
    if not artifact.exists():
        raise FileNotFoundError(f"artifact not found: {artifact}")
    files = walk(artifact)
    if not files:
        raise ValueError(f"artifact has no files: {artifact}")
    stamp = (now or datetime.now(timezone.utc)).astimezone(timezone.utc).isoformat()
    return {
        "component": COMPONENT,
        "version": version,
        "decision": DECISION,
        "accessioned_at": stamp,
        "artifact_root": str(artifact),
        "file_count": len(files),
        "total_bytes": sum(f["bytes"] for f in files),
        "files": files,
        "manifest_sha256": manifest_digest(files),
        "supersession": "lifted",
        "note": "Accessioned by exact bytes per FD-2026-09-09-04; any change to the artifact is a new accession.",
    }


def main(argv: List[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--artifact", required=True, help="directory or file holding the Stead artifact")
    parser.add_argument("--version", required=True, help="the version being accessioned, e.g. 0.3.1")
    parser.add_argument("--output", help="where to write the JSON record (stdout when omitted)")
    args = parser.parse_args(argv)
    try:
        record = build_record(Path(args.artifact), version=args.version)
    except (FileNotFoundError, ValueError) as ex:
        print(f"error: {ex}", file=sys.stderr)
        return 2
    text = json.dumps(record, indent=2, sort_keys=True) + "\n"
    if args.output:
        out = Path(args.output)
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, encoding="utf-8")
        print(f"accession record written: {out} (manifest_sha256={record['manifest_sha256']})")
    else:
        sys.stdout.write(text)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
