# Sign-up profile types (FD-2026-09-09-30)

Status: `BUILT` — founder decision, 10 Sep 2026. The public sign-up selector offers thirteen profile types in the founder's order. Each type fixes the account role it creates, its enrollment path and posture, the fields it fixes on the profile, and the fields it requires on top of the FD-06 role fields (`docs/FOUNDER_DECISIONS_2026-09-09.md`, FD-06). The list is `backend/core/signup_profile_types.py`; the public sign-up route (`POST /auth/signup` in `routes/auth.py`) enforces it; `GET /auth/signup/profile-types` serves it; `frontend/src/lib/enrollmentPaths.js`, `pages/Enrollment.jsx`, and `pages/Signup.jsx` mirror it; the tests are `backend/tests/test_signup_profile_types.py`.

## The thirteen types, in order

| # | Profile type | Creates | Posture | Fixes | Requires beyond the common and role fields |
| --- | --- | --- | --- | --- | --- |
| 1 | Horse Owner | `horse_owner` | standard | | horse name, relationship (FD-06) |
| 2 | Horse Trainer | `trainer` | standard, review-gated | `lesson_program: false` | FD-06 trainer fields |
| 3 | Horse Trainer with Rider Lesson Program | `trainer` | standard, review-gated | `lesson_program: true` | disciplines taught in the lesson program |
| 4 | Equine Facility Owner | `barn_owner` | standard, review-gated | `facility_role: owner` | facility services (select all that apply) |
| 5 | Equine Facility Manager | `barn_owner` | standard, review-gated | `facility_role: manager` | facility services (select all that apply) |
| 6 | Veterinarian / Equine Health Professional | `service_provider` | standard, review-gated | `provider_type: veterinarian` | credential or license (FD-06) |
| 7 | Farrier | `service_provider` | standard, review-gated | `provider_type: farrier` | credential or license (FD-06) |
| 8 | Bodyworker | `service_provider` | standard, review-gated | `provider_type: bodyworker` | |
| 9 | Other Equine Service Provider | `service_provider` | standard, review-gated | `provider_type: other` | the type of service (specify) |
| 10 | Rider / Lesson Program Participant (Over 18) | `rider` | limited trial | | date of birth (the 6 Sep age gate: over 18 only), facility contact |
| 11 | Parent / Guardian of Rider | `parent` | limited trial | | facility contact |
| 12 | Prospective Horse Owner | `horse_owner` | limited trial | | what they are looking for (no horse required) |
| 13 | Other | `horse_owner` | limited trial | | how they are connected to horses (no horse required) |

**Common to every type:** name, email, password, phone, country, state, and explicit consent to the Terms of Service and the Privacy Policy (the FD-06 common fields, now for every public type). A request without a `profile_type` keeps the pre-FD-30 behaviour (the four FD-06 roles plus the rider birthdate gate) so older clients keep working.

**Facility services** (types 4 and 5): `boarding`, `training`, `breeding`, `riding_lessons_western`, `riding_lessons_english`, `riding_lessons_combination`, `other`, `combination`. At least one is required; each selected riding-lesson option needs its disciplines listed (`lesson_disciplines_western`, `_english`, `_combination`, comma text or a list); `other` needs a description. Values outside the list are refused.

**The facility contact** (types 10 and 11, founder ruling 10 Sep): facility name, the name of the point of contact at the facility, the facility or trainer phone number, the facility's city, and the facility's state. Those fields let the facility connection be made; the 9 Sep invite-first rule stands for staff, who keep the limited individual-owner fallback on the selector.

**The type fixes the role.** A request that names a profile type and a different role is refused; a client cannot re-type a farrier as a vet or a facility manager as an owner. Every type is active at once (`role_status: active`). Until 12 Nov 2026 trainer, facility, and provider types were held for review (FD-07, `role_status: pending_review`); FD-2026-11-12-01 ended that.

## The limited-trial posture

The limited types enter the FD-02 seven-day limited trial (`core/limited_trial.py`): `limited_trial_expires_at` is stamped at sign-up, one horse may be held, and after the window closes writes are refused until a plan is active while reads continue. Each limited type has its own enrollment path (`limited_trial_rider`, `limited_trial_guardian`, `limited_trial_prospective_owner`, `limited_trial_other`) beside the legacy `limited_individual_owner_trial` path, and each path serves exactly one role, so a row on a limited path for another role is not a limited-trial account. The launch-migration backfill (`stamp_limited_trial_expiry`) covers every limited path.

## Surfaces

- `GET /auth/signup/profile-types`: the catalog in order, with the role, posture, enrollment path, fixed fields, required fields, facility service options, and whether a birthdate is required.
- `POST /auth/signup` with `profile_type`: validation returns `422 signup_fields_required` naming every missing field (profile fields by their profile key, `birthdate` when the type needs it) or `400 unknown_profile_type`.
- `/enroll` lists the thirteen types in order (`data-profile-type-order`), then the staff limited-trial guidance and the leasee invite note.
- `/signup?profile_type=<id>`: the sign-up page fixes the type, collects the common fields, the birthdate when required, the type's profile fields (facility service checkboxes with a disciplines box under each lesson option, the provider specify field, the facility contact fields), and consent, and finishes the limited types on the limited-trial step.

## What this does not do

- It does not change the role model: five roles are created (`horse_owner`, `trainer`, `barn_owner`, `service_provider`, `rider`) plus `parent`, which the public route now accepts for the guardian type.
- It does not open staff sign-up; staff remain invite-first.
- It does not convert a limited-trial account to a plan; the existing membership and checkout flow does.
