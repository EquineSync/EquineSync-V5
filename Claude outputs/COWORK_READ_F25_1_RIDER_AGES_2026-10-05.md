# Cowork read: rider ages on production (F-25-1)

Issued 5 October 2026 by the engineering session. Read-only. This is the
step text Cowork has asked for twice; it was given in chat on 4 October and
did not arrive.

**Counts only. No names, ages, birthdates, contacts or ids of riders in any
record.** Riders may be minors.

Run against production at the current `release/production` commit
(`0ee8b5e`, promotion 63), on the `riders` collection.

## Background

F-25-1 (promotion 48, live 2 October 2026 13:34Z): a rider record must carry
an age or a date of birth when it is created, and the app stores the age band
as `minor_status`. A rider whose age cannot be determined is refused on every
payment path. Older records created before that rule may have neither.

## The five counts

1. **Total** riders.
2. **By `minor_status`**: `adult`, `minor_13_to_17`, `under_13`, `unknown`,
   and field absent.
3. **Needing an age**: `minor_status` absent or `unknown`, and neither a
   usable `age` (an integer from 0 to 120) nor a `birthdate`. These are the
   records the app flags to staff and refuses payments for.
4. **Created at or after `2026-10-02T13:34:00Z`**, and of those, how many have
   no `minor_status`. **Expect 0.** Any other number is a finding: the create
   route let a rider through without an age band.
5. **With `account_user_id` set** (a paying account linked), and of those, how
   many have a `minor_status` other than `adult`. **Expect 0.** A paying
   account may be linked only to an adult rider; a minor is reached through a
   verified guardian.

## What to expect

Your F-28-1 read found two adult rider records and no minors, so the total
should be 2 unless riders have been added since. Whether those two are
counted in step 3 depends on whether their ages were ever recorded; either
answer is fine to report.

## Hand-back

The five results, in `evidence/f25_1/rider_age_read.md` and on the status
sheet. If step 4 or step 5 is not 0, stop and report it before anything else.
