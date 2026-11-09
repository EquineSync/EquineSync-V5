import React, { useRef, useState } from "react";
import { api } from "../lib/api";
import { StatusPill } from "./Primitives";

// FF-19-R007 (FACILITY_FEATURES=arena_resources): a weekly booking is checked date by date before anyone books it.
// The server reads each date in the barn's timezone and runs it through the conflict check a single booking gets.
// Nothing is saved, and saving a series is not available. Other bookings are counted here, never named: the board
// is where a date is opened, and only for the people who may see it.
const DAYS = [["Mon", 0], ["Tue", 1], ["Wed", 2], ["Thu", 3], ["Fri", 4], ["Sat", 5], ["Sun", 6]];
const BLANK = { arena_name: "", start_time: "", end_time: "", riders: "", weekdays: [], start_date: "", until_date: "", fold: "" };
const WEEKDAY = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday", "Saturday", "Sunday"];

const plural = (n, word) => `${n} ${word}${n === 1 ? "" : "s"}`;

// Messages the server writes for people (an object with a message) are shown; its bare strings name its own
// fields, so they become plain words here.
const detailText = (err) => {
  const detail = err?.response?.data?.detail;
  if (detail && typeof detail === "object" && typeof detail.message === "string") return detail.message;
  if (err?.response?.status === 404) return "This check isn't available right now. Refresh the page.";
  if (err?.response?.status === 422) return "Check the times, the dates and the days, then try again.";
  if (err?.response?.status === 409) return "Too many bookings fall on these dates to check here. Open the dates on the board instead.";
  return "The dates could not be checked. Try again.";
};
const DATE = /^\d{4}-\d{2}-\d{2}$/;

// "2026-11-02" read as a calendar date, never as midnight UTC, so the weekday is the barn's own.
const dayLabel = (iso) => {
  const [y, m, d] = String(iso).split("-").map(Number);
  if (!y || !m || !d) return String(iso);
  const weekday = (new Date(Date.UTC(y, m - 1, d)).getUTCDay() + 6) % 7;
  return `${WEEKDAY[weekday]} ${iso}`;
};

// Why a date would not save, in words. The server's would_save decides; this only explains it.
const reviewText = (conflict, riders) => {
  const overlaps = Array.isArray(conflict?.overlaps) ? conflict.overlaps.length : 0;
  const capacity = conflict?.capacity;
  if (conflict?.reason === "times_unknown") return "A booking in this arena that day has times that can't be read, so it may overlap.";
  if (conflict?.reason === "capacity_not_configured") return `Shares the arena with ${plural(overlaps, "booking")}, but this arena has no limit set.`;
  if (capacity?.requires_review && capacity.limit) {
    // Without a count the limit can't be checked. Whether another booking there is allowed depends on the arena's
    // mode, which this result doesn't carry, so it is named as present, not as the problem.
    if (capacity.unknown_count && !riders) {
      return overlaps
        ? `${overlaps === 1 ? "Another booking is" : `${overlaps} other bookings are`} here at this time. Enter how many riders to check against this arena's limit of ${capacity.limit}.`
        : `This arena allows ${capacity.limit} at once. Enter how many riders to check against it.`;
    }
    return capacity.unknown_count
      ? `Some bookings here don't say how many riders, so the limit of ${capacity.limit} can't be checked.`
      : `${capacity.peak_count} at once would be over this arena's limit of ${capacity.limit}.`;
  }
  if (overlaps) return `Overlaps ${plural(overlaps, "booking")} in this arena.`;
  return "This date needs review before it is booked.";
};

export function occurrenceStatus(row, riders = null) {
  const local = row?.local_time || {};
  const edges = [local.start, local.end];
  if (edges.includes("nonexistent")) return { tone: "critical", label: "Time doesn't exist", text: "The clocks skip this time on this date. Choose another time." };
  if (edges.includes("ambiguous")) return { tone: "critical", label: "Time happens twice", text: "The clocks go back on this date. Say whether you mean the earlier or later time." };
  if (edges.includes("unreadable")) return { tone: "critical", label: "Time unreadable", text: "Enter the start and end as hours and minutes." };
  if (local.order) return { tone: "critical", label: "Ends before it starts", text: "Once the clock change is counted, this booking ends before it starts." };
  const conflict = row?.conflict || {};
  if (row?.would_save === true) {
    const overlaps = Array.isArray(conflict.overlaps) ? conflict.overlaps.length : 0;
    return { tone: "success", label: "Would save", text: overlaps
      ? `Shares the arena with ${plural(overlaps, "booking")}, which this arena allows.`
      : "No other booking in this arena at this time." };
  }
  return { tone: "warning", label: "Needs review", text: reviewText(conflict, riders) };
}

export default function ArenaRecurrencePreview({ arenas = [] }) {
  const [form, setForm] = useState(BLANK);
  const [result, setResult] = useState(null);
  const [error, setError] = useState("");
  const [checking, setChecking] = useState(false);
  const seq = useRef(0);  // only the newest check is shown: an older answer arriving last is dropped

  // A result answers the fields it was asked with, so changing any field clears it.
  const edit = (patch) => { seq.current += 1; setForm((f) => ({ ...f, ...patch })); setResult(null); setError(""); setChecking(false); };
  const toggleDay = (day) => edit({ weekdays: form.weekdays.includes(day) ? form.weekdays.filter((d) => d !== day) : [...form.weekdays, day].sort() });

  const check = async (event) => {
    event.preventDefault();
    if (!form.weekdays.length) { setError("Choose at least one day of the week."); return; }
    // ISO dates compare as text; the server checks again, but its wording names its own fields.
    if (!DATE.test(form.start_date) || !DATE.test(form.until_date)) { setError("Enter the From and Until dates in full."); return; }
    if (form.until_date < form.start_date) { setError("The last date is before the first. Check the From and Until dates."); return; }
    // Times as HH:MM compare as text. A booking runs within one day, so it must end after it starts.
    if (form.end_time <= form.start_time) { setError("The booking ends before it starts. Check Starts and Ends."); return; }
    const mine = ++seq.current;
    setChecking(true);
    setError("");
    setResult(null);
    const fold = form.fold || null;
    try {
      const { data } = await api.post("/arena-resources/recurrence-preview", {
        arena_name: form.arena_name.trim(), start_time: form.start_time, end_time: form.end_time,
        capacity_count: form.riders === "" ? null : Number(form.riders),
        weekdays: form.weekdays, start_date: form.start_date, until_date: form.until_date,
        start_fold: fold, end_fold: fold,
      });
      if (mine !== seq.current) return;
      setResult(data && Array.isArray(data.occurrences)
        ? { ...data, riders: form.riders === "" ? null : Number(form.riders) }
        : null);
      if (!data || !Array.isArray(data.occurrences)) setError("The dates could not be checked. Try again.");
    } catch (err) {
      if (mine === seq.current) setError(detailText(err));
    } finally {
      if (mine === seq.current) setChecking(false);
    }
  };

  const rows = result?.occurrences || [];
  const saving = rows.filter((row) => row.would_save === true).length;
  const attention = rows.length - saving;
  const summary = rows.length === 0
    ? "No dates in that range fall on the days chosen."
    : `${plural(rows.length, "date")}: ${saving} would save, ${attention} ${attention === 1 ? "needs" : "need"} attention.`;

  return (
    <section className="mt-5 pt-4 border-t border-equine-hairline" data-testid="arena-recurrence-preview" aria-labelledby="arena-recurrence-title">
      <h3 id="arena-recurrence-title" className="label-eyebrow-muted mb-1">Check a weekly booking</h3>
      <p className="text-[12.5px] text-equine-inkMuted mb-3">
        See each date before booking it: whether the time exists that day and what it would overlap. Nothing is saved.
      </p>
      <form onSubmit={check} className="flex flex-wrap items-end gap-2" data-testid="arena-recurrence-form">
        <label className="text-[12px] text-equine-inkMuted">Arena to check
          <input className="input block" list="arena-recurrence-arenas" value={form.arena_name} required maxLength={80}
            onChange={(e) => edit({ arena_name: e.target.value })} />
          <datalist id="arena-recurrence-arenas">{arenas.map((name) => <option key={name} value={name} />)}</datalist>
        </label>
        <label className="text-[12px] text-equine-inkMuted">Starts
          <input className="input block" type="time" value={form.start_time} required onChange={(e) => edit({ start_time: e.target.value })} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">Ends
          <input className="input block" type="time" value={form.end_time} required onChange={(e) => edit({ end_time: e.target.value })} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">Riders
          <input className="input block w-24" type="number" min={1} max={200} value={form.riders} placeholder="Not set"
            onChange={(e) => edit({ riders: e.target.value })} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">From
          <input className="input block" type="date" value={form.start_date} required onChange={(e) => edit({ start_date: e.target.value })} />
        </label>
        <label className="text-[12px] text-equine-inkMuted">Until
          <input className="input block" type="date" value={form.until_date} required onChange={(e) => edit({ until_date: e.target.value })} />
        </label>
        <fieldset className="text-[12px] text-equine-inkMuted">
          <legend>Days</legend>
          <div className="flex flex-wrap gap-2 mt-1">
            {DAYS.map(([label, day]) => (
              <label key={day} className="inline-flex items-center gap-1 text-equine-ink">
                <input type="checkbox" aria-label={WEEKDAY[day]} checked={form.weekdays.includes(day)} onChange={() => toggleDay(day)} />{label}
              </label>
            ))}
          </div>
        </fieldset>
        <label className="text-[12px] text-equine-inkMuted">If a time happens twice
          <select className="input block" value={form.fold} onChange={(e) => edit({ fold: e.target.value })}>
            <option value="">Not chosen: those dates are flagged</option>
            <option value="earlier">The earlier one</option>
            <option value="later">The later one</option>
          </select>
        </label>
        <button type="submit" className="btn-secondary" disabled={checking}>{checking ? "Checking..." : "Check these dates"}</button>
        {error && <div className="w-full text-[13px] text-equine-clay" role="alert">{error}</div>}
      </form>
      <p className="sr-only" role="status" aria-live="polite">{result ? summary : ""}</p>
      {result && (
        <div className="mt-4" data-testid="arena-recurrence-result">
          <p className="text-[13px] text-equine-ink" data-testid="arena-recurrence-summary">
            {summary}{" "}Times are {result.timezone}{result.timezone_configured ? "" : " (barn timezone not set; using the default)"}.
          </p>
          {rows.some((row) => row.resource_configured === false) && (
            <p className="text-[13px] text-equine-clay mt-1" data-testid="arena-recurrence-unconfigured">
              {form.arena_name.trim()} isn't set up as an arena here, so it has no booking mode or limit from the barn. Check the name, or set it up above.
            </p>
          )}
          {result.truncated && (
            <p className="text-[13px] text-equine-clay mt-1" data-testid="arena-recurrence-truncated">
              Only the first {result.preview_limit} dates are shown. Shorten the range to check the rest.
            </p>
          )}
          <ul className="mt-3 space-y-2">
            {rows.map((row) => {
              const status = occurrenceStatus(row, result.riders);
              return (
                <li key={row.date} className="flex flex-wrap items-center gap-2 text-[13px]" data-testid={`arena-recurrence-${row.date}`}>
                  <span className="text-equine-ink font-medium min-w-[10rem]">{dayLabel(row.date)}</span>
                  <StatusPill tone={status.tone}>{status.label}</StatusPill>
                  <span className="text-equine-inkMuted">{status.text}</span>
                </li>
              );
            })}
          </ul>
          <p className="text-[12.5px] text-equine-inkMuted mt-3">Nothing was saved. Book each date on the board; saving a weekly series isn't available yet.</p>
        </div>
      )}
    </section>
  );
}
