#!/usr/bin/env python3
"""FF-44-R003: what a backup of this source has to cover, read from the code.

Prints a JSON inventory derived statically from `backend/` (tests excluded):

- the MongoDB collections the code names (`db.<name>`, `db["<name>"]`,
  `db.get_collection("<name>")`, `*_COLLECTION = "<name>"` constants, and
  any `NAME = "<name>"` constant used as `db[NAME]`);
- the object stores and their configuration names (`STORAGE_*` for files,
  `AI_STORAGE_*` for AI sources);
- every environment variable name the code reads through `os.environ` or
  `os.getenv`, classed as a secret reference or plain configuration by name.

Names only. It never reads an environment value, a database or an object.
The inventory carries the source commit and a SHA256 of its own content, so
a backup or restore record can cite exactly what it was compared against.

    python backend/scripts/backup_inventory.py > inventory.json
    python backend/scripts/backup_inventory.py --compare-dump <mongodump dir>/<db>

`--compare-dump` reads only the file names in a mongodump directory
(`<collection>.bson` or `.bson.gz`) and lists collections the code names that
the dump lacks, and dump collections the code does not name. mongodump writes
only collections that exist, so a code-named collection that was never created
also shows as missing; the list is for review, not a pass/fail verdict.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
import subprocess
import sys
from pathlib import Path
from typing import Dict, Iterable, List, Set

BACKEND = Path(__file__).resolve().parents[1]

# Attribute names on a Motor database that are not collections.
_DB_ATTRIBUTES = {
    "client", "command", "name", "codec_options", "read_preference", "write_concern", "read_concern",
    "list_collection_names", "list_collections", "get_collection", "create_collection", "drop_collection",
    "aggregate", "watch", "with_options", "validate_collection", "dereference", "cursor_command",
}
_COLLECTION_PATTERNS = (
    re.compile(r"\bdb\.([a-z_][a-z0-9_]*)\b"),
    re.compile(r"\bdb\[\s*[\"']([a-z_][a-z0-9_]*)[\"']\s*\]"),
    re.compile(r"\bget_collection\(\s*[\"']([a-z_][a-z0-9_]*)[\"']"),
    re.compile(r"^[A-Z0-9_]*COLLECTION[A-Z0-9_]*\s*=\s*[\"']([a-z_][a-z0-9_]*)[\"']", re.M),
)
_ENV_PATTERNS = (
    re.compile(r"os\.environ\.get\(\s*[\"']([A-Z][A-Z0-9_]+)[\"']"),
    re.compile(r"os\.environ\[\s*[\"']([A-Z][A-Z0-9_]+)[\"']\s*\]"),
    re.compile(r"os\.getenv\(\s*[\"']([A-Z][A-Z0-9_]+)[\"']"),
    re.compile(r"os\.environ\.setdefault\(\s*[\"']([A-Z][A-Z0-9_]+)[\"']"),
)
# A name that holds or embeds a credential. Its value is never in a backup of
# the database; it lives in the vault and the host's environment.
_SECRET_NAME = re.compile(r"(SECRET|TOKEN|PASSWORD|PRIVATE|API_KEY|ACCESS_KEY|CREDENTIAL|SERVICE_ACCOUNT|WEBHOOK_KEY|_DSN$|^MONGO_URL)")


def source_files() -> List[Path]:
    return sorted(p for p in BACKEND.rglob("*.py") if "tests" not in p.relative_to(BACKEND).parts)


_DB_CONSTANT_USE = re.compile(r"\bdb\[\s*(?:[A-Za-z_][A-Za-z0-9_]*\.)?([A-Z][A-Z0-9_]*)\s*\]")
_STRING_CONSTANT = re.compile(r"^([A-Z][A-Z0-9_]*)\s*(?::\s*str\s*)?=\s*[\"']([a-z_][a-z0-9_]*)[\"']", re.M)


def collections(files: Iterable[Path]) -> List[str]:
    found: Set[str] = set()
    constants: Dict[str, Set[str]] = {}
    used_constants: Set[str] = set()
    for path in files:
        text = path.read_text(errors="replace")
        for pattern in _COLLECTION_PATTERNS:
            found.update(pattern.findall(text))
        used_constants.update(_DB_CONSTANT_USE.findall(text))
        for name, value in _STRING_CONSTANT.findall(text):
            constants.setdefault(name, set()).add(value)
    # `db[SYNC_CONFLICTS]`, `db[ch.REPORTS_COLLECTION]`: resolve the constant.
    for name in used_constants:
        found.update(constants.get(name, ()))
    return sorted(found - _DB_ATTRIBUTES)


def environment_names(files: Iterable[Path]) -> Dict[str, List[str]]:
    names: Set[str] = set()
    for path in files:
        text = path.read_text(errors="replace")
        for pattern in _ENV_PATTERNS:
            names.update(pattern.findall(text))
    secret = sorted(n for n in names if _SECRET_NAME.search(n))
    return {"secret_references": secret, "configuration": sorted(names - set(secret))}


def source_commit() -> str:
    try:
        return subprocess.run(["git", "-C", str(BACKEND), "rev-parse", "HEAD"], capture_output=True,
                              text=True, check=True).stdout.strip()
    except Exception:
        return "unknown"


def inventory() -> Dict[str, object]:
    files = source_files()
    env = environment_names(files)
    body: Dict[str, object] = {
        "kind": "equinesync.backup_inventory.v1",
        "source_commit": source_commit(),
        "stores": {
            "mongodb": {"database_env": "DB_NAME", "connection_env": "MONGO_URL", "collections": collections(files)},
            "object_storage": {
                prefix.rstrip("_").lower(): sorted(n for n in env["configuration"] + env["secret_references"]
                                                   if n.startswith(prefix))
                for prefix in ("STORAGE_", "AI_STORAGE_")
            },
            "environment": env,
        },
        "not_in_a_database_backup": [
            "environment values and vault entries (secret_references above)",
            "object storage contents (STORAGE_* and AI_STORAGE_* buckets)",
            "provider-held records (Stripe, Resend, Twilio, Firebase)",
            "database users and roles",
            "private-recovery keyrings",
        ],
    }
    body["sha256"] = hashlib.sha256(json.dumps(body, sort_keys=True).encode()).hexdigest()
    return body


def dump_collections(dump_dir: Path) -> List[str]:
    out = set()
    for path in dump_dir.iterdir():
        name = path.name
        for suffix in (".bson.gz", ".bson"):
            if name.endswith(suffix) and not name.startswith("system."):
                out.add(name[: -len(suffix)])
    return sorted(out)


def compare(code: List[str], dumped: List[str]) -> Dict[str, List[str]]:
    return {"named_in_code_missing_from_dump": sorted(set(code) - set(dumped)),
            "in_dump_not_named_in_code": sorted(set(dumped) - set(code))}


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--compare-dump", type=Path, help="a mongodump database directory (file names only are read)")
    args = parser.parse_args(argv)
    inv = inventory()
    if args.compare_dump:
        result = {"inventory_sha256": inv["sha256"], "source_commit": inv["source_commit"],
                  **compare(inv["stores"]["mongodb"]["collections"], dump_collections(args.compare_dump))}
        print(json.dumps(result, indent=2))
        return 0
    print(json.dumps(inv, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
