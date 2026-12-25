import React, { useEffect, useState } from "react";
import { Link, useParams } from "react-router-dom";
import { useAuth } from "../context/AuthContext";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { RATING_LABELS, disciplineLabel, dayLabel, statusLabel } from "../lib/riderAssessments";

// FF-16-R008: what a rider's family reads. The server decides who reads what: an adult rider and a
// minor's verified guardian get the full record, a minor's own login the levels achieved only, and
// anyone else (an adult rider's payer included) a 404. This page shows exactly what it is given.
const FAMILY_ROLES = new Set(["parent", "rider", "horse_owner"]);

export default function MyAssessments() {
  const { riderId } = useParams();
  const { user } = useAuth();
  const [data, setData] = useState(null);
  const [state, setState] = useState("loading");
  const { capture, requestConfig, locked } = useOperationalContext(() => setData(null));
  useEffect(() => {
    let mounted = true;
    const context = capture();
    const current = () => mounted && context();
    if (locked || !current()) return undefined;
    setData(null); setState("loading");
    api.get(`/my-assessments/${encodeURIComponent(riderId)}`, requestConfig).then(({ data: result }) => {
      if (!current()) return;
      setData(result); setState("ready");
    }).catch((err) => { if (current()) setState(err?.response?.status === 404 ? "none" : "error"); });
    return () => { mounted = false; };
  }, [riderId, capture, requestConfig, locked]);

  if (locked) return <p role="status">Assessments are locked. Reopen after signing in.</p>;
  return <main className="max-w-4xl mx-auto pb-20 lg:pb-8" data-testid="my-assessments-page">
    <header className="mb-6">
      <h1 className="font-display text-4xl text-equine-ink">Assessments</h1>
      <p className="mt-3 text-equine-inkMuted">What the rider&apos;s trainer recorded. An assessment is not a riding clearance or a safety certificate.</p>
      {/* Staff who are family read here too; My lessons is for the family roles only. */}
      {FAMILY_ROLES.has(user?.role) && <Link className="btn-secondary mt-4 inline-block" to="/my-lessons">Back to My Lessons</Link>}
    </header>
    {state === "loading" ? <p role="status">Loading assessments…</p>
      : state === "none" ? <p role="status">No assessments are available for this rider.</p>
        : state === "error" ? <div role="alert">Assessments could not be loaded. Try again later.</div>
          : data?.levels_achieved ? <LevelsAchieved data={data} /> : <FullRecord data={data} />}
  </main>;
}

function LevelsAchieved({ data }) {
  return <section className="bg-equine-surface border border-equine-hairline rounded-2xl p-6" aria-label="Levels Achieved">
    <h2 className="font-display text-2xl text-equine-ink">Levels Achieved</h2>
    {data.levels_achieved.length === 0 ? <p className="mt-3">No levels achieved yet.</p>
      : <ul className="mt-3 space-y-2">{data.levels_achieved.map((row) =>
        <li key={`${row.discipline}-${row.level}`}>
          {row.discipline_label} level {row.level}{row.height_cm ? ` at ${row.height_cm} cm` : ""}: {statusLabel(row)}</li>)}</ul>}
    {data.note && <p className="mt-4 text-sm text-equine-inkMuted">{data.note}</p>}
  </section>;
}

function FullRecord({ data }) {
  const current = (data?.assessments || []).filter((row) => row.current);
  return <>
    <section className="bg-equine-surface border border-equine-hairline rounded-2xl p-6 mb-6" aria-label="Standing">
      <h2 className="font-display text-2xl text-equine-ink">Standing</h2>
      {(data?.standing || []).length === 0 ? <p className="mt-3">Nothing has been assessed yet.</p>
        : <ul className="mt-3 space-y-2">{data.standing.map((row) =>
          <li key={`${row.discipline}-${row.level}`}>
            <span>{disciplineLabel(row.discipline)} level {row.level}{row.height_cm ? ` at ${row.height_cm} cm` : ""}: {statusLabel(row)}</span>
            {(row.skills || []).length > 0 && <ul className="ml-4 mt-1 space-y-0.5 text-sm text-equine-inkMuted"
              aria-label={`${disciplineLabel(row.discipline)} level ${row.level} skills`}>
              {row.skills.map((k) => <li key={k.index}>{k.text}: {statusLabel(k)}</li>)}
            </ul>}
          </li>)}</ul>}
    </section>
    <section className="bg-equine-surface border border-equine-hairline rounded-2xl p-6" aria-label="Assessments">
      <h2 className="font-display text-2xl text-equine-ink">Assessments</h2>
      {current.length === 0 ? <p className="mt-3">No assessments yet.</p> : <ul className="mt-3 space-y-4">
        {current.map((row) => <li key={row.id} className="border border-equine-hairline rounded-xl p-4">
          <p className="font-medium">{disciplineLabel(row.discipline)} level {row.level}, {dayLabel(row.date)}</p>
          <p className="text-sm text-equine-inkMuted">{row.assessor_name ? `Assessed by ${row.assessor_name}` : "Assessed"}
            {row.version > 1 ? ` · corrected (version ${row.version}): ${row.correction_reason}` : ""}</p>
          <ul className="mt-2 space-y-1">{(row.criteria || []).map((c) =>
            <li key={c.index}>{c.text}: <strong>{RATING_LABELS[c.rating] || c.rating}</strong>{c.note ? `. ${c.note}` : ""}</li>)}</ul>
        </li>)}
      </ul>}
      {data?.note && <p className="mt-4 text-sm text-equine-inkMuted">{data.note}</p>}
    </section>
  </>;
}
