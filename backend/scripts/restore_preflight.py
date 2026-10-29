#!/usr/bin/env python3
"""FF-44-R004 / XF-AC031: restored jobs and provider effects start disabled.

Run before any application process is started against restored or isolated
data. It reads the environment the application would see: the process
environment, plus a `.env`-style file given with --env-file parsed by
python-dotenv exactly as `server.py` loads it (a variable already set in the
process wins, as with `load_dotenv`). It reports, for every background job
`core/lifespan.py` can start, every effect switch and every provider
credential, whether it would be on or present, and exits non-zero when any is,
so the operator stops before the application boots.

It fails closed: an opt-in or effect switch whose value is anything other than
a plain true/false word counts as on. It prints names and on/off/present only,
never a value. It starts no process, opens no connection and changes nothing.

    python backend/scripts/restore_preflight.py --env-file /path/to/restored.env
    python backend/scripts/restore_preflight.py --env-file ... --allow-credential STRIPE_API_KEY
    python backend/scripts/restore_preflight.py --print-disabled-env

`--allow-credential NAME` accepts a present credential that the run manifest
admits (a test-mode key for an isolated target, for example). A passing
preflight still does not cover startup data writes; see the runbook.

`--print-disabled-env` prints the switch settings that start everything off,
for the operator to place in the target environment.
"""
from __future__ import annotations

import argparse
import os
import sys
from pathlib import Path
from typing import Dict, Iterable, Optional

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from core.background_jobs import (  # noqa: E402
    EFFECT_SWITCHES, JOBS, PROVIDER_CREDENTIALS, credentials_present, disabled_environment, effective_states,
)

_PLAIN_WORDS = {"", "1", "0", "true", "false", "yes", "no", "on", "off"}


def _wanted() -> Iterable[str]:
    yield from (job.switch for job in JOBS)
    yield from (name for name, _ in EFFECT_SWITCHES)
    yield from (name for name, _ in PROVIDER_CREDENTIALS)


def effective_env(env_file: Optional[Path]) -> Dict[str, str]:
    """The wanted names as the application would read them. Nothing else is kept."""
    wanted = set(_wanted())
    env: Dict[str, str] = {}
    if env_file is not None:
        from dotenv import dotenv_values
        env.update({k: (v or "") for k, v in dotenv_values(env_file).items() if k in wanted})
    env.update({k: os.environ[k] for k in wanted if k in os.environ})   # load_dotenv never overrides
    return env


def report(env: Dict[str, str], allowed: Iterable[str] = ()) -> int:
    states = effective_states(env)
    # Fail closed: an unusual value for an opt-in or effect switch is on.
    for job in JOBS:
        if not job.on_when_unset and (env.get(job.switch) or "").strip().lower() not in _PLAIN_WORDS:
            states[job.name] = True
    for name, _ in EFFECT_SWITCHES:
        if (env.get(name) or "").strip().lower() not in _PLAIN_WORDS:
            states[name] = True
    present = credentials_present(env)
    allowed = set(allowed)
    for job in JOBS:
        print(f"{'ON ' if states[job.name] else 'off'}  {job.name:<44} {job.switch:<40} effects={','.join(job.effects)}")
    for name, effect in EFFECT_SWITCHES:
        print(f"{'ON ' if states[name] else 'off'}  {name:<44} {'(effect switch)':<40} effects={effect}")
    for name, effect in PROVIDER_CREDENTIALS:
        mark = ("allowed" if name in allowed else "PRESENT") if present[name] else "absent "
        print(f"{mark}  {name:<44} {'(provider credential)':<40} effects={effect}")
    blocking = [n for n, on in states.items() if on] + [n for n, p in present.items() if p and n not in allowed]
    if blocking:
        print(f"\nrefusing: {len(blocking)} job(s), effect switch(es) or credential(s) would be live: {', '.join(blocking)}. "
              "Turn them off (see --print-disabled-env) or admit a credential with --allow-credential.")
        return 1
    print("\nall background jobs and effect switches would start off; no unadmitted provider credential is present")
    return 0


def main(argv=None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--env-file", type=Path, help="dotenv-style file for the restored target")
    parser.add_argument("--print-disabled-env", action="store_true", help="print the all-off switch settings")
    parser.add_argument("--allow-credential", action="append", default=[], metavar="NAME",
                        choices=[name for name, _ in PROVIDER_CREDENTIALS], help="admit a present provider credential")
    args = parser.parse_args(argv)
    if args.print_disabled_env:
        for key, value in disabled_environment().items():
            print(f"{key}={value}")
        return 0
    return report(effective_env(args.env_file), args.allow_credential)


if __name__ == "__main__":
    raise SystemExit(main())
