/**
 * Rider health: a rider's own ride readings from Apple Health (FF-48-R005; lead 9 Nov 2026, read-back plan part B).
 *
 * Behind AI_FEATURES=rider_health: every /api/rider-health route answers 404 when it is off, and this page then says
 * the feature is not available. The readings are the person's own; no one else has a path to them.
 *
 * - Choices: each type's state. There is no way to turn a type ON here until the founder approves the consent wording
 *   and a consent step is built; turning one OFF always works. Heart rate and active energy belong to a ride session,
 *   so they are collected only while Ride sessions is on too.
 * - Your rides, and one ride: plain numbers per part of the ride, and one heart-rate line whose numbers are always in
 *   words and in a table. Nothing is interpreted.
 * - Delete: by type, after a confirmation that says it cannot be undone.
 * - One closed ride (PR C, RiderHealthRide.jsx): the draft built in code, the rider's corrections, what the device
 *   reported it may read, each reading's device confidence, and the rider's private save.
 * Turning a type off stops collection; its readings stay, visible only to the rider, until they delete them (lead).
 */
import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Card, PageHeader, StatusPill } from "../components/Primitives";
import { api, fmtDate, fmtTime } from "../lib/api";
import { LABEL, TYPES, duration, gapWords, newRequestId, readingWords, secondsBetween } from "../lib/riderHealthWords";
import { DevicePermissions, RideDraft, confidenceOf } from "./RiderHealthRide";

const LIST_LIMIT = 50; // GET /rider-health/sessions returns the newest 50 by default

// Only an open ride, or an open part of an open ride, is still going. Closing a ride marks its open parts
// "partial" and leaves their end empty (core/rider_health.close_session): those read "length not recorded".
function lengthWords(item, rideOpen = true) {
  return item.duration_seconds == null && item.state === "open" && rideOpen ? "still recording" : duration(item.duration_seconds);
}

function heartRateWords(summary) {
  const hr = summary?.heart_rate;
  if (!hr) return null;
  return `Heart rate: lowest ${hr.min}, average ${hr.mean}, highest ${hr.max} beats per minute (${readingWords(hr.count)}).`;
}

function energyWords(summary) {
  const ae = summary?.active_energy;
  return ae ? `Active energy: ${ae.total} kcal in total (${readingWords(ae.count)}).` : null;
}

function savedTypes(counts) {
  const saved = Object.entries(counts || {}).filter(([, n]) => n > 0).map(([k]) => LABEL[k] || k);
  return saved.length ? saved.join(" and ") : "Times only";
}

// A sample type is collected only while it is on AND ride sessions are on (samples belong to a ride session).
function collectingNow(states) {
  const workout = Boolean(states.workout);
  return { workout, heart_rate: workout && Boolean(states.heart_rate), active_energy: workout && Boolean(states.active_energy) };
}

// One series: a navy line (#2E3448, 11.5:1 on the card) over hairline guides, a new line for each part of the ride so
// pauses are not drawn through. Strokes keep their width at any size; the numbers are in words and a table beside it.
function HeartRateLine({ parts, words }) {
  const [hover, setHover] = useState(null);
  const width = 640;
  const height = 160;
  const pad = 8;
  const geometry = useMemo(() => {
    const all = parts.flat();
    if (!all.length) return null;
    const times = all.map((p) => new Date(p.at).getTime());
    const values = all.map((p) => p.value);
    const t0 = Math.min(...times);
    const t1 = Math.max(...times);
    const lo = Math.min(...values);
    const hi = Math.max(...values);
    const x = (t) => pad + (t1 === t0 ? 0.5 : (t - t0) / (t1 - t0)) * (width - 2 * pad);
    const y = (v) => pad + (1 - (v - lo) / (hi - lo || 1)) * (height - 2 * pad);
    const lines = parts.filter((p) => p.length).map((p) => p.map((r) => ({ ...r, cx: x(new Date(r.at).getTime()), cy: y(r.value) })));
    return { lines, points: lines.flat(), loY: y(lo), hiY: y(hi),
             singles: lines.filter((l) => l.length === 1).map((l) => l[0]),  // a part with one reading: a dot
             path: lines.filter((l) => l.length > 1)
               .map((l) => l.map((p, i) => `${i ? "L" : "M"}${p.cx.toFixed(1)},${p.cy.toFixed(1)}`).join(" ")).join(" ") };
  }, [parts]);
  if (!geometry) return null;
  const nearest = (clientX, rect) => {
    const px = ((clientX - rect.left) / rect.width) * width;
    return geometry.points.reduce((best, p) => (Math.abs(p.cx - px) < Math.abs(best.cx - px) ? p : best), geometry.points[0]);
  };
  return (
    <figure className="mt-4" data-testid="rider-health-hr-line">
      <svg viewBox={`0 0 ${width} ${height}`} className="w-full h-auto" role="img" aria-label={words}
        onMouseMove={(e) => setHover(nearest(e.clientX, e.currentTarget.getBoundingClientRect()))}
        onMouseLeave={() => setHover(null)}>
        {[...new Set([geometry.loY, geometry.hiY])].map((yy, i) => (
          <line key={i} x1={pad} x2={width - pad} y1={yy} y2={yy} stroke="#E0DCEC" strokeWidth="1" vectorEffect="non-scaling-stroke" />
        ))}
        {geometry.path && (
          <path d={geometry.path} fill="none" stroke="#2E3448" strokeWidth="2" strokeLinejoin="round" strokeLinecap="round"
            vectorEffect="non-scaling-stroke" />
        )}
        {geometry.singles.map((p, i) => (
          <circle key={`${i}-${p.at}`} data-testid="rider-health-hr-dot" cx={p.cx} cy={p.cy} r="3" fill="#2E3448" />
        ))}
        {hover && (
          <g>
            <line x1={hover.cx} x2={hover.cx} y1={pad} y2={height - pad} stroke="#828292" strokeWidth="1" vectorEffect="non-scaling-stroke" />
            <circle cx={hover.cx} cy={hover.cy} r="5" fill="#2E3448" stroke="#FDFBFF" strokeWidth="2" vectorEffect="non-scaling-stroke" />
          </g>
        )}
      </svg>
      {/* Hover detail for pointer users; the same numbers are in the summary and the table, so it is not announced. */}
      <figcaption className="text-[12.5px] text-equine-inkMuted mt-1 min-h-[1.25rem]" aria-hidden="true">
        {hover ? `${fmtTime(hover.at)}: ${hover.value} beats per minute${hover.confidence != null ? `, device confidence ${hover.confidence}` : ""}`
          : geometry.loY === geometry.hiY ? "Every reading was the same." : "Lowest and highest heart rate are the two guide lines."}
      </figcaption>
    </figure>
  );
}

function confidenceWords(found) {
  return `${readingWords(found.count)} came with a confidence from your device; the lowest was ${found.lowest}.`;
}

function RideDetail({ sessionId, refresh, pending, onPageChanged, reads, rereadAfter, onWaitForReread, rereads, onReread }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(null);
  const [showTable, setShowTable] = useState(false);
  // Reads are numbered as they start, from the page's one counter (``reads``), and ``landed`` is the number of the one
  // shown. The draft waits while the page's wait for this ride (``rereadAfter``) is not passed.
  const [landed, setLanded] = useState(0);
  const readingBack = typeof rereadAfter === "number" && landed <= rereadAfter;
  useEffect(() => {
    let alive = true;
    const n = ++reads.current;
    setError(null);
    api.get(`/rider-health/sessions/${encodeURIComponent(sessionId)}/readings`)
      .then((r) => { if (alive) { setData(r.data); setLanded(n); } })
      .catch(() => { if (alive) setError("This ride could not be loaded. Try again."); });
    return () => { alive = false; };
  }, [sessionId, refresh, rereads, reads]);
  if (error) return <p className="text-sm text-equine-clay mt-4" role="alert">{error}</p>;
  if (!data) return <p className="text-sm text-equine-inkMuted mt-4">Loading the ride…</p>;
  const ride = data.session;
  const parts = ride.segments.map((s) => s.readings?.heart_rate || []);
  const words = heartRateWords(ride.summary);
  const collecting = collectingNow(data.collecting || {});
  const stopped = TYPES.filter((t) => t.key !== "workout" && !collecting[t.key] && (ride.sample_counts?.[t.key] || 0) > 0);
  const corrected = ride.effective?.corrected ? ride.effective : null;
  const confidence = confidenceOf({ all: ride.segments.flatMap((s) => Object.values(s.readings || {}).flat()) });
  const partConfidence = ride.segments.map((s) => confidenceOf(s.readings));
  return (
    <div className="mt-4" data-testid="rider-health-ride">
      <p className="text-[13.5px] text-equine-ink">
        {corrected
          ? <>{fmtDate(corrected.started_at)}, {fmtTime(corrected.started_at)} · {duration(secondsBetween(corrected.started_at, corrected.ended_at))} (with your corrections)</>
          : <>{fmtDate(ride.started_at)}, {fmtTime(ride.started_at)} · {lengthWords(ride)}</>}
      </p>
      {stopped.length > 0 && (
        <p className="text-[12.5px] text-equine-inkMuted mt-1" data-testid="rider-health-stopped-note">
          {stopped.map((t) => t.label).join(" and ")} {stopped.length > 1 ? "are" : "is"} not being saved now. These
          readings stay, visible only to you, until you delete them.
        </p>
      )}
      {data.truncated && (
        <p className="text-[12.5px] text-equine-ink mt-1" role="status">
          This ride is very long, so only its first readings are shown, and the numbers below cover those readings only.
        </p>
      )}
      {words && <HeartRateLine parts={parts} words={words} />}
      <div className="mt-3 space-y-1 text-[13.5px] text-equine-ink" data-testid="rider-health-ride-summary">
        {words && <p>{words}</p>}
        {energyWords(ride.summary) && <p>{energyWords(ride.summary)}</p>}
        {!words && !energyWords(ride.summary) && <p className="text-equine-inkMuted">No heart rate or energy readings were saved for this ride.</p>}
        {confidence && <p className="text-[12.5px] text-equine-inkMuted" data-testid="rider-health-confidence">{confidenceWords(confidence)}</p>}
      </div>
      {ride.missing_segments?.length > 0 && (
        <p className="text-[12.5px] text-equine-inkMuted mt-2">Gaps: {ride.missing_segments.map(gapWords).join("; ")}.</p>
      )}
      <button type="button" className="btn-secondary mt-3 text-sm" onClick={() => setShowTable((v) => !v)} aria-expanded={showTable}>
        {showTable ? "Hide the numbers by part" : "Show the numbers by part"}
      </button>
      {showTable && (
        <table className="mt-3 w-full text-[13px] text-equine-ink" data-testid="rider-health-ride-table">
          <thead>
            <tr className="text-left text-equine-inkMuted">
              <th className="py-1 pr-3 font-medium">Part</th>
              <th className="py-1 pr-3 font-medium">Time</th>
              <th className="py-1 pr-3 font-medium">Heart rate (low / average / high)</th>
              <th className={`py-1 font-medium${confidence ? " pr-3" : ""}`}>Active energy</th>
              {confidence && <th className="py-1 font-medium">Device confidence (lowest)</th>}
            </tr>
          </thead>
          <tbody>
            {ride.segments.map((s, i) => (
              <tr key={s.id} className="border-t border-equine-hairline">
                <td className="py-1 pr-3">{i + 1}{s.readings_cut ? " (not all shown)" : ""}</td>
                <td className="py-1 pr-3">{lengthWords(s, ride.state === "open")}</td>
                <td className="py-1 pr-3">{s.summary?.heart_rate ? `${s.summary.heart_rate.min} / ${s.summary.heart_rate.mean} / ${s.summary.heart_rate.max}` : "—"}</td>
                <td className={`py-1${confidence ? " pr-3" : ""}`}>{s.summary?.active_energy ? `${s.summary.active_energy.total} kcal` : "—"}</td>
                {confidence && (
                  <td className="py-1">{partConfidence[i] ? `${partConfidence[i].lowest} (${readingWords(partConfidence[i].count)})` : "—"}</td>
                )}
              </tr>
            ))}
          </tbody>
        </table>
      )}
      <DevicePermissions ride={ride} />
      {ride.state === "closed" && (
        <RideDraft ride={ride} canChange={Boolean(collecting.workout)} pending={pending} readingBack={readingBack}
          onWaitForReread={() => onWaitForReread(sessionId)}
          onChanged={async () => {
            // One reload: the page's reload reads this ride again through ``refresh``. Only if it fails, the page asks
            // for one read of the open ride (``rereads``), which reaches it even if it was closed and opened since.
            if (!(await onPageChanged())) onReread();
          }} />
      )}
    </div>
  );
}

function deletedWords(deleted) {
  const readings = Number(deleted?.samples) || 0;
  const rides = Number(deleted?.sessions) || 0;
  const parts = [`${readings} ${readings === 1 ? "reading" : "readings"}`];
  if (deleted && "sessions" in deleted) parts.push(`${rides} ${rides === 1 ? "ride" : "rides"}`);
  return `Deleted. ${parts.join(" and ")} removed.`;
}

function DeleteControl({ onDone }) {
  const [choice, setChoice] = useState(null);
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);
  const [error, setError] = useState(null);
  const triggers = useRef({});
  const confirmButton = useRef(null); // the safe choice takes focus: a double Enter keeps the data
  useEffect(() => { if (choice) confirmButton.current?.focus(); }, [choice]);
  const close = (key) => {
    setChoice(null);
    setTimeout(() => triggers.current[key]?.focus(), 0);
  };
  const confirmText = choice === "workout"
    ? "Delete all your ride sessions and every reading in them? This cannot be undone."
    : choice ? `Delete all your saved ${LABEL[choice].toLowerCase()} readings? This cannot be undone.` : "";
  const run = async () => {
    const key = choice;
    setBusy(true);
    setError(null);
    try {
      const r = await api.post("/rider-health/data/delete", { request_id: newRequestId(), data_types: [key] });
      setResult(deletedWords(r.data?.deleted));
      close(key);
      onDone?.(key);
    } catch {
      setError("Nothing was deleted. Try again.");
      setTimeout(() => confirmButton.current?.focus(), 0);  // back to the safe choice once the buttons are enabled
    } finally {
      setBusy(false);
    }
  };
  return (
    <div data-testid="rider-health-delete">
      <div className="flex flex-wrap gap-2 mt-3">
        {TYPES.map((t) => (
          <button key={t.key} type="button" className="btn-secondary text-sm" ref={(el) => { triggers.current[t.key] = el; }}
            onClick={() => { setChoice(t.key); setResult(null); setError(null); }}>
            Delete {t.label.toLowerCase()}
          </button>
        ))}
      </div>
      {choice && (
        <div className="mt-3 rounded-lg border border-equine-clay bg-equine-card px-3 py-2" role="group" aria-labelledby="rider-health-delete-question"
          data-testid="rider-health-delete-confirm">
          <p id="rider-health-delete-question" className="text-[13.5px] text-equine-ink">{confirmText}</p>
          <div className="flex gap-2 mt-2">
            <button type="button" className="btn-primary text-sm" disabled={busy} onClick={run}>{busy ? "Deleting…" : "Delete"}</button>
            <button type="button" ref={confirmButton} className="btn-secondary text-sm" disabled={busy} onClick={() => close(choice)}>Keep them</button>
          </div>
        </div>
      )}
      {result && <p className="text-[13.5px] text-equine-ink mt-2" role="status">{result}</p>}
      {error && <p className="text-[13.5px] text-equine-clay mt-2" role="alert">{error}</p>}
    </div>
  );
}

function stateWords(states, key) {
  if (!states[key]) return { on: false, text: "Off" };
  if (key !== "workout" && !states.workout) return { on: false, text: "On, paused while Ride sessions is off" };
  return { on: true, text: "On" };
}

export default function RiderHealth() {
  const [available, setAvailable] = useState(null); // null loading, false switched off, true on
  const [loadError, setLoadError] = useState(null);
  const [consents, setConsents] = useState([]);
  const [sessions, setSessions] = useState([]);
  const [open, setOpen] = useState(null);
  const [refresh, setRefresh] = useState(0);
  const [notice, setNotice] = useState(null);
  const [turning, setTurning] = useState(null);
  // Request ids of writes whose answer never came (ride id and kind): a retry of the same change reuses its id even
  // after Cancel or closing the ride, so it is never made twice (FF-48-R005 PR C).
  const pending = useRef(new Map());
  // Each ride's wait for a read-back, after a saved correction, a refusal because the ride changed, or a correction with
  // no clear answer: its "Correct the times" stays disabled until a read of that ride started after it has landed, so
  // the form never pre-fills times from before (the server takes no baseline, so they could undo the change). Kept here,
  // by ride, so it outlasts the ride's draft (a failed read hides it) and its detail (closing and opening the ride makes
  // a new one). Reads of every ride are numbered from one counter as they start, so a read already on its way never
  // counts, in any detail (CodeRabbit and the reviews at 5eec5ac3 and dc5cf231 on #1629).
  const readsStarted = useRef(0);
  const [rereadAfter, setRereadAfter] = useState({});
  const waitForReread = useCallback((id) => setRereadAfter((m) => ({ ...m, [id]: readsStarted.current })), []);
  // A read of the open ride after a page reload that failed, asked for here so it reaches the ride on screen (review at
  // 76e20d29 on #1629): the detail that asked may have been closed and opened again since.
  const [rereads, setRereads] = useState(0);
  const reread = useCallback(() => setRereads((n) => n + 1), []);

  const latest = useRef(0); // only the newest load may write: an older one finishing late must not undo a change
  // True once this load itself landed. False when it failed or a newer load overtook it: that one may still fail, so
  // a caller that must have the ride read again does it itself (CodeRabbit on #1629).
  const load = useCallback(async () => {
    const mine = ++latest.current;
    try {
      const [, c, s] = await Promise.all([
        api.get("/rider-health/consent-text"), api.get("/rider-health/consents"), api.get("/rider-health/sessions")]);
      if (mine !== latest.current) return false;
      setConsents(c.data?.consents || []);
      setSessions(s.data?.sessions || []);
      setLoadError(null);
      setAvailable(true);
      setRefresh((n) => n + 1);
      return true;
    } catch (e) {
      if (mine !== latest.current) return false;
      if (e?.response?.status === 404) setAvailable(false);  // the switch is off: every route answers 404
      else setLoadError("Rider health could not be loaded. Try again.");  // keep what was shown
      return false;
    }
  }, []);
  useEffect(() => { load(); }, [load]);

  const turnOff = async (type) => {
    setNotice(null);
    setTurning(type);
    try {
      await api.post("/rider-health/consents", { request_id: newRequestId(), data_type: type, action: "revoke",
                                                 consent_text_version: null });
      setNotice(type === "workout"
        ? "Ride sessions are off. EquineSync stops saving rides, heart rate and active energy now. Saved readings stay until you delete them."
        : `${LABEL[type]} is off. EquineSync stops saving it now. Readings already saved stay until you delete them.`);
      // Shown at once: if the reload below fails, the list must not still say "On".
      setConsents((cs) => cs.map((c) => (c.data_type === type ? { ...c, effective: false } : c)));
      await load();
    } catch {
      setNotice("That did not go through. Try again.");
    } finally {
      setTurning(null);
    }
  };

  if (available === null && !loadError) return <div className="p-6 text-sm text-equine-inkMuted">Loading…</div>;
  if (available === false) {
    return (
      <div>
        <PageHeader eyebrow="Settings" title="Rider health" />
        <Card><p className="text-[13.5px] text-equine-inkMuted" data-testid="rider-health-unavailable">Rider health is not available on this account.</p></Card>
      </div>
    );
  }
  const states = Object.fromEntries(consents.map((c) => [c.data_type, Boolean(c.effective)]));
  return (
    <div data-testid="rider-health-page">
      <PageHeader eyebrow="Settings" title="Rider health"
        subtitle="Ride readings from Apple Health that are saved for you appear here. Only you can see them." />
      {loadError && (
        <div className="mb-4 flex items-center gap-3" role="alert">
          <p className="text-[13.5px] text-equine-clay">{loadError}</p>
          <button type="button" className="btn-secondary text-sm" onClick={load}>Try again</button>
        </div>
      )}

      {available && (
        <>
          <Card>
            <div className="label-eyebrow">Your choices</div>
            <ul className="mt-3 space-y-3" data-testid="rider-health-choices">
              {TYPES.map((t) => {
                const s = stateWords(states, t.key);
                return (
                  <li key={t.key} className="flex items-start justify-between gap-4 flex-wrap">
                    <div>
                      <p className="text-[14px] text-equine-ink font-medium">{t.label}</p>
                      <p className="text-[12.5px] text-equine-inkMuted">{t.detail}</p>
                    </div>
                    <div className="flex items-center gap-2">
                      <StatusPill tone={s.on ? "success" : "neutral"}>{s.text}</StatusPill>
                      {states[t.key] && (
                        <button type="button" className="btn-secondary text-sm" disabled={Boolean(turning)} onClick={() => turnOff(t.key)}>{turning === t.key ? "Turning off…" : "Turn off"}</button>
                      )}
                    </div>
                  </li>
                );
              })}
            </ul>
            <p className="text-[12.5px] text-equine-inkMuted mt-3" data-testid="rider-health-not-yet">
              Turning these on will open for adults once the wording that explains them is ready. You can always turn one off.
            </p>
            <p className="text-[12.5px] text-equine-inkMuted mt-2">
              Turning a type off stops new readings. Readings already saved stay, visible only to you, until you delete them.
            </p>
            {notice && <p className="text-[13.5px] text-equine-ink mt-2" role="status">{notice}</p>}
          </Card>

          <Card className="mt-6">
            <div className="label-eyebrow">Your rides</div>
            {sessions.length === 0 ? (
              <p className="text-[13.5px] text-equine-inkMuted mt-3" data-testid="rider-health-no-rides">No rides saved yet.</p>
            ) : (
              <>
                <ul className="mt-3 divide-y divide-equine-hairline" data-testid="rider-health-rides">
                  {sessions.map((s) => {
                    const times = s.effective?.corrected ? s.effective : s;  // the rider's corrections, where made
                    const seconds = secondsBetween(times.started_at, times.ended_at);
                    return (
                      <li key={s.id} className="py-3">
                        <button type="button" className="w-full text-left" aria-expanded={open === s.id}
                          onClick={() => setOpen(open === s.id ? null : s.id)}>
                          <span className="text-[14px] text-equine-ink">{fmtDate(times.started_at)}, {fmtTime(times.started_at)}</span>
                          <span className="text-[12.5px] text-equine-inkMuted"> · {times.ended_at ? duration(seconds) : "still recording"} · {savedTypes(s.sample_counts)}</span>
                          {s.missing_segments?.length > 0 && (
                            <span className="text-[12.5px] text-equine-inkMuted"> · {s.missing_segments.map(gapWords).join("; ")}</span>
                          )}
                        </button>
                        {open === s.id && <RideDetail sessionId={s.id} refresh={refresh} pending={pending.current} onPageChanged={load}
                          reads={readsStarted} rereadAfter={rereadAfter[s.id]} onWaitForReread={waitForReread}
                          rereads={rereads} onReread={reread} />}
                      </li>
                    );
                  })}
                </ul>
                {sessions.length >= LIST_LIMIT && (
                  <p className="text-[12.5px] text-equine-inkMuted mt-2">Showing your {LIST_LIMIT} most recent rides.</p>
                )}
              </>
            )}
          </Card>

          <Card className="mt-6">
            <div className="label-eyebrow">Delete readings</div>
            <p className="text-[13.5px] text-equine-inkMuted mt-2">
              Deleting removes the readings for good. A record that you deleted them, with no readings in it, is kept.
            </p>
            <DeleteControl onDone={(type) => {
              // Shown at once: if the reload fails, the rides list must not still hold what was deleted.
              setOpen(null);
              setSessions((ss) => (type === "workout" ? [] : ss.map((r) => ({ ...r, sample_counts: { ...r.sample_counts, [type]: 0 } }))));
              load();
            }} />
          </Card>
        </>
      )}
    </div>
  );
}
