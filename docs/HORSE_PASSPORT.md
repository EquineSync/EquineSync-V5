# Horse passport projection (FF-06-R004)

`GET /horses/{id}/passport?purpose=owner_view|grant_review` returns the identity a horse carries, composed for a stated purpose and filtered by who asks (`core/horse_passport_projection.py`). It is a read only. It is off unless `HLC_FEATURES` names `passport_projection`; off, it answers 404.

## Shape

- `fields`: each identity field (name, breed, color, age, height, microchip, tattoo, registry numbers, date of birth, sex) is `{value, state, source, as_of, disputed, disputed_reason}`. `state` is `known` or `unknown`, and a blank is never shown as a value; `source` is `correction` while the value is still the one a reasoned correction set (`as_of` is that correction's time), `passport` for a microchip only the passport record carries, and `profile` otherwise; the platform keeps no per-field time for plain profile edits, so `as_of` is then empty ("date not recorded") rather than an unrelated date. A field is `disputed` when another horse in the barn has the same name or microchip (the other horse is never named), or when the passport record and the profile give different microchip numbers.
- `passport_record` (owner side and management only): passport number, registry name, issuer, last update, lifecycle state, document and notes.
- `life` (owner side and management only): the life status from life facts when `HLC_FEATURES` names `lifecycle_facts` (see `HORSE_LIFE_EVENTS.md`); otherwise marked not available.
- `generated_at`, `purpose`, and `notice`: editing profile details neither transfers ownership nor establishes medical clearance.

## Who reads which purpose

| Purpose | Who |
| --- | --- |
| `owner_view` | the owner side (an owner, an owner record's people, a minor owner's verified guardian, as `care_item_instructions.speaks_for_horse`) and the management of the horse's barn |
| `grant_review` | a person holding an in-effect ledger grant on the horse: exactly the identity values the granted view already shares (the horse's own fields, under its keys), known or unknown; no passport record or passport-only value, no source or correction time, no disputes, no life status or merge link |

Anyone else, a removed custodian, or a person asking for a purpose they do not hold, gets 404, so a refusal never says the horse exists. A transfer's new owner before acceptance is Family 07's share to govern (the transfer's own previews), so this read opens no path for them.

## In the app

`components/HorsePassportView.jsx` shows the owner's view on the owner's horse page and in the staff Identity tab, and hides itself when the read is off or refused.
