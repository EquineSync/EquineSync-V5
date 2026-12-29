import React, { useRef, useState } from "react";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { api } from "../lib/api";
import { barnTime } from "../lib/barnTime";
import { groupChoices, groupName } from "../lib/groupLessonNames";
import { newRequestId } from "../lib/lessonReview";

const GROUPS = "/my-lessons/group-lessons";
const dayPattern = /^\d{4}-\d{2}-\d{2}$/;
const count = value => Number.isSafeInteger(value) && value >= 0;
const id = value => typeof value === "string" && value.length > 0;
const occurrence = row => JSON.stringify([row.opening_id, row.date]);
const knownRefusals = {
  STUDENT_WORKFLOW_BLOCKED: "This rider’s guardian or lesson consent setup needs review before they can join.",
  rider_busy: "This rider already has a scheduling conflict at that time.",
  trainer_busy: "The trainer is unavailable at that time.",
  "Safety Stop blocks lesson/training participation": "A Safety Stop currently prevents this rider from joining. Contact your trainer.",
  group_full: "That group date just filled. Check the waitlist below.",
  group_not_full: "A place has opened. Check the date to join.",
  group_already_joined: "This rider is already booked for that date.",
  group_already_waitlisted: "This rider already has a place on the waitlist.",
  group_waitlist_booked: "The waitlist entry became a booking. Refresh your schedule to see the lesson.",
  group_waitlist_pending: "The waiting riders have priority for the open place.",
  group_not_started: "This rider’s eligibility has not started yet.",
  outside_limits: "This date is outside the joining window.",
  blackout: "The trainer has blocked out this date.",
};
function availableDates(dates, entries, riderId, zone) {
  const rows = new Map();
  for (const row of dates) {
    if (row.for_rider_ids.includes(riderId) || row.joined_rider_ids.includes(riderId) || row.joining_from?.[riderId]) {
      rows.set(occurrence(row), { ...row, label: `${barnTime(row.start_time, zone)} · ${groupName(row.trainer_name, "Trainer")}` });
    }
  }
  for (const wait of entries.filter(row => row.rider_id === riderId)) {
    const key = occurrence(wait);
    // An entry can still be withdrawn after the joining window or the trainer's eligibility list changes.
    const row = rows.get(key) || { opening_id: wait.opening_id, date: wait.date, label: `${wait.date} · Waitlist` };
    rows.set(key, { ...row, wait });
  }
  const choices = [...rows.values()].sort((a, b) => a.date.localeCompare(b.date) || a.label.localeCompare(b.label));
  const labels = new Set();
  const duplicates = new Set();
  for (const row of choices) {
    if (labels.has(row.label)) duplicates.add(row.label);
    labels.add(row.label);
  }
  return choices.map(row => duplicates.has(row.label) ? { ...row, label: `${row.label} · Group ${row.opening_id}` } : row);
}

export default function FamilyGroupLessons({ riders, zone, onBooked, onSchedule, attempts }) {
  const [open, setOpen] = useState(false);
  const [view, setView] = useState(null);
  const [failed, setFailed] = useState(false);
  const [unavailable, setUnavailable] = useState(false);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [riderId, setRiderId] = useState("");
  const [search, setSearch] = useState("");
  const [selected, setSelected] = useState("");
  const sending = useRef(false);
  const reads = useRef(0);
  const { capture, requestConfig, locked } = useOperationalContext(() => setView(null));

  const load = async () => {
    const current = capture();
    const read = ++reads.current;
    setFailed(false); setView(null);
    try {
      // An unavailable discovery service must not hold up withdrawal from a known waitlist.
      const config = { ...requestConfig, timeout: 10000 };
      const [times, queue] = await Promise.allSettled([api.get(GROUPS, config), api.get(GROUPS + "/waitlist", config)]);
      if (!current() || read !== reads.current) return;
      for (const response of [times, queue]) {
        if (response.status === "rejected" && [403, 404].includes(response.reason?.response?.status)) {
          setUnavailable(true); return;
        }
      }
      const entries = queue.value?.data?.entries;
      if (!Array.isArray(entries) || !entries.every(row => row && id(row.id) && id(row.rider_id) && id(row.opening_id)
        && dayPattern.test(row.date) && row.status === "waiting")) throw new Error("Invalid waitlist data");
      const offered = times.value?.data?.dates;
      const readable = Array.isArray(offered) && offered.every(row => row && id(row.opening_id) && dayPattern.test(row.date)
        && typeof row.start_time === "string" && Number.isFinite(Date.parse(row.start_time))
        && count(row.duration_min) && count(row.places_left) && count(row.capacity) && row.places_left <= row.capacity
        && Array.isArray(row.for_rider_ids) && row.for_rider_ids.every(id)
        && Array.isArray(row.joined_rider_ids) && row.joined_rider_ids.every(id)
        && (row.joining_from == null || (typeof row.joining_from === "object" && !Array.isArray(row.joining_from)
          && Object.values(row.joining_from).every(value => typeof value === "string" && dayPattern.test(value)))));
      const dates = readable ? offered : [];
      // A fresh read can establish the outcome of a lost response. A later action starts a new attempt.
      for (const [key, attempt] of attempts.current) {
        const waiting = entries.some(row => row.rider_id === attempt.riderId && occurrence(row) === attempt.dateKey);
        const joined = dates.some(row => occurrence(row) === attempt.dateKey && row.joined_rider_ids.includes(attempt.riderId));
        if ((attempt.action === "wait" && waiting) || (attempt.action === "leave" && !entries.some(row => row.id === attempt.entryId))
          || (attempt.action === "join" && joined)) attempts.current.delete(key);
      }
      setView({ dates, entries, datesFailed: !readable });
    } catch (error) {
      if (!current() || read !== reads.current) return;
      if ([403, 404].includes(error?.response?.status)) setUnavailable(true);
      else setFailed(true);
    }
  };
  const switchRider = value => { setRiderId(value); setSelected(""); setNotice(null); };
  const toggle = () => {
    if (open) { reads.current++; setView(null); setNotice(null); }
    else load();
    setOpen(!open);
  };
  const directory = riders.map(rider => ({ id: rider.id, full_name: rider.name }));
  const choices = groupChoices(directory, search);
  const selectedRider = directory.length === 1 ? directory[0].id : riderId;
  const dates = view ? availableDates(view.dates, view.entries, selectedRider, zone) : [];
  const row = dates.find(item => occurrence(item) === selected);
  const joined = row?.joined_rider_ids?.includes(selectedRider);
  const startsOn = row?.joining_from?.[selectedRider];
  const send = async action => {
    if (!row || !selectedRider || sending.current) return;
    const current = capture();
    if (!current()) return;
    const withdraw = action === "leave";
    const key = JSON.stringify([selectedRider, selected, action, withdraw ? row.wait.id : null]);
    const requestId = attempts.current.get(key)?.requestId || newRequestId();
    attempts.current.set(key, { requestId, riderId: selectedRider, dateKey: selected, action, entryId: row.wait?.id });
    const url = withdraw ? `${GROUPS}/waitlist/${encodeURIComponent(row.wait.id)}/withdraw`
      : GROUPS + (action === "join" ? "/join" : "/waitlist");
    const body = withdraw ? { request_id: requestId }
      : { request_id: requestId, opening_id: row.opening_id, date: row.date, rider_id: selectedRider };
    sending.current = true; setBusy(true); setNotice(null);
    try {
      const { data } = await api.post(url, body, requestConfig);
      if (!current()) return;
      if (data?.opening_id !== row.opening_id || data.date !== row.date || data.rider_id !== selectedRider
        || (action === "join" ? !id(data.lesson_id) : !id(data.id) || data.status !== (withdraw ? "withdrawn" : "waiting"))
        || (withdraw && data.id !== row.wait.id)) throw new Error("Unconfirmed response");
      // A subsequent re-enrollment after a withdrawal is a distinct intent.
      attempts.current.delete(key);
      if (withdraw) attempts.current.delete(JSON.stringify([selectedRider, selected, "wait", null]));
      if (action === "join") {
        onBooked({ lesson_id: data.lesson_id, opening_id: row.opening_id, date: row.date, rider_id: selectedRider });
        return;
      }
      setNotice({ text: withdraw ? "Waitlist withdrawal confirmed." : "Waitlist request confirmed." });
      await load();
    } catch (error) {
      if (!current()) return;
      if (error?.response?.status >= 400 && error.response.status < 500) {
        attempts.current.delete(key);
        const detail = error.response.data?.detail;
        const known = typeof detail === "string" ? detail : detail?.code;
        setNotice({ failed: true, text: Object.prototype.hasOwnProperty.call(knownRefusals, known)
          ? knownRefusals[known] : "This action is unavailable. Check the updated dates." });
        await load();
      } else {
        setNotice({ failed: true, text: "The outcome could not be confirmed. Repeat the same action to check it safely." });
      }
    } finally { sending.current = false; if (current()) setBusy(false); }
  };
  if (locked || unavailable) return null;
  return <section className="bg-equine-surface border border-equine-hairline rounded-2xl p-4 mb-4" aria-label="Group lessons">
    <button type="button" className="btn-secondary" aria-expanded={open} disabled={busy} onClick={toggle}>Find group lessons</button>
    {open && <div className="mt-3 space-y-3">
      <button type="button" className="underline" disabled={busy} onClick={() => { setNotice(null); load(); }}>Refresh group lessons</button>
      {notice && <p role={notice.failed ? "alert" : "status"}>{notice.text}</p>}
      {failed ? <p role="alert">Group lessons could not be loaded. Refresh to try again.</p>
        : !view ? <p role="status">Loading group lessons…</p> : <>
          {view.datesFailed && <p role="alert">Available dates could not be loaded. You can still leave an existing waitlist.</p>}
          {directory.length > 1 && <div>
            {groupChoices(directory, "").some(choice => choice.ambiguous) && <label className="block mb-2">Find your rider
              <input type="search" value={search} disabled={busy} className="block mt-1 w-full"
                onChange={event => { setSearch(event.target.value); switchRider(""); }} />
              <span className="text-sm text-equine-inkMuted">For matching names, enter a full name or exact rider reference.</span>
            </label>}
            <label className="block">Rider<select className="block mt-1 w-full" value={selectedRider} disabled={busy}
              onChange={event => switchRider(event.target.value)}>
              <option value="">Choose a rider</option>
              {choices.map(choice => <option key={choice.id} disabled={choice.ambiguous} value={choice.id}>{choice.label}</option>)}
            </select></label>
          </div>}
          {selectedRider && (dates.length ? <label className="block">Group lesson date
            <select className="block mt-1 w-full" value={row ? selected : ""} disabled={busy}
              onChange={event => { setSelected(event.target.value); setNotice(null); }}>
              <option value="">Choose a date</option>
              {dates.map(item => <option key={occurrence(item)} value={occurrence(item)}>{item.label}</option>)}
            </select></label> : <p>{view.datesFailed ? "No waiting entries for this rider." : "No group dates or waitlist entries are available for this rider."}</p>)}
          {row && <div className="border-t border-equine-hairline pt-3 space-y-2">
            {row.trainer_name && <p className="break-words">With {groupName(row.trainer_name, "Trainer")}</p>}
            {count(row.places_left) && <p>{row.duration_min} minutes · {row.places_left} of {row.capacity} places available</p>}
            {joined ? <><p>Booked</p><button type="button" className="underline" onClick={() => onSchedule(selectedRider)}>View my schedule</button></>
              : row.wait ? <><p>On the waitlist</p><button type="button" className="btn-secondary" disabled={busy}
                onClick={() => send("leave")}>Leave waitlist</button>
                {row.places_left > 0 && row.for_rider_ids?.includes(selectedRider) && <button type="button" className="btn-primary ml-2"
                  disabled={busy} onClick={() => send("join")}>Join lesson</button>}</>
              : startsOn ? <p>You can join from {startsOn}.</p>
              : row.places_left > 0 ? <button type="button" className="btn-primary" disabled={busy} onClick={() => send("join")}>Join lesson</button>
                : <><p>This lesson is full. If a place opens more than two hours before the start, your rider may be booked automatically.</p>
                  <button type="button" className="btn-secondary" disabled={busy} onClick={() => send("wait")}>Join waitlist</button></>}
          </div>}
        </>}
    </div>}
  </section>;
}
