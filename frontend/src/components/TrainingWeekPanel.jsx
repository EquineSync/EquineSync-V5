import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import TrainingWorkRecord from "./TrainingWorkRecord";
import { useWeekRead, WeekReadState } from "./TrainingWeekRead";

function weekDate(monday, offset) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(monday)) throw new Error("Invalid week");
  const d = new Date(`${monday}T00:00:00Z`);
  if (d.getUTCDay() !== 1 || d.toISOString().slice(0, 10) !== monday) throw new Error("Invalid week");
  d.setUTCDate(d.getUTCDate() + offset);
  return d.toISOString().slice(0, 10);
}

const words = value => String(value || "").replace(/_/g, " ");

function Session({ item, date, ownerView, onSelect }) {
  switch (item.kind) {
    case "program_work":
      return <>
        <span>Planned {words(item.planned)} · slot {item.slot}</span>{" "}
        <StatusPill tone="neutral">{words(item.state)}</StatusPill>{" "}
        {!ownerView && <button type="button" className="underline min-h-[44px]" onClick={onSelect}
          aria-label={`View work record for ${date}, slot ${item.slot}`}>View work record</button>}
      </>;
    case "lesson":
      return <>Lesson · {item.actual_recorded ? "Actual horse recorded" : "Planned horse"}
        {item.trainer_name && ` · ${item.trainer_name}`}{!ownerView && item.attendance && ` · ${words(item.attendance)}`}</>;
    case "training_log":
      return <>Training log{item.discipline && ` · ${item.discipline}`}{item.trainer_name && ` · ${item.trainer_name}`}</>;
    case "other_trainer_session":
      return <>Another trainer’s session</>;
    default:
      return <>Recorded session</>;
  }
}

export default function TrainingWeekPanel({ horseId, user, scope, ownerView = false }) {
  if (scope.locked || !user?.id) return null;
  if (ownerView ? user.role !== "horse_owner" : !["admin", "barn_manager", "trainer"].includes(user.role)) return null;
  return <HorseWeek key={JSON.stringify([horseId, user.id, user.role, scope.barnId, ownerView])}
    horseId={horseId} user={user} scope={scope} ownerView={ownerView} />;
}

function HorseWeek(props) {
  const [page, setPage] = useState({ weekOf: null, returnTo: null });
  return <WeekPage key={page.weekOf || "current"} {...props} {...page} setPage={setPage} />;
}

function WeekPage({ horseId, user, scope, ownerView, weekOf, returnTo, setPage }) {
  const [selection, setSelection] = useState(null);
  const [terminal, setTerminal] = useState("");
  const [notice, setNotice] = useState(null);
  const outcome = useRef(null);
  const { requestConfig, capture } = scope;
  const signedOut = useCallback(() => { setNotice(null); setTerminal("signedOut"); }, []);
  const load = useCallback(async () => {
    const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/training-week`,
      weekOf === null ? requestConfig : { ...requestConfig, params: { week_of: weekOf } });
    if (data?.horse?.id !== horseId || (weekOf !== null && data.week_of !== weekOf)) throw new Error("Invalid week");
    const dates = Array.from({ length: 7 }, (_, i) => weekDate(data.week_of, i));
    if (!Array.isArray(data.days) || !data.days.length ||
        !data.days.every((day, i) => dates.includes(day?.date) && Array.isArray(day.sessions) &&
          (i === 0 || day.date > data.days[i - 1].date)) ||
        !Array.isArray(data.limits)) throw new Error("Invalid week");
    return data;
  }, [horseId, weekOf, requestConfig]);
  const read = useWeekRead(load, capture, signedOut);
  useEffect(() => { if (notice || terminal) outcome.current?.focus(); }, [notice, terminal]);
  const move = offset => {
    const monday = read.data.week_of;
    setPage({ weekOf: weekDate(monday, offset), returnTo: monday });
  };
  const saved = (action, line) => {
    setNotice({ line });
    if (action === "exception") {
      setSelection(null);
      read.retry(); // An exception can also change the day's review flag.
    }
  };
  const refused = () => { setNotice(null); setTerminal("refused"); };
  if (terminal) return <div tabIndex={-1} ref={outcome}><WeekReadState state={terminal} /></div>;
  if (ownerView && weekOf === null && (read.state === "loading" || read.state === "refused")) return null;
  return <Card hover={false} className="mb-4 space-y-3">
    {notice && <p role="status" ref={outcome} tabIndex={-1}>{notice.line}</p>}
    {read.state !== "ready" ? <>
      <WeekReadState {...read} name="the training week" />
      {read.state === "refused" && returnTo && <button type="button" className="btn-secondary"
        onClick={() => setPage({ weekOf: returnTo, returnTo: null })}>Return to week of {returnTo}</button>}
    </> : <>
      <h2 className="font-display text-xl">Training week</h2>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className="btn-secondary" onClick={() => move(-7)}>Previous week</button>
        <span>Week of {read.data.week_of} · {read.data.barn_timezone}</span>
        <button type="button" className="btn-secondary" onClick={() => move(7)}>Next week</button>
      </div>
      {read.data.days.length < 7 && <p>Only the dates available to you are shown.</p>}
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {read.data.days.map(day => <section key={day.date} className="rounded border border-equine-hairline p-3">
          <h3 className="font-medium">{day.date}</h3>
          {day.review && <p className="mt-1"><StatusPill tone="warning">{day.review}</StatusPill></p>}
          {day.sessions.length ? <ul className="space-y-1 mt-2">{day.sessions.map((item, i) =>
            <li key={item.id || i}><Session item={item} date={day.date} ownerView={ownerView} onSelect={() => {
              setNotice(null); setSelection({ id: item.id, date: day.date });
            }} /></li>)}</ul> : <p>{ownerView || read.data.truncated ? "No sessions returned for this day." : "No sessions recorded."}</p>}
        </section>)}
      </div>
      {read.data.truncated && <p>More records may exist for this week.</p>}
      <ul className="text-sm text-equine-inkMuted">{read.data.limits.map(line => <li key={line}>{line}</li>)}</ul>
      {!ownerView && selection && <TrainingWorkRecord key={selection.id} selection={selection} horseId={horseId} user={user} scope={scope}
        zone={read.data.barn_timezone} onSignedOut={signedOut} onRefused={refused} onSaved={saved} />}
    </>}
  </Card>;
}
