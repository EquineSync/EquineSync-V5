# P01-A addendum: `users.profile` writers and keys (Codex note N-P01A-02)

Recorded 13 Oct 2026 by the builder (Claude Code) from a source reading at `main` `b7d39b1` (P01-A merged). Documentation only; no code change.

The P01-A packet allows `profile` in `ACCOUNT_VIEW_FIELDS` and asked the builder to record its writers and keys. The builder handoff did not; this addendum does.

## Writers

| Writer | Location | What is stored |
|---|---|---|
| Public sign-up (the only production writer found) | `backend/routes/auth.py:586` → `signup_requirements.stored_profile()` (`backend/core/signup_requirements.py:182-201`) → `normalize_profile()` (`:118-127`) | The request's `profile` (`auth.py:324`: `profile: Optional[dict]`, so **any keys, any nesting**), with legacy aliases resolved, string values trimmed (blank strings dropped), vocabulary values lower-cased, then the profile type's fixed fields (`signup_profile_types.stored_profile_extras`, `core/signup_profile_types.py:264`) |
| Gate D screenshot-capture seed script | a script under `backend/scripts/` (line 97) | fixed demo values for its own synthetic account |

A search of `backend/routes`, `backend/core`, `backend/services` and `backend/scripts` (`"profile":`, `.profile`, `["profile"]`, `"profile.<key>"`) found no route that updates `users.profile` after sign-up. One reader counts `profile.horse_relationship` (`core/launch_migrations.py:378`). The regression fixture uses `profile.notes`.

## Keys

- **Decided keys:** the per-role required and optional profile fields in `PROFILE_REQUIRED` / `PROFILE_ALIASES` (`core/signup_requirements.py`), plus the FD-30 profile-type extras (`core/signup_profile_types.py`).
- **Not a closed schema:** `normalize_profile()` begins with `dict(profile or {})` and keeps every supplied key, so a client can store arbitrary extra keys and nested objects under `profile`.

## What this means for SR-01

- The current authentication secrets are **top-level** user fields: `password_hash` (`auth.py:438,580`), `mfa_secret`, `mfa_pending_secret` (`:856`), `mfa_recovery_hashes` (`:831`), `mfa_trusted_devices` (`:787`) and `session_version`. The inclusion projections exclude all of them at the query, which P01-A proved at query and server level.
- `profile` is fetched **as a whole** because it is allowlisted. A value inside `profile` is therefore not excluded at the query. If a secret were ever stored there under a **known** secret key name (`SCRUB_KEYS`), the recursive response strip would remove it. That is response filtering, **not query-level proof**. A sensitive value under an unknown key name inside `profile` would be returned.
- No authentication secret is written into `profile` at this baseline. Should a future change store anything sensitive there, it must either move out of `profile` or switch the account view to `profile.<key>` sub-field projections.
- P01-A does not claim that every possible nested sensitive value is excluded at query time.
