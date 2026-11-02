import React, { useCallback, useEffect, useId, useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { Card, PageHeader } from "../components/Primitives";
import { RATINGS, RATING_LABELS, dayLabel, disciplineLabel, errorText, phasesWaiting, statusLabel, useRequestIds } from "../lib/riderAssessments";

// FF-16-R008: barn management and a rider's trainer of record (or a trainer the barn names) sign
// assessments against the approved rubric, and correct them as new versions. The server decides
// who may assess whom; this page shows its answers and never guesses an outcome.
const today = () => new Date().toLocaleDateString("en-CA");
const input = "block mt-1 w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory text-[13px] min-h-[40px]";

export default function RiderAssessments() {
  const [rubric, setRubric] = useState(null);
  const [unavailable, setUnavailable] = useState(false);
  const [riders, setRiders] = useState([]);
  const [horses, setHorses] = useState([]);
  const [riderId, setRiderId] = useState("");
  const [view, setView] = useState(null);
  const [viewError, setViewError] = useState("");
  const [loadError, setLoadError] = useState("");
  const [attempt, setAttempt] = useState(0);
  const latest = useRef(0);
  const selected = useRef("");
  const { capture, requestConfig, locked } = useOperationalContext(() => { setView(null); setRubric(null); });

  useEffect(() => {
    let mounted = true;
    const context = capture();
    const current = () => mounted && context();
    if (locked || !current()) return undefined;
    setLoadError("");
    api.get("/rider-rubric", requestConfig).then(({ data }) => { if (current()) setRubric(data); })
      .catch((err) => { if (!current()) return; if ([403, 404].includes(err?.response?.status)) setUnavailable(true); else setLoadError("The rubric could not be loaded."); });
    api.get("/riders", requestConfig).then(({ data }) => { if (current()) setRiders(Array.isArray(data) ? data : []); })
      .catch(() => { if (current()) setLoadError("Riders could not be loaded."); });
    api.get("/horses", requestConfig).then(({ data }) => { if (current()) setHorses(Array.isArray(data) ? data : []); })
      .catch(() => { if (current()) setLoadError("Horses could not be loaded."); });
    return () => { mounted = false; };
  }, [capture, requestConfig, locked, attempt]);

  // Only the latest request lands: switching riders mid-load never shows the earlier rider. A reload of the
  // same rider keeps the current view on screen, so a confirmation or an open draft is not wiped.
  // Every load is checked against the rider selected now: a save that finishes after the trainer switched
  // riders reloads nothing, and an answer for any other rider is dropped.
  const load = useCallback((id, { reload = false } = {}) => {
    if (reload && id !== selected.current) return Promise.resolve();
    const seq = ++latest.current;
    const mine = () => seq === latest.current && id === selected.current;
    if (!reload) setView(null);
    setViewError("");
    if (!id) return Promise.resolve();
    return api.get(`/riders/${encodeURIComponent(id)}/assessments`, requestConfig).then(({ data }) => { if (mine()) setView(data); })
      .catch((err) => {
        if (!mine()) return;
        if (!reload) setView(null);  // a failed reload keeps what is on screen, with the error beside it
        setViewError(err?.response?.status === 403 ? "You do not assess this rider." : errorText(err, "This rider's assessments could not be loaded."));
      });
  }, [requestConfig]);

  if (locked) return <p role="status">Assessments are locked. Reopen after signing in.</p>;
  if (unavailable) return <p role="status" data-testid="rider-assessments-unavailable">Rider assessments are not available.</p>;
  if (loadError && !rubric) return <div role="alert">{loadError} <button type="button" className="btn-secondary" onClick={() => setAttempt((n) => n + 1)}>Try again</button></div>;
  return <div data-testid="rider-assessments-page">
    <PageHeader eyebrow="Program" title="Rider assessments"
      subtitle="Sign what a rider showed against the barn's rubric. A record is never edited: a correction is a new version with a reason." />
    {!rubric ? <p role="status">Loading the rubric…</p> : <>
      <label className="block text-[12px] text-equine-inkMuted mb-5 max-w-md">Rider
        <select className={input} value={riderId} onChange={(e) => { selected.current = e.target.value; setRiderId(e.target.value); load(e.target.value); }} data-testid="assessment-rider">
          <option value="">Choose a rider</option>
          {riders.map((r) => <option key={r.id} value={r.id}>{r.full_name}</option>)}
        </select>
      </label>
      {loadError && <p role="alert">{loadError} <button type="button" className="btn-secondary" onClick={() => setAttempt((n) => n + 1)}>Try again</button></p>}
      {viewError && <p role="alert">{viewError}</p>}
      {view && <RiderView rubric={rubric} view={view} horses={horses} riderId={riderId} reload={() => load(riderId, { reload: true })} requestConfig={requestConfig} />}
    </>}
  </div>;
}

function RiderView({ rubric, view, horses, riderId, reload, requestConfig }) {
  const [correcting, setCorrecting] = useState(null);
  const [notice, setNotice] = useState("");
  const current = view.assessments.filter((a) => a.current);
  return <div className="space-y-5">
    <Card>
      <h2 className="font-display text-2xl text-equine-ivory">Standing</h2>
      {view.standing.length === 0 ? <p className="mt-2 text-[13px]">Nothing assessed yet.</p> : <ul className="mt-2 space-y-1 text-[13px]">
        {view.standing.map((s) => <li key={`${s.discipline}-${s.level}`}>
          <span data-testid={`standing-${s.discipline}-${s.level}`}>
            {disciplineLabel(s.discipline)} level {s.level}{s.height_cm ? ` at ${s.height_cm} cm` : ""}: {statusLabel(s)}
            {s.status !== "mastered" && phasesWaiting(s).length
              ? ` · to ${s.status === "achieved" ? "master" : "achieve"}, needs ${phasesWaiting(s).map(disciplineLabel).join(", ")}` : ""}
          </span>
          {(s.skills || []).length > 0 && <ul className="ml-4 mt-1 space-y-0.5 text-[12px]" aria-label={`${disciplineLabel(s.discipline)} level ${s.level} skills`}>
            {s.skills.map((k) => <li key={k.index} data-testid={`skill-${s.discipline}-${s.level}-${k.index}`}>{k.text}: {statusLabel(k)}</li>)}
          </ul>}
        </li>)}</ul>}
    </Card>
    <RecordForm rubric={rubric} horses={horses} riderId={riderId} onSaved={reload} requestConfig={requestConfig} />
    <Card>
      <h2 className="font-display text-2xl text-equine-ivory">Records</h2>
      {notice && <p role="status" className="mt-2 text-[13px]">{notice}</p>}
      {current.length === 0 ? <p className="mt-2 text-[13px]">No assessments yet.</p> : <ul className="mt-2 space-y-4">
        {current.map((a) => <li key={a.id} className="border border-equine-graphite/60 rounded-xl p-3" data-testid={`assessment-${a.id}`}>
          <p className="text-equine-ivory">{disciplineLabel(a.discipline)} level {a.level}, {dayLabel(a.date)}{a.height_cm ? ` · ${a.height_cm} cm` : ""}</p>
          <p className="text-[12px] text-equine-inkMuted">{a.assessor_name || "Assessor"}{a.version > 1 ? ` · version ${a.version}: ${a.correction_reason}` : ""}</p>
          <ul className="mt-1 text-[13px]">{a.criteria.map((c) => <li key={c.index}>{c.text}: {RATING_LABELS[c.rating]}{c.note ? `. ${c.note}` : ""}</li>)}</ul>
          {correcting === a.id
            ? <CorrectForm record={a} onDone={(message = "") => { setCorrecting(null); setNotice(message); reload(); }}
              onCancel={() => setCorrecting(null)} requestConfig={requestConfig} />
            : <button type="button" className="btn-secondary mt-2" onClick={() => { setNotice(""); setCorrecting(a.id); }}>Correct</button>}
        </li>)}
      </ul>}
      {view.capped && <p className="mt-2 text-[12px]">Only the most recent records are listed.</p>}
      <p className="mt-3 text-[12px] text-equine-inkMuted">{view.note}</p>
    </Card>
  </div>;
}

function Ratings({ criteria, ratings, setRatings }) {
  const form = useId();  // each form's radios are their own groups, even with two forms open
  return <div className="space-y-3">
    {criteria.map((c, i) => <fieldset key={c.index ?? i}>
      <legend className="text-[13px] text-equine-ivory">{c.text}</legend>
      <div className="flex flex-wrap gap-3 mt-1">
        {RATINGS.map((r) => <label key={r} className="text-[12.5px] inline-flex items-center gap-1">
          <input type="radio" name={`${form}-criterion-${i}`} checked={ratings[i]?.rating === r}
            onChange={() => setRatings(ratings.map((x, j) => (j === i ? { ...x, rating: r } : x)))} /> {RATING_LABELS[r]}
        </label>)}
      </div>
      <input className={input} maxLength={280} placeholder="What was seen (optional)" aria-label={`Note for ${c.text}`}
        value={ratings[i]?.note || ""} onChange={(e) => setRatings(ratings.map((x, j) => (j === i ? { ...x, note: e.target.value } : x)))} />
    </fieldset>)}
  </div>;
}

const body = (ratings) => ratings.map((r, index) => ({ index, rating: r.rating, ...(r.note ? { note: r.note } : {}) }));

function RecordForm({ rubric, horses, riderId, onSaved, requestConfig }) {
  const [discipline, setDiscipline] = useState("");
  const [level, setLevel] = useState(1);
  const [date, setDate] = useState(today());
  const [horseId, setHorseId] = useState("");
  const [ratings, setRatings] = useState([]);
  const ids = useRequestIds();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const levelRow = rubric.disciplines.find((d) => d.key === discipline)?.levels.find((l) => l.level === Number(level));
  useEffect(() => { setRatings((levelRow?.criteria || []).map(() => ({ rating: null, note: "" }))); }, [discipline, level]); // eslint-disable-line react-hooks/exhaustive-deps
  const ready = levelRow && horseId && date && ratings.length === levelRow.criteria.length && ratings.every((r) => r.rating);
  const save = async () => {
    setBusy(true); setMessage("");
    try {
      const payload = { discipline, level: Number(level), date, horse_id: horseId, ratings: body(ratings) };
      await api.post(`/riders/${encodeURIComponent(riderId)}/assessments`, { request_id: ids.idFor([riderId, payload]), ...payload }, requestConfig);
      ids.reset(); setDiscipline(""); setMessage("Signed."); onSaved();
    } catch (err) { setMessage(errorText(err, "The assessment was not signed.")); }
    finally { setBusy(false); }
  };
  return <Card>
    <h2 className="font-display text-2xl text-equine-ivory">Sign an assessment</h2>
    <div className="grid grid-cols-1 md:grid-cols-4 gap-3 mt-3">
      <label className="text-[12px]">Discipline<select className={input} value={discipline} onChange={(e) => setDiscipline(e.target.value)} data-testid="assessment-discipline">
        <option value="">Choose</option>{rubric.disciplines.map((d) => <option key={d.key} value={d.key}>{d.label}</option>)}</select></label>
      <label className="text-[12px]">Level<select className={input} value={level} onChange={(e) => setLevel(e.target.value)} data-testid="assessment-level">
        {[1, 2, 3, 4, 5].map((n) => <option key={n} value={n}>Level {n}</option>)}</select></label>
      <label className="text-[12px]">Day<input type="date" className={input} max={today()} value={date} onChange={(e) => setDate(e.target.value)} data-testid="assessment-date" /></label>
      <label className="text-[12px]">Horse<select className={input} value={horseId} onChange={(e) => setHorseId(e.target.value)} data-testid="assessment-horse">
        <option value="">Choose</option>{horses.map((h) => <option key={h.id} value={h.id}>{h.name}</option>)}</select></label>
    </div>
    {levelRow && <div className="mt-4"><Ratings criteria={levelRow.criteria} ratings={ratings} setRatings={setRatings} /></div>}
    {discipline && rubric.eventing_rule && discipline === "eventing" && <p className="mt-2 text-[12px]">{rubric.eventing_rule}</p>}
    <p className="mt-3 text-[12px] text-equine-inkMuted">{[rubric.achieved_rule, rubric.mastered_rule, rubric.height_rule].filter(Boolean).join(" ")}</p>
    <button type="button" className="btn-primary mt-3" disabled={!ready || busy} onClick={save}>Sign assessment</button>
    {message && <p role="status" className="mt-2 text-[13px]">{message}</p>}
  </Card>;
}

function CorrectForm({ record, onDone, onCancel, requestConfig }) {
  const [ratings, setRatings] = useState(record.criteria.map((c) => ({ rating: c.rating, note: c.note || "" })));
  const [reason, setReason] = useState("");
  const ids = useRequestIds();
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const save = async () => {
    setBusy(true); setMessage("");
    try {
      const payload = { version: record.version, reason, ratings: body(ratings) };
      await api.post(`/rider-assessments/${encodeURIComponent(record.id)}/corrections`,
        { request_id: ids.idFor([record.id, payload]), ...payload }, requestConfig);
      onDone();
    } catch (err) {
      if (err?.response?.data?.detail?.code === "assessment_changed") {  // corrected meanwhile: show the current record
        onDone("This record was corrected meanwhile. The current version is shown; correct it again if needed."); return;
      }
      setMessage(errorText(err, "The correction was not saved."));
    }
    finally { setBusy(false); }
  };
  return <div className="mt-3 border-t border-equine-graphite/60 pt-3">
    <Ratings criteria={record.criteria} ratings={ratings} setRatings={setRatings} />
    <label className="block text-[12px] mt-3">Reason for the correction
      <input className={input} maxLength={500} value={reason} onChange={(e) => setReason(e.target.value)} data-testid="correction-reason" /></label>
    <div className="flex gap-2 mt-3">
      <button type="button" className="btn-primary" disabled={!reason.trim() || busy} onClick={save}>Save correction</button>
      <button type="button" className="btn-secondary" onClick={onCancel}>Cancel</button>
    </div>
    {message && <p role="status" className="mt-2 text-[13px]">{message}</p>}
  </div>;
}
