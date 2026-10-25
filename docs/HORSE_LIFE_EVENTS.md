# Horse life events (FF-06-R006) and identity capabilities (FF-06-R011)

Code: `backend/core/horse_life_facts.py`, `backend/routes/horse_life_facts.py`, `frontend/src/components/LifeEventsPanel.jsx` (shown on the staff horse profile and on the owner's horse page). Switch: `HLC_FEATURES` must name `lifecycle_facts`.

## Life events

A life event is a recorded fact: `birth`, `retirement`, `return_to_work`, `disappearance`, `found` or `death`. Each keeps four things apart:

- **event**: what is said to have happened;
- **source**: `observed` (the recorder saw it) or `reported` (someone told them), plus `source_detail`, where the claim comes from (required);
- **asserted_date**: when it is said to have happened (a year, a month or a day; never in the future);
- **recorded_at** and **recorded_by**: when and by whom it was entered.

The horse's effective life status (`unknown`, `alive`, `retired`, `missing`, `deceased`) follows the standing fact with the latest asserted date. It is stored on the horse as `life_status` and never touches the operational `status` field. With no facts, the status is `unknown` and the page says nothing is assumed. Age, inactivity, unpaid accounts and scheduled events never create a fact: there is no automatic writer.

Partial dates are ranges: "2019" means 1 January to 31 December 2019, "2019-05" the whole of May. A fact is refused only where the ranges certainly conflict, and the effective status sorts facts by the earliest day of their range. Rules: one standing birth and one standing death; nothing dated before the birth; nothing dated after a standing death; and no death dated before a standing event. Every fact write also increments the horse's `life_rev`, so two concurrent writes always conflict and the second re-checks against the first. Readers and recorders go through `horse_read_filter`, so people removed from a horse (FD-27) see nothing. A wrong record is fixed by a **correction**: a successor fact with a reason, recorded in one transaction that marks the original `superseded_by`. The original stays readable.

Who: the horse's owner or the management of the barn it is at records and corrects. Barn staff and owners read. Each write carries a `request_id`; repeating it returns the recorded result, and reusing it for something else is refused.

## Identity capability table

`GET /api/horses/{id}/identity-capabilities` lists each identity and lifecycle action: its route, who holds it, whether it is available in this environment, whether the viewer holds it, and why not. Breeding records, material rights, milestones and QR identity are listed as unavailable because they have no adopted design. Management-recorded ownership changes are listed as available only while staged transfers are off.
