# Horse passport projection (FF-06-R004)

`GET /horses/{id}/passport?purpose=owner_view|grant_review|transfer_review` returns the identity a horse carries, composed for a stated purpose and filtered by who asks (`core/horse_passport_projection.py`). It is a read only. It is off unless `HLC_FEATURES` names `passport_projection`; off, it answers 404.

## Shape

- `fields`: each identity field (name, breed, color, age, height, microchip, tattoo, registry numbers, date of birth, sex) is `{value, state, source, as_of, disputed, disputed_reason}`. `state` is `known` or `unknown`, and a blank is never shown as a value; `withheld` marks a field a grant's redactions hide. `source` is `profile`, or `correction` when a reasoned correction last set it, and `as_of` is when. A field is `disputed` when another horse in the barn has the same name or microchip (the other horse is never named), or when the passport record and the profile give different microchip numbers.
- `passport_record`: passport number, registry name, issuer, last update and lifecycle state. Its document and notes are the barn's working material and go only to the owner side and management.
- `life`: the life status from life facts when `HLC_FEATURES` names `lifecycle_facts` (see `HORSE_LIFE_EVENTS.md`); otherwise marked not available.
- `generated_at`, `purpose`, `redactions_applied`, `corrections_count`, and `notice`: editing profile details neither transfers ownership nor establishes medical clearance.

## Who reads which purpose

| Purpose | Who |
| --- | --- |
| `owner_view` | the owner side (an owner, an owner record's people, a minor owner's verified guardian, as `care_item_instructions.speaks_for_horse`) and the management of the horse's barn |
| `grant_review` | a person holding an in-effect ledger grant on the horse, with that grant's redactions (the least redacted of theirs) |
| `transfer_review` | the named new owner of an open staged transfer |

Anyone else, a removed custodian, or a person asking for a purpose they do not hold, gets 404, so a refusal never says the horse exists.

## In the app

`components/HorsePassportView.jsx` shows the owner's view on the owner's horse page and in the staff Identity tab, and hides itself when the read is off or refused.
