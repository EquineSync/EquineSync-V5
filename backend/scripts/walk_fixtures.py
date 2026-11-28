"""Prepare the designated walk fixtures through the test site's own API."""
import argparse
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile

import httpx

# The development API in .github/workflows/ios-testflight.yml. Never derive a
# destination from credentials, server data, forwarded headers or a redirect.
TEST_ORIGIN = "https://equinesync-api-app-development.onrender.com"

CASES = {
    "two-barn-member": ("Member", "Switch between the two designated barns (FF-01-R001, FF-01-R005, FF-12-R008, FF-04-R002)"),
    "change-account": ("Change", "Change a disposable account (FF-04-R009, FF-02-R007)"),
    "close-account": ("Close", "Close a separate disposable account (FF-04-R014, FF-43-R002)"),
    "horse-owner": ("Owner", "Sign in as the horse's owner (FF-18-R004)"),
    "owned-horse": ("Horse", "Walk ownership with the horse's own account (FF-18-R004)"),
    "groom": ("Groom", "Select the groom for a hand-over (FF-22-R008)"),
    "referrer": ("Referrer", "Sign in as the referring person (FF-27-R006)"),
    "trainer": ("Trainer", "Sign in as the referred trainer (FF-27-R006)"),
    "trainer-referral": ("Trainer referral", "Inspect the trainer referral from both accounts (FF-27-R006)"),
}


def initial_rows():
    return {key: {"case": key, "name": "Walk fixture " + label, "purpose": purpose,
                  "id": None, "status": "awaiting verification"}
            for key, (label, purpose) in CASES.items()}


def write_file(path, content):
    with NamedTemporaryFile("w", encoding="utf-8", dir=path.parent, delete=False) as stream:
        temporary = Path(stream.name)
        try:
            stream.write(content)
            stream.flush()
            os.fsync(stream.fileno())
        except BaseException:
            temporary.unlink(missing_ok=True)
            raise
    try:
        os.replace(temporary, path)
        directory = os.open(path.parent, os.O_RDONLY)
        try:
            os.fsync(directory)
        finally:
            os.close(directory)
    finally:
        temporary.unlink(missing_ok=True)


def roster(directory, rows):
    directory.mkdir(mode=0o700, parents=True, exist_ok=True)
    table = ["| Fixture | Purpose | ID | Status |", "| --- | --- | --- | --- |"]
    for row in rows.values():
        table.append(f"| {row['name']} | {row['purpose']} | {row['id'] or '—'} | {row['status']} |")
    write_file(directory / "walk-fixtures.json", json.dumps({"fixtures": list(rows.values())}, indent=2) + "\n")
    write_file(directory / "walk-fixtures.md", "\n".join(table) + "\n")
    print("\n".join(table))


def main(argv=None, *, environ=None, transport=None):
    parser = argparse.ArgumentParser(description="Prepare synthetic walk cases. The default dry run makes no requests.",
                                     allow_abbrev=False)
    parser.add_argument("--base-url", default=TEST_ORIGIN, help="The designated test API origin")
    parser.add_argument("--output-dir", type=Path, default=Path("walk-fixture-roster"),
                        help="Reuse this private directory after each apply, including after an interruption")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--list", action="store_true", help="Inspect with existing fixture sessions")
    mode.add_argument("--apply", action="store_true", help="Create missing approved fixtures")
    args = parser.parse_args(argv)
    if args.base_url not in (TEST_ORIGIN, TEST_ORIGIN + "/"):
        print("Refused target. Use the configured test API origin.", file=sys.stderr)
        return 2
    rows = initial_rows()
    if not args.apply and not args.list:
        print("Dry run. No requests sent.")
        for row in rows.values():
            print(f"{row['name']} — {row['purpose']}")
        return 0
    with httpx.Client(base_url=TEST_ORIGIN + "/api/", transport=transport, trust_env=False,
                      follow_redirects=False, timeout=15):
        roster(args.output_dir, rows)
    return 1


if __name__ == "__main__":
    sys.exit(main())
