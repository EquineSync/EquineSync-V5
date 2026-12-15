/**
 * Rider health, one ride (FF-48-R005 PR C): the ride draft, the rider's corrections, what the device reported it may
 * read, and the rider's private save. Rendered by RiderHealth.jsx; behind AI_FEATURES=rider_health like the page.
 *
 * - The draft is built in code from the rider's own readings (no model; core/rider_health.ride_draft). It is an
 *   observation, never proof that a ride happened or a judgement about the rider, and every figure says what it came
 *   from.
 * - Corrections keep the recorded times: each one is kept with the times before and after and the reason, and the
 *   ride uses them in order (core/rider_health.correct_session).
 * - Saving keeps the draft the rider read in their own rider-health store, nowhere else (lead, 15 Nov 2026). A draft
 *   that changed since it was read is refused, and the page reads it again.
 * - Adults only at launch (founder L20, 2026-11-19T05:51:45Z): the server refuses anyone else, and the page says so
 *   without naming any other person.
 * Every write carries a request id, kept for a retry of the same change (in the page's memory, so a retry after
 * Cancel or closing the ride still reuses it), so a change is never made twice.
 */
import React, { useEffect, useRef, useState } from "react";
import { api, fmtDate, fmtTime } from "../lib/api";
import { LABEL, TYPES, deviceName, duration, listWords, newRequestId, readingWords, secondsBetween } from "../lib/riderHealthWords";

// A refusal the server answered with: nothing was written (core/rider_health.py codes), so each says what to do.
const REFUSALS = {
  rider_health_guardian_consent_unavailable: "Correcting and saving rides is for adults only for now.",
  rider_health_account_unavailable: "This account cannot correct or save rides.",
  rider_health_consent_required: "Ride sessions are off, so rides cannot be corrected or saved now.",
  rider_health_draft_changed: "The ride changed since you read it. Check it again, then save.",
  rider_health_session_deleted: "This ride was deleted. Nothing of it is kept.",
  rider_health_session_unavailable: "This ride is no longer here.",
  rider_health_session_open: "This ride is still recording. It can be corrected and saved once it ends.",
  rider_health_session_changed: "The ride changed while you were correcting it. Check its times, then correct it again.",
  rider_health_correction_out_of_bounds:
    "A part of the ride has to stay inside the ride and not overlap another part, and the ride has to keep every part.",
  rider_health_bad_correction_time: "The end has to be after the start.",
  rider_health_correction_reason: "Say why the times are being corrected.",
  rider_health_correction_limit: "This ride has as many corrections as it can keep.",
  rider_health_segment_unavailable: "That part of the ride is no longer here. Check the ride, then correct it again.",
};
// Refusals that mean the form's times are out of date: the form closes and the ride is read again.
const STALE = new Set(["rider_health_session_changed", "rider_health_segment_unavailable", "rider_health_session_open"]);
// No answer, or one without a known refusal: the write may have landed, so never claim that nothing changed.
const UNSURE = "No clear answer came back, so this may not have gone through. Try again: the same change is never made twice.";

function refusalCode(error) {
  const detail = error?.response?.data?.detail;
  return detail && typeof detail === "object" && !Array.isArray(detail) ? detail.code : null;
}

function refusalWords(error) {
  return REFUSALS[refusalCode(error)] || UNSURE;
}

const PERMISSION_WORDS = { granted: "allowed", denied: "not allowed", not_determined: "not asked yet" };

// datetime-local works in the rider's own time; the server stores and compares UTC.
function toLocalInput(iso) {
  if (!iso) return "";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return "";
  const p = (n) => String(n).padStart(2, "0");
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}T${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
}

function fromLocalInput(value) {
  if (!value) return null;
  const d = new Date(value);
  return Number.isNaN(d.getTime()) ? null : d.toISOString();
}

function timeWords(iso) {
  return iso ? fmtTime(iso) : "no end";
}

/** What the device last said EquineSync may read, per type. A device setting, never the rider's consent. A report
 * names no device (core/rider_health.report_permissions), so none is named here. */
export function DevicePermissions({ ride }) {
  const latest = ride?.source_permissions?.latest || {};
  if (!Object.keys(latest).length) return null;
  return (
    <div className="mt-3" data-testid="rider-health-permissions">
      <p className="text-[13.5px] text-equine-ink">What your device reported EquineSync may read:</p>
      <ul className="text-[13px] text-equine-ink mt-1 space-y-0.5">
        {TYPES.map((t) => (
          <li key={t.key}>{t.label}: {PERMISSION_WORDS[latest[t.key]?.status] || "not reported"}</li>
        ))}
      </ul>
      <p className="text-[12.5px] text-equine-inkMuted mt-1">
        This is a setting on your device, separate from your choices above.
      </p>
    </div>
  );
}

/** Readings that came with a device confidence: how many, and the lowest. Plain numbers, nothing interpreted. */
export function confidenceOf(readingsByType) {
  const values = Object.values(readingsByType || {}).flat().map((r) => r.confidence).filter((c) => c != null);
  return values.length ? { count: values.length, lowest: Math.min(...values) } : null;
}

function partNumber(ride, segmentId) {
  const at = (ride.segments || []).findIndex((s) => s.id === segmentId);
  return at >= 0 ? `Part ${at + 1}` : "A part of the ride";
}

function Corrections({ ride }) {
  const list = ride.corrections || [];
  if (!list.length) return null;
  return (
    <div className="mt-3" data-testid="rider-health-corrections">
      <p className="text-[13.5px] text-equine-ink font-medium">Your corrections</p>
      <p className="text-[12.5px] text-equine-inkMuted">The times your device recorded are kept. The ride uses your corrections, in order.</p>
      <ul className="text-[13px] text-equine-ink mt-1 space-y-1">
        {list.map((c) => (
          <li key={c.id}>
            {c.target === "session" ? "The whole ride" : partNumber(ride, c.segment_id)}: {timeWords(c.after?.started_at)} to{" "}
            {timeWords(c.after?.ended_at)} (was {timeWords(c.before?.started_at)} to {timeWords(c.before?.ended_at)}). Why:{" "}
            {c.reason}. Corrected {fmtDate(c.created_at)}, {fmtTime(c.created_at)}.
          </li>
        ))}
      </ul>
    </div>
  );
}

// A time the rider left as it was goes back exactly as stored: the input holds whole seconds, the server may hold
// fractions, and its bounds compare the stored strings.
function sent(input, stored) {
  return stored && input === toLocalInput(stored) ? stored : fromLocalInput(input);
}

function CorrectForm({ ride, pending, onSaved, onStale, onUnsure, onCancel }) {
  const effective = ride.effective || { started_at: ride.started_at, ended_at: ride.ended_at, segments: [] };
  // Numbered as recorded, as the table and the corrections list number them, with the times now in use.
  const parts = (ride.segments || []).map((s) => (effective.segments || []).find((e) => e.id === s.id) || s);
  const timesOf = (target) => {
    const item = target === "session" ? effective : parts.find((s) => s.id === target) || {};
    return { start: toLocalInput(item.started_at), end: toLocalInput(item.ended_at),
             storedStart: item.started_at || null, storedEnd: item.ended_at || null };
  };
  const [target, setTarget] = useState("session");
  const [times, setTimes] = useState(() => timesOf("session"));
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [error, setError] = useState(null);
  const first = useRef(null);
  useEffect(() => { first.current?.focus(); }, []);
  // Each correction's own request id, by ride and exact change: a retry of that correction keeps it whatever else is
  // tried in between (CodeRabbit on #1629), and a different correction gets its own.
  const memory = (key) => `correct:${ride.id}:${key}`;

  const choose = (value) => { setTarget(value); setTimes(timesOf(value)); setError(null); };
  const submit = async () => {
    const started = sent(times.start, times.storedStart);
    const ended = sent(times.end, times.storedEnd);
    if (!started || !ended) { setError("Enter a start and an end."); return; }
    if (new Date(ended) <= new Date(started)) { setError("The end has to be after the start."); return; }
    const body = { target: target === "session" ? "session" : "segment", segment_id: target === "session" ? null : target,
                   started_at: started, ended_at: ended, reason: reason.trim() };
    // Times compared as instants: a landed correction pre-fills in the server's spelling ("+00:00"), the browser
    // writes "Z", and a retry of the same change must still find its id.
    const key = JSON.stringify({ ...body, started_at: Date.parse(started), ended_at: Date.parse(ended) });
    const id = pending.get(memory(key)) || newRequestId();
    pending.set(memory(key), id);
    setBusy(true);
    setError(null);
    try {
      await api.post(`/rider-health/sessions/${encodeURIComponent(ride.id)}/corrections`, { request_id: id, ...body });
      pending.delete(memory(key));
      onSaved();
    } catch (e) {
      const code = refusalCode(e);
      if (STALE.has(code)) { onStale(refusalWords(e)); return; }
      setError(refusalWords(e));
      if (!REFUSALS[code]) onUnsure(); // it may have landed: read the ride again so the list of corrections shows
    } finally {
      setBusy(false);
    }
  };
  return (
    <div className="mt-3 rounded-lg border border-equine-hairline bg-equine-card px-3 py-3" role="group"
      aria-labelledby="rider-health-correct-title" data-testid="rider-health-correct">
      <p id="rider-health-correct-title" className="text-[13.5px] text-equine-ink font-medium">Correct the times</p>
      <p className="text-[12.5px] text-equine-inkMuted">Your times are kept with the recorded ones, which never change.</p>
      <div className="mt-2 grid gap-2 sm:grid-cols-2">
        <label className="text-[13px] text-equine-ink sm:col-span-2">What to correct
          <select ref={first} className="input-field w-full mt-1" value={target} onChange={(e) => choose(e.target.value)}>
            <option value="session">The whole ride</option>
            {parts.map((s, i) => (
              <option key={s.id} value={s.id}>Part {i + 1} ({timeWords(s.started_at)} to {timeWords(s.ended_at)})</option>
            ))}
          </select>
        </label>
        <label className="text-[13px] text-equine-ink">Start
          <input type="datetime-local" step="1" className="input-field w-full mt-1" value={times.start}
            onChange={(e) => setTimes((t) => ({ ...t, start: e.target.value }))} />
        </label>
        <label className="text-[13px] text-equine-ink">End
          <input type="datetime-local" step="1" className="input-field w-full mt-1" value={times.end}
            onChange={(e) => setTimes((t) => ({ ...t, end: e.target.value }))} />
        </label>
        <label className="text-[13px] text-equine-ink sm:col-span-2">Why
          <textarea className="input-field w-full mt-1" rows={2} maxLength={300} value={reason}
            aria-describedby={`rider-health-why-${ride.id}`} onChange={(e) => setReason(e.target.value)} />
        </label>
        <p id={`rider-health-why-${ride.id}`} className="text-[12.5px] text-equine-inkMuted sm:col-span-2">
          A reason is needed to save a correction.
        </p>
      </div>
      {error && <p className="text-[13.5px] text-equine-clay mt-2" role="alert">{error}</p>}
      <div className="flex gap-2 mt-2">
        <button type="button" className="btn-primary text-sm" disabled={busy || !reason.trim()} onClick={submit}>
          {busy ? "Saving…" : "Save the correction"}
        </button>
        <button type="button" className="btn-secondary text-sm" disabled={busy} onClick={onCancel}>Cancel</button>
      </div>
    </div>
  );
}

function DraftFigures({ draft }) {
  const f = draft.fields || {};
  const value = (name) => f[name]?.value;
  const start = value("started_at");
  const end = value("ended_at");
  const sameDay = start && end && fmtDate(start) === fmtDate(end);
  const gaps = value("missing_segments") || [];
  const openParts = f.moving_seconds?.provenance?.open_segments || 0;
  const hr = value("heart_rate");
  const ae = value("active_energy");
  const cut = (name) => (f[name]?.provenance?.readings_cut ? " (the first readings of this very long ride only)" : "");
  const corrected = Boolean(f.started_at?.provenance?.corrected);
  return (
    <>
      <ul className="mt-2 space-y-0.5 text-[13.5px] text-equine-ink">
        <li>Start: {timeWords(start)}</li>
        <li>End: {timeWords(end)}{end && !sameDay ? ` on ${fmtDate(end)}` : ""}</li>
        <li>Length: {duration(value("duration_seconds"))}</li>
        <li>Moving: {duration(value("moving_seconds"))}
          {openParts > 0 ? ` (${openParts} ${openParts === 1 ? "part has" : "parts have"} no end time and ${openParts === 1 ? "is" : "are"} not counted)` : ""}</li>
        <li>Pauses: {value("pauses") ?? 0}
          {gaps.length ? ` (${gaps.map((g) => duration(secondsBetween(g.from, g.to))).join("; ")})` : ""}</li>
        {hr && <li>Heart rate: lowest {hr.min}, average {hr.mean}, highest {hr.max} beats per minute, from{" "}
          {readingWords(f.heart_rate.provenance?.readings ?? hr.count)}{cut("heart_rate")}</li>}
        {ae && <li>Active energy: {ae.total} kcal in total, from {readingWords(f.active_energy.provenance?.readings ?? ae.count)}{cut("active_energy")}</li>}
      </ul>
      <p className="text-[12.5px] text-equine-inkMuted mt-1">
        From your {deviceName(f.started_at?.provenance?.device)}.{corrected ? " These times include your corrections." : ""}
      </p>
    </>
  );
}

function Saved({ ride, canSave }) {
  const saved = ride.confirmed_ride;
  if (!saved) return null;
  const left = (saved.left_out || []).map((t) => LABEL[t] || t);
  return (
    <div className="mt-3 text-[13.5px] text-equine-ink" data-testid="rider-health-saved">
      <p>You saved this ride on {fmtDate(saved.confirmed_at)}, {fmtTime(saved.confirmed_at)}. Only you can see it.</p>
      {left.length > 0 && (
        <p className="text-[12.5px] text-equine-inkMuted mt-1">
          {listWords(left)} {left.length === 1 ? "was" : "were"} left out: {left.length === 1 ? "it was" : "they were"} off or
          deleted when you saved.
        </p>
      )}
      {ride.corrected_since_confirmed && (
        <p className="text-[12.5px] text-equine-ink mt-1">
          You corrected the times after saving. {canSave ? "Save again to keep the corrected times." : "The saved ride still has the times from before."}
        </p>
      )}
    </div>
  );
}

/**
 * The draft of one closed ride, with Correct the times and Save. ``ride`` is the readings session
 * (GET /rider-health/sessions/{id}/readings); ``canChange`` says ride sessions are on; ``onChanged`` reloads the ride.
 */
export function RideDraft({ ride, canChange, onChanged, pending, readingBack, onWaitForReread }) {
  const [draft, setDraft] = useState(null);
  const [draftError, setDraftError] = useState(false);
  const [tick, setTick] = useState(0);
  const [notice, setNotice] = useState(null); // {kind: "status" | "alert", text}
  const [saving, setSaving] = useState(false);
  const [correcting, setCorrecting] = useState(false);
  const memory = `save:${ride.id}`; // {version, id} in the page's memory: a retry of the same save keeps its request id
  const latest = useRef(0);
  const opener = useRef(null);
  const heading = useRef(null);
  const answer = useRef(null);
  const toAnswer = useRef(false);
  const wasCorrecting = useRef(false);
  // After a saved correction, a refusal because the ride changed, or a correction with no clear answer, the form opens
  // again only once a read started after it has landed, so it never pre-fills the times from before (CodeRabbit and the
  // reviews on #1629). The page keeps that wait by ride (``readingBack``), so it outlasts this draft and its detail.
  const waitForReread = () => onWaitForReread();
  // When the form closes, focus goes back to the button that opened it, once it is on screen again, or to the section's
  // heading while that button waits for a read-back (a disabled button can't take focus). A refusal that closed it takes
  // focus itself, so it is read out and stays put if the draft read fails.
  useEffect(() => {
    if (wasCorrecting.current && !correcting) {
      const back = opener.current && !opener.current.disabled ? opener.current : heading.current;
      (toAnswer.current ? answer.current : back)?.focus();
      toAnswer.current = false;
    }
    wasCorrecting.current = correcting;
  }, [correcting]);

  useEffect(() => {
    const mine = ++latest.current; // only the newest read may show: an older one landing late must not win
    setDraftError(false);
    api.get(`/rider-health/sessions/${encodeURIComponent(ride.id)}/ride-draft`)
      .then((r) => { if (mine === latest.current) setDraft(r.data?.draft || null); })
      .catch(() => { if (mine === latest.current) { setDraft(null); setDraftError(true); } });
  }, [ride.id, ride.updated_at, tick]);

  const save = async () => {
    const version = draft.version;
    const id = pending.get(memory)?.version === version ? pending.get(memory).id : newRequestId();
    pending.set(memory, { version, id });
    setSaving(true);
    setNotice(null);
    try {
      const r = await api.post(`/rider-health/sessions/${encodeURIComponent(ride.id)}/ride-draft/confirm`,
                               { request_id: id, version });
      pending.delete(memory);
      setNotice({ kind: "status", text: r.data?.label || "Saved to your rider health. Only you can see it." });
      onChanged();
    } catch (e) {
      setNotice({ kind: "alert", text: refusalWords(e) });
      if (refusalCode(e) === "rider_health_draft_changed") {
        setTick((n) => n + 1); // read the draft again: the rider saves what is on screen
        onChanged();
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <section className="mt-4 border-t border-equine-hairline pt-3" aria-labelledby={`rider-health-draft-${ride.id}`}>
      <p id={`rider-health-draft-${ride.id}`} ref={heading} tabIndex={-1} className="text-[14px] text-equine-ink font-medium">
        Your ride, from these readings
      </p>
      {draftError && (
        <div className="mt-2 flex items-center gap-3 flex-wrap">
          <p className="text-[13.5px] text-equine-clay" role="alert">The ride draft could not be loaded. Try again.</p>
          <button type="button" className="btn-secondary text-sm" onClick={() => setTick((n) => n + 1)}>Load the draft again</button>
        </div>
      )}
      {!draft && !draftError && <p className="text-sm text-equine-inkMuted mt-2">Loading the draft…</p>}
      {draft && (
        <div data-testid="rider-health-draft">
          <p className="text-[12.5px] text-equine-inkMuted mt-1">{draft.label}</p>
          <DraftFigures draft={draft} />
        </div>
      )}
      <Corrections ride={ride} />
      <Saved ride={ride} canSave={Boolean(canChange && !draftError)} />
      {draft && (
        <div>
          {canChange ? (
            <div className="mt-3" data-testid="rider-health-save">
              <p className="text-[12.5px] text-equine-inkMuted">
                Only you can see a saved ride. It is not added to any barn, horse or training record.
              </p>
              <div className="flex gap-2 mt-2 flex-wrap">
                <button type="button" className="btn-primary text-sm" disabled={saving || correcting} onClick={save}>
                  {saving ? "Saving…" : ride.confirmed_ride ? "Save again" : "Save this ride"}
                </button>
                {!correcting && (
                  <button type="button" ref={opener} className="btn-secondary text-sm" disabled={saving || readingBack}
                    onClick={() => { setCorrecting(true); setNotice(null); }}>Correct the times</button>
                )}
              </div>
            </div>
          ) : (
            <p className="text-[12.5px] text-equine-inkMuted mt-3">Ride sessions are off, so rides cannot be corrected or saved now.</p>
          )}
          {correcting && canChange && (
            <CorrectForm ride={ride} pending={pending}
              onCancel={() => setCorrecting(false)}
              onUnsure={() => { waitForReread(); onChanged(); }}   // it may have landed: the times shown may be from before
              onStale={(text) => {
                toAnswer.current = true;
                waitForReread();
                setCorrecting(false);
                setNotice({ kind: "alert", text });
                setTick((n) => n + 1);
                onChanged();
              }}
              onSaved={() => {
                toAnswer.current = true;   // the opener waits for the read-back, so the saved line takes focus
                waitForReread();
                setCorrecting(false);
                setNotice({ kind: "status",
                            text: "Correction saved. The times your device recorded are kept as they were; the ride now uses yours." });
                onChanged();
              }} />
          )}
        </div>
      )}
      {notice && (   /* outside the draft: a draft read that fails after a save must not take its answer away */
        <p ref={answer} tabIndex={-1} className={`text-[13.5px] mt-2 ${notice.kind === "alert" ? "text-equine-clay" : "text-equine-ink"}`}
          role={notice.kind === "alert" ? "alert" : "status"}>{notice.text}</p>
      )}
    </section>
  );
}

