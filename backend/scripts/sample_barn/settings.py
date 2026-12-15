"""Settings the seed reads from the environment, and nowhere else.

Passwords are never minted, printed, logged or stored in the repository. A
missing setting stops the run before anything is written, and the message
names the setting, never a value.

The password source is one function, ``password_for``: a different source
(one password per person, a secrets store) changes that function and nothing
else.

Nothing here imports from the app.
"""
from __future__ import annotations

from typing import FrozenSet, Iterable, List, Mapping

#: One password shared by every sample sign-in.
PASSWORD_SETTING = "SAMPLE_BARN_PASSWORD"

#: The domains every address in the cast must be at, comma-separated. With it
#: unset, a cast that holds any address stops the run before anything is
#: written. The target's own background jobs (reminders, digests, the notice
#: dispatcher once the seed's claim lapses) read the rows the seed wrote, so an
#: address there must be one that reaches nobody outside the sample barn.
ADDRESS_DOMAINS_SETTING = "SAMPLE_BARN_ADDRESS_DOMAINS"

#: The app's own minimum for a password at sign-up (``routes/auth.py``).
MIN_PASSWORD_LENGTH = 8


class MissingSetting(RuntimeError):
    """A needed setting is absent or unusable. Carries setting names only."""

    def __init__(self, names: Iterable[str], problem: str = "is not set"):
        self.names: List[str] = sorted(set(names))
        super().__init__(f"{', '.join(self.names)} {problem}")


#: Settings an earlier design read and this seed does not. Barns an administrator set up ahead of the seed, and their
#: managers' password, were to be named here; a payment-first target now has one path instead (``kept``). A value
#: still set would be ignored without a word, so a run where one is set stops before anything is written.
RETIRED_SETTINGS = ("SAMPLE_BARN_STANDING_BARNS", "SAMPLE_BARN_STANDING_PASSWORD")


class RetiredSetting(RuntimeError):
    """A setting this seed no longer reads is set. Carries setting names only."""

    def __init__(self, names: Iterable[str]):
        self.names: List[str] = sorted(set(names))
        super().__init__(f"{', '.join(self.names)} {'was' if len(self.names) == 1 else 'were'} retired and must not "
                         f"be set: a refresh keeps the barn makers' accounts and barns instead (see the script's "
                         f"teardown --all)")


def require_none_retired(env: Mapping[str, str]) -> None:
    """Fail, before anything is written, if a retired setting is present in ``env`` at all (empty included)."""
    present = [name for name in RETIRED_SETTINGS if name in env]
    if present:
        raise RetiredSetting(present)


def password_for(person_key: str, env: Mapping[str, str]) -> str:
    """The sign-in password for one sample person.

    The single place a sample password comes from. Today every person shares
    ``SAMPLE_BARN_PASSWORD``; ``person_key`` is there so a per-person source
    needs no change at any call site.
    """
    value = env.get(PASSWORD_SETTING) or ""
    if not value:
        raise MissingSetting([PASSWORD_SETTING])
    if len(value) < MIN_PASSWORD_LENGTH:
        raise MissingSetting([PASSWORD_SETTING], "is shorter than the app accepts")
    return value


def require_passwords(person_keys: Iterable[str], env: Mapping[str, str]) -> None:
    """Fail, before anything is written, if any sign-in has no password."""
    for key in person_keys:
        password_for(key, env)


def address_domains(env: Mapping[str, str]) -> FrozenSet[str]:
    """The domains ``ADDRESS_DOMAINS_SETTING`` names, in lower case. Empty
    when it is not set."""
    raw = env.get(ADDRESS_DOMAINS_SETTING) or ""
    return frozenset(part.strip().lstrip("@").strip().lower() for part in raw.split(",")
                     if part.strip().lstrip("@").strip())
