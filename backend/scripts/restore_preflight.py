#!/usr/bin/env python3
"""FF-44-R004 / XF-AC031: restored jobs and provider effects start disabled.

Run before any application process is started against restored or isolated
data. It reads an environment (the current process environment, or a
dotenv-style file given with --env-file) and reports, for every background job
`core/lifespan.py` can start and every effect switch, whether it would be on.
It exits non-zero when anything would be on, so the operator stops before the
application boots.

It prints switch names and on/off only. Values are never printed, including
the values of the switches themselves, and nothing else in the file is read
beyond the switch names it needs. It starts no process, opens no connection
and changes nothing.

    python backend/scripts/restore_preflight.py --env-file /path/to/restored.env
    python backend/scripts/restore_preflight.py --print-disabled-env

`--print-disabled-env` prints the switch settings that start everything off,
for the operator to place in the target environment.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Dict, Iterable

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.background_jobs import EFFECT_SWITCHES, JOBS, disabled_environment, effective_states  # noqa: E402


def _switch_names() -> Iterable[str]:
    yield from (job.switch for job in JOBS)
    yield from (name for name, _ in EFFECT_SWITCHES)


def read_env_file(path: Path) -> Dict[str, str]:
    """Only the switch names; any other line is never kept."""
    wanted = set(_switch_names())
    env: Dict[str, str] = {}
    for raw in path.read_text().splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, value = line.removeprefix("export ").partition("=")
        key = key.strip()
        if key in wanted:
            env[key] = value.strip().strip('"').strip("'")
    return env


def report(env: Dict[str, str]) -> int:
    states = effective_states(env)
    on = [name for name, value in states.items() if value]
    for job in JOBS:
        print(f"{'ON ' if states[job.name] else 'off'}  {job.name:<32} {job.switch:<40} effects={','.join(job.effects)}")
    for name, effect in EFFECT_SWITCHES:
        print(f"{'ON ' if states[name] else 'off'}  {name:<32} {'(effect switch)':<40} effects={effect}")
    if on:
        print(f"\nrefusing: {len(on)} job(s) or effect switch(es) would be on: {', '.join(on)}. "
              "Set them off before starting anything against restored data (see --print-disabled-env).")
        return 1
    print("\nall background jobs and effect switches would start off")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", type=Path, help="dotenv-style file for the restored target")
    parser.add_argument("--print-disabled-env", action="store_true", help="print the all-off switch settings")
    args = parser.parse_args(argv)
    if args.print_disabled_env:
        for key, value in disabled_environment().items():
            print(f"{key}={value}")
        return 0
    env = read_env_file(args.env_file) if args.env_file else {k: os.environ[k] for k in _switch_names() if k in os.environ}
    return report(env)


if __name__ == "__main__":
    raise SystemExit(main())
