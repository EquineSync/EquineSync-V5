import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import GroupLessonFields, { groupName, GroupTrainerField } from "./GroupLessonFields";
import GroupLessonRoster from "./GroupLessonRoster";

// FF-15-R001 screens (b), part 2: a trainer publishes and keeps their weekly lesson openings. Families see them in Find a
// lesson time and send a request, which the trainer answers under Lesson Requests: nothing here books a lesson. The
// server keeps every rule (who keeps an opening, its dates, a rider's standing hold) and refuses in its own words. A
// trainer keeps their own openings, barn management keeps all of them, and anyone else sees nothing here.
export const WEEKDAYS = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"]; // the server's 0 is Monday
const MANAGEMENT = ["admin", "barn_manager"];
const newRequestId = () => globalThis.crypto?.randomUUID?.() || `lesson-opening-${Date.now()}-${Math.random().toString(36).slice(2)}`;
const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return detail?.message || (typeof detail === "string" ? detail : fallback);
};
function groupRefusal(error) {
  const detail = error?.response?.data?.detail;
  switch (detail?.code) {
    case "opening_changed": return "This opening changed. Cancel the edit and open it again.";
    case "group_has_bookings": return "Riders are booked on this group. Its booked times and dates must be kept.";
    case "capacity_below_booked": return "Capacity cannot be lower than the number already booked on a date.";
    case "no_change": return "This opening already has those settings.";
    default:
      if (detail === "valid_to cannot be before valid_from.") return "The last day must be on or after the first day.";
      if (detail === "Every eligible rider must be a rider in this barn.") return "Choose eligible riders who are in this barn.";
      return "The group opening could not be saved. Review its settings and try again.";
  }
}
// An opening starts at the barn's wall time ("16:00"), not at an instant, so it reads the same wherever the viewer is.
export const clock = (start) => {
  const [hours, minutes] = String(start || "").split(":").map(Number);
  if (!Number.isInteger(hours) || !Number.isInteger(minutes)) return start || "";
  return new Date(Date.UTC(2000, 0, 3, hours, minutes)).toLocaleTimeString([], { hour: "numeric", minute: "2-digit", timeZone: "UTC" });
};
export const day = (iso) => (iso ? new Date(`${iso}T12:00:00Z`).toLocaleDateString([], { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" }) : "");
const plural = (count, word) => `${count} ${word}${count === 1 ? "" : "s"}`;
// Find a lesson time asks for no number of days, so the server looks 14 ahead (core/lesson_openings.py find()).
export const FAMILY_VIEW_DAYS = 14;
const without = (all, key) => Object.fromEntries(Object.entries(all).filter(([other]) => other !== key));

const BLANK = { trainer_user_id: "", weekday: "", start: "", duration_min: "60", valid_from: "", valid_to: "", audience: "all_riders",
  rider_ids: [], notice_hours: "24", horizon_days: "28", group: false, capacity: "2", eligible: [], show_names: true };
const NUMBERS = ["duration_min", "notice_hours", "horizon_days"];
const fromRow = (row) => ({ ...BLANK, trainer_user_id: row.trainer_user_id || "", weekday: String(row.weekday), start: row.start || "", duration_min: String(row.duration_min),
  valid_from: row.valid_from || "", valid_to: row.valid_to || "", audience: row.audience?.kind === "riders" ? "riders" : "all_riders",
  group: row.group === true, capacity: String(row.capacity ?? 2), eligible: row.eligible || [], show_names: row.show_names === true,
  rider_ids: row.audience?.rider_ids || [], notice_hours: String(row.notice_hours), horizon_days: String(row.horizon_days) });
// Every field the server needs is filled in: an empty number would otherwise be sent as 0, which means something.
const ready = (form) => form.weekday !== "" && Boolean(form.start) && Boolean(form.valid_from)
  && NUMBERS.every((key) => String(form[key]).trim() !== "")
  && (form.group ? Number.isInteger(Number(form.capacity)) && Number(form.capacity) >= 2 && Number(form.capacity) <= 30
    : form.audience !== "riders" || form.rider_ids.length > 0);
const fields = (form) => ({
  weekday: Number(form.weekday), start: form.start, duration_min: Number(form.duration_min), valid_from: form.valid_from,
  valid_to: form.valid_to || null, notice_hours: Number(form.notice_hours), horizon_days: Number(form.horizon_days),
  ...(form.group ? { group: true, capacity: Number(form.capacity), show_names: form.show_names,
    eligible: [...form.eligible].sort((a, b) => a.rider_id < b.rider_id ? -1 : a.rider_id > b.rider_id ? 1 : 0) }
    : { audience: form.audience === "riders" ? { kind: "riders", rider_ids: [...form.rider_ids].sort() } : { kind: "all_riders" } }),
});
// Only what differs is sent: the server refuses a change that changes nothing.
const changes = (row, form) => Object.fromEntries(Object.entries(fields(form))
  .filter(([key, value]) => JSON.stringify(value) !== JSON.stringify(row[key] ?? null)));

function OpeningFields({ form, onChange, riders, trainers, chooseType = false, frozen = false }) {
  const set = (key) => (event) => onChange({ [key]: event.target.value });
  const toggle = (id) => onChange({ rider_ids: form.rider_ids.includes(id) ? form.rider_ids.filter((rider) => rider !== id) : [...form.rider_ids, id] });
  const label = "text-sm text-equine-inkMuted";
  return <fieldset className="grid gap-3 sm:grid-cols-2" disabled={frozen}>
    {chooseType && <label className="block"><span className={label}>Opening type</span>
      <select className="block mt-1 w-full" value={form.group ? "group" : "private"} onChange={event => onChange({ group: event.target.value === "group" })}>
        <option value="private">Private lesson</option><option value="group">Group lesson</option>
      </select></label>}
    {trainers && (form.group ? <GroupTrainerField trainers={trainers} value={form.trainer_user_id}
      onChange={trainer_user_id => onChange({ trainer_user_id })} /> : <label className="block"><span className={label}>Trainer</span>
      <select className="block mt-1 w-full" value={form.trainer_user_id} onChange={set("trainer_user_id")}>
        <option value="">Choose a trainer</option>
        {trainers.map((person) => <option key={person.id} value={person.id}>{person.full_name || person.email || "Trainer"}</option>)}
      </select></label>)}
    <label className="block"><span className={label}>Day</span>
      <select className="block mt-1 w-full" value={form.weekday} onChange={set("weekday")}>
        <option value="">Choose a day</option>
        {WEEKDAYS.map((name, index) => <option key={name} value={String(index)}>{name}s</option>)}
      </select></label>
    <label className="block"><span className={label}>Start (barn time)</span>
      <input className="block mt-1 w-full" type="time" value={form.start} onChange={set("start")} /></label>
    <label className="block"><span className={label}>Length in minutes</span>
      <input className="block mt-1 w-full" type="number" min={15} max={480} value={form.duration_min} onChange={set("duration_min")} /></label>
    <label className="block"><span className={label}>First day</span>
      <input className="block mt-1 w-full" type="date" value={form.valid_from} onChange={set("valid_from")} /></label>
    <label className="block"><span className={label}>Last day (optional)</span>
      <input className="block mt-1 w-full" type="date" value={form.valid_to} onChange={set("valid_to")} /></label>
    <label className="block"><span className={label}>Offer each time up to this many days ahead</span>
      <input className="block mt-1 w-full" type="number" min={1} max={365} value={form.horizon_days} onChange={set("horizon_days")} /></label>
    <label className="block"><span className={label}>Stop offering a time this many hours before</span>
      <input className="block mt-1 w-full" type="number" min={0} max={720} value={form.notice_hours} onChange={set("notice_hours")} /></label>
    {form.group ? <GroupLessonFields form={form} onChange={onChange} riders={riders} /> : <fieldset className="sm:col-span-2">
      <legend className={label}>Who can ask</legend>
      <label className="mr-4"><input type="radio" checked={form.audience === "all_riders"} onChange={() => onChange({ audience: "all_riders" })} /> Every rider in the barn</label>
      <label><input type="radio" checked={form.audience === "riders"} onChange={() => onChange({ audience: "riders" })} /> Named riders</label>
      {form.audience === "riders" && <div className="mt-2 grid gap-1 sm:grid-cols-2">
        {riders.length === 0 ? <p className={label}>No riders yet.</p>
          : riders.map((rider) => <label key={rider.id}><input type="checkbox" checked={form.rider_ids.includes(rider.id)} onChange={() => toggle(rider.id)} /> {rider.full_name}</label>)}
      </div>}
    </fieldset>}
  </fieldset>;
}

export default function LessonOpeningsEditor({ riders = [], staff = [], user }) {
  const trainers = MANAGEMENT.includes(user?.role) ? staff.filter((person) => person.role === "trainer") : null; // a trainer publishes their own
  const [listing, setListing] = useState(null);
  const rows = listing?.rows;
  const groupsEnabled = listing?.groupsEnabled === true;
  const [hidden, setHidden] = useState(false);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [form, setForm] = useState(BLANK);
  const [editing, setEditing] = useState({});
  const [daysOff, setDaysOff] = useState({});
  const [archiving, setArchiving] = useState(null);
  const [holding, setHolding] = useState({}); // per opening: the rider and first week of a new weekly hold
  const [ending, setEnding] = useState({}); // per hold: the last week it holds
  const [unsure, setUnsure] = useState({}); // actions whose last send got no clear answer
  // One attempt per action, kept until the server gives a clear answer: a retry after a lost reply resends the same id
  // with the same body. The form stays frozen meanwhile, so what it shows is what is sent.
  const attempts = useRef({});
  const loads = useRef(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => { setListing(null); setNotice(null); setEditing({}); setForm(BLANK); });
  const riderName = (id) => riders.find((rider) => rider.id === id)?.full_name || "A rider";

  const load = useCallback(async () => {
    const current = capture();
    const turn = ++loads.current; // only the newest load may fill the list
    const latest = () => current() && turn === loads.current;
    setFailed(false);
    try {
      const reply = await api.get("/lesson-openings", requestConfig);
      if (!latest()) return;
      if (!Array.isArray(reply.data?.openings)) throw new Error("Unavailable");
      const enabled = reply.data.group_lessons_enabled === true;
      // Older disabled servers can include opaque group rows. Never offer private controls on one.
      setListing({ groupsEnabled: enabled, rows: reply.data.openings.filter(row =>
        row.group === true ? enabled : !row.group && row.audience?.kind !== "group") });
      if (!enabled) setForm(previous => previous.group ? BLANK : previous);
    } catch (error) {
      if (!latest()) return;
      const status = error?.response?.status;
      if (status === 403 || status === 404) setHidden(true); // not this person's to keep, or lessons are off here
      else { setListing(null); setFailed(true); }
    }
  }, [capture, requestConfig]);

  useEffect(() => { if (!locked) load(); }, [load, locked]);

  const send = async (attemptKey, call, body, done, after, isGroup = false) => {
    if (busy) return;
    const current = capture();
    attempts.current[attemptKey] = attempts.current[attemptKey] || { request_id: newRequestId(), ...body };
    setBusy(true); setNotice(null);
    try {
      await call(attempts.current[attemptKey]);
      delete attempts.current[attemptKey];
      setUnsure((all) => without(all, attemptKey));
      if (!current()) return;
      setNotice({ ok: true, text: done });
      if (after) after();
      await load();
    } catch (error) {
      const refused = Boolean(error?.response) && error.response.status < 500;
      if (refused) { delete attempts.current[attemptKey]; setUnsure((all) => without(all, attemptKey)); } // a refusal ends this attempt
      if (!current()) return;
      if (refused) { // a new try is a new request
        setNotice({ ok: false, text: isGroup ? groupRefusal(error) : refusal(error, "That could not be done. Refresh and try again.") });
        await load();
      } else {
        setUnsure((all) => ({ ...all, [attemptKey]: true }));
        setNotice({ ok: false, text: "We could not confirm that. Send it again; it will not be done twice." });
      }
    } finally {
      if (current()) setBusy(false);
    }
  };
  const change = (row, body, key, done, after) => send(`${key}:${row.id}`, (payload) => api.patch(`/lesson-openings/${encodeURIComponent(row.id)}`, payload, requestConfig),
    { version: row.version, ...body }, done, after, row.group === true);

  const publishKey = form.group ? "group-publish" : "publish";
  const updatePublishForm = update => {
    // Keep an unconfirmed group request apart from private work across a switch rollback.
    if (update.group === true && unsure["group-publish"] && attempts.current["group-publish"]) {
      setForm(fromRow(attempts.current["group-publish"]));
    } else {
      setForm(previous => ({ ...previous, ...(update.group === true ? { trainer_user_id: "" } : {}), ...update }));
    }
  };
  const trainerChosen = !trainers || trainers.some(person => person.id === form.trainer_user_id);
  const publishable = (!form.group || groupsEnabled) && (unsure[publishKey] || (ready(form) && trainerChosen));
  const publish = () => send(publishKey, (payload) => api.post("/lesson-openings", payload, requestConfig),
    { ...fields(form), ...(trainers ? { trainer_user_id: form.trainer_user_id } : {}) }, "Published.", () => setForm(BLANK), form.group);
  const stopEditing = (id) => {
    delete attempts.current[`change:${id}`]; // the version it carries makes a later, different change safe
    setUnsure((all) => without(all, `change:${id}`));
    setEditing((all) => without(all, id));
  };
  const save = (id) => { const { base, form: draft } = editing[id]; change(base, changes(base, draft), "change", "Saved.", () => stopEditing(id)); };
  const archive = (row) => change(row, { status: "archived" }, "archive", "Archived. Families no longer see it.", () => setArchiving(null));
  const addDayOff = (row) => {
    const date = daysOff[row.id];
    change(row, { blackout_dates: [...new Set([...(row.blackout_dates || []), date])].sort() }, `day-off-add-${date}`, "Day off added.",
      () => setDaysOff((all) => ({ ...all, [row.id]: "" })));
  };
  const removeDayOff = (row, date) => change(row, { blackout_dates: (row.blackout_dates || []).filter((other) => other !== date) },
    `day-off-remove-${date}`, "Day off removed.");
  // FF-15-R001 standing holds: hold a rider in this opening every week from a date, or record a hold's last week. Both move
  // the opening's version, so they wait while the row's change form is open, as days off do.
  const holdable = (row) => (row.audience?.kind === "riders" ? riders.filter((rider) => (row.audience.rider_ids || []).includes(rider.id)) : riders);
  const holdDraft = (row) => {
    const draft = { starts_on: "", ...(holding[row.id] || {}) };
    const listed = holdable(row);
    return { ...draft, rider_id: listed.some((rider) => rider.id === draft.rider_id) ? draft.rider_id : listed[0]?.id || "" };
  };
  // A hold or end on this row waiting on Send Again may have landed and moved the version, so Change waits for it.
  const holdUnsure = (row) => Boolean(unsure[`hold:${row.id}`]) || (row.commitments || []).some((held) => unsure[`end-hold:${held.id}`]);
  const shownHold = (row) => (unsure[`hold:${row.id}`] && attempts.current[`hold:${row.id}`]) || holdDraft(row);
  const holdChoices = (row) => {
    const shown = shownHold(row);
    const listed = holdable(row);
    return shown.rider_id && !listed.some((rider) => rider.id === shown.rider_id)
      ? [...listed, { id: shown.rider_id, full_name: riderName(shown.rider_id) }] : listed;
  };
  const hold = (row) => {
    const draft = shownHold(row);
    send(`hold:${row.id}`, (payload) => api.post(`/lesson-openings/${encodeURIComponent(row.id)}/commitments`, payload, requestConfig),
      { rider_id: draft.rider_id, starts_on: draft.starts_on }, `Held every week for ${riderName(draft.rider_id)} from ${day(draft.starts_on)}.`,
      () => setHolding((all) => without(all, row.id)));
  };
  const endHold = (held) => {
    const endsOn = ending[held.id];
    send(`end-hold:${held.id}`, (payload) => api.post(`/lesson-standing-commitments/${encodeURIComponent(held.id)}/end`, payload, requestConfig),
      { version: held.version, ends_on: endsOn }, `Hold ended. ${riderName(held.rider_id)} is held until ${day(endsOn)}.`,
      () => setEnding((all) => without(all, held.id)));
  };

  if (locked || hidden) return null;
  return <section className="bg-equine-surface border border-equine-hairline rounded-2xl p-6 mb-6" aria-label="Lesson Openings" data-testid="lesson-openings-editor">
    <h2 className="font-display text-2xl mb-2">Lesson Openings</h2>
    <p className="text-sm text-equine-inkMuted mb-4">{groupsEnabled ? "Publish private lesson times and manage group lesson dates." : "Weekly times families can ask for in Find a lesson time. Nothing is booked until you approve a request."}</p>
    {notice && <p role={notice.ok ? "status" : "alert"} className={notice.ok ? "mb-3 text-equine-ink" : "mb-3 text-equine-clay font-medium"}>{notice.text}</p>}
    {failed ? <div role="alert">Lesson openings could not be loaded. <button className="underline" type="button" onClick={load}>Try Again</button></div>
      : !rows ? <p role="status">Loading lesson openings…</p>
        : rows.length === 0 ? <p>No openings are published.</p>
          : <ul className="space-y-3">
            {rows.map((row) => <li key={row.id} className="border border-equine-hairline rounded-xl p-4" data-testid={`lesson-opening-${row.id}`}>
              <p className="font-medium">{row.group && "Group lesson · "}{WEEKDAYS[row.weekday] ? `${WEEKDAYS[row.weekday]}s` : "Weekly"} at {clock(row.start)} barn time · {row.duration_min} minutes</p>
              <p>{row.trainer_name ? `With ${row.group ? groupName(row.trainer_name, "Trainer") : row.trainer_name} · ` : ""}From {day(row.valid_from)}{row.valid_to ? ` until ${day(row.valid_to)}` : ""}</p>
              {row.group ? <>
                <p className="text-sm text-equine-inkMuted">Capacity {row.capacity} · {plural((row.eligible || []).length, "eligible rider")}
                  {" · "}{row.show_names === true ? "Participant names shown" : "Participant names hidden"}</p>
                {!editing[row.id] && !busy && <GroupLessonRoster key={`${row.id}:${row.version}`} opening={row} requestConfig={requestConfig} capture={capture} />}
              </> : <>
              <p className="text-sm text-equine-inkMuted">
                {row.audience?.kind === "riders" ? `For ${(row.audience.rider_ids || []).map(riderName).join(", ")}` : "For every rider in the barn"}.
                {" "}Offered in Find a lesson time from {plural(row.horizon_days, "day")} ahead until {row.notice_hours ? `${plural(row.notice_hours, "hour")} before` : "it starts"}.
                {row.horizon_days > FAMILY_VIEW_DAYS && ` Find a lesson time looks ${FAMILY_VIEW_DAYS} days ahead today, so later times aren't shown yet.`}
              </p>
              {(row.commitments || []).map((held) => <div key={held.id} className="mt-1" data-testid={`lesson-hold-${held.id}`}>
                <p className="text-sm">Held every week for {riderName(held.rider_id)} from {day(held.starts_on)}{held.ends_on ? ` until ${day(held.ends_on)}` : ""}.</p>
                {(!held.ends_on || unsure[`end-hold:${held.id}`]) && <div className="mt-1">
                  <label className="inline-block"><span className="text-sm text-equine-inkMuted">Hold until</span>
                    <input className="block mt-1" type="date" min={held.starts_on} value={ending[held.id] || ""} disabled={Boolean(unsure[`end-hold:${held.id}`])}
                      onChange={(event) => { const value = event.target.value; setEnding((all) => ({ ...all, [held.id]: value })); }} /></label>
                  <button className="btn-secondary ml-2" type="button"
                    disabled={busy || Boolean(editing[row.id]) || (!unsure[`end-hold:${held.id}`] && !(ending[held.id] && ending[held.id] >= held.starts_on))}
                    onClick={() => endHold(held)}>{unsure[`end-hold:${held.id}`] ? "Send Again" : "End Hold"}</button>
                </div>}
              </div>)}
              {(row.commitments || []).length > 0 && <p className="text-sm text-equine-inkMuted">While a rider holds it, its day, time and length can't change and it can't be archived. Times after a hold's last day open up again.</p>}
              {(holdable(row).length > 0 || unsure[`hold:${row.id}`]) && <fieldset className="mt-3" disabled={Boolean(unsure[`hold:${row.id}`])}>
                <legend className="text-sm text-equine-inkMuted">Hold a rider every week. Only one rider holds it at a time. Other families don't see a held time; the rider's own family sees it under Your Standing Times.</legend>
                <label className="inline-block mt-1"><span className="text-sm text-equine-inkMuted">Rider to hold</span>
                  <select className="block mt-1" value={shownHold(row).rider_id}
                    onChange={(event) => { const value = event.target.value; setHolding((all) => ({ ...all, [row.id]: { ...holdDraft(row), rider_id: value } })); }}>
                    {holdChoices(row).map((rider) => <option key={rider.id} value={rider.id}>{rider.full_name}</option>)}
                  </select></label>
                <label className="inline-block mt-1 ml-2"><span className="text-sm text-equine-inkMuted">Hold from</span>
                  <input className="block mt-1" type="date" min={row.valid_from} max={row.valid_to || undefined} value={shownHold(row).starts_on}
                    onChange={(event) => { const value = event.target.value; setHolding((all) => ({ ...all, [row.id]: { ...holdDraft(row), starts_on: value } })); }} /></label>
              </fieldset>}
              {(holdable(row).length > 0 || unsure[`hold:${row.id}`]) && <button className="btn-secondary mt-2" type="button"
                disabled={busy || Boolean(editing[row.id]) || (!unsure[`hold:${row.id}`] && !(holdDraft(row).rider_id && holdDraft(row).starts_on))}
                onClick={() => hold(row)}>{unsure[`hold:${row.id}`] ? "Send Again" : "Hold Weekly"}</button>}
              </>}
              <div className="mt-3">
                <p className="text-sm text-equine-inkMuted">{row.group
                  ? "A day off blocks joining that date across this trainer’s openings."
                  : <>A day off here hides {row.trainer_name || "this trainer"}'s times that day, and stops new requests for it,
                  across all their openings while this one is active. A request already waiting for that day can't be approved while the day off stands.</>}</p>
                {(row.blackout_dates || []).length > 0 && <ul className="mt-1">
                  {row.blackout_dates.map((date) => <li key={date}>{day(date)} <button className="underline ml-2" type="button" disabled={busy || Boolean(editing[row.id])}
                    aria-label={`Remove day off ${day(date)}`} onClick={() => removeDayOff(row, date)}>Remove</button></li>)}
                </ul>}
                <label className="inline-block mt-1"><span className="sr-only">New day off</span>
                  <input type="date" value={daysOff[row.id] || ""} onChange={(event) => setDaysOff((all) => ({ ...all, [row.id]: event.target.value }))} /></label>
                <button className="btn-secondary ml-2" type="button" disabled={busy || Boolean(editing[row.id]) || !daysOff[row.id] || (row.blackout_dates || []).includes(daysOff[row.id])} onClick={() => addDayOff(row)}>Add Day Off</button>
              </div>
              {editing[row.id] ? <form className="mt-4" aria-label={`Change opening ${row.id}`} onSubmit={(event) => { event.preventDefault(); save(row.id); }}>
                {editing[row.id].base.version !== row.version && <p className="mb-2 text-equine-clay font-medium">This opening has changed since you opened it. Cancel and open it again.</p>}
                <OpeningFields form={editing[row.id].form} riders={riders} frozen={busy || Boolean(unsure[`change:${row.id}`])}
                  onChange={(update) => setEditing((all) => ({ ...all, [row.id]: { ...all[row.id], form: { ...all[row.id].form, ...update } } }))} />
                <button className="btn-primary mt-3" type="submit"
                  disabled={busy || (!unsure[`change:${row.id}`] && (!ready(editing[row.id].form)
                    || Object.keys(changes(editing[row.id].base, editing[row.id].form)).length === 0))}>
                  {unsure[`change:${row.id}`] ? "Send Again" : "Save Changes"}</button>
                <button className="btn-secondary mt-3 ml-2" type="button" disabled={busy} onClick={() => stopEditing(row.id)}>Cancel</button>
              </form>
                : <div className="mt-3">
                  <button className="btn-secondary" type="button" disabled={busy || holdUnsure(row)} onClick={() => setEditing((all) => ({ ...all, [row.id]: { base: row, form: fromRow(row) } }))}>Change</button>
                  {archiving === row.id ? <span className="ml-2">Families will no longer see it, and its days off stop applying.
                    <button className="btn-primary ml-2" type="button" disabled={busy} onClick={() => archive(row)}>Archive It</button>
                    <button className="btn-secondary ml-2" type="button" onClick={() => setArchiving(null)}>Keep It</button></span>
                    : <button className="btn-secondary ml-2" type="button" onClick={() => setArchiving(row.id)}>Archive</button>}
                </div>}
            </li>)}
          </ul>}
    {(!form.group || groupsEnabled) && <form className="mt-6" aria-label="Publish an Opening" onSubmit={(event) => { event.preventDefault(); publish(); }}>
      <h3 className="font-display text-xl mb-2">Publish an Opening</h3>
      {trainers && trainers.length === 0 && <p className="text-sm text-equine-inkMuted mb-2">No trainers are listed for this barn yet.</p>}
      <OpeningFields form={form} riders={riders} trainers={trainers} chooseType={groupsEnabled} frozen={busy || Boolean(unsure[publishKey])}
        onChange={updatePublishForm} />
      <button className="btn-primary mt-3" type="submit" disabled={busy || !publishable}>{unsure[publishKey] ? "Send Again" : "Publish"}</button>
    </form>}
  </section>;
}
