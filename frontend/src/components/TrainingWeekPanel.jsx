import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import TrainingWorkRecord from "./TrainingWorkRecord";
import { useWeekRead, WeekReadState } from "./TrainingWeekRead";

function shiftDay(value, offset, toMonday = false) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(value)) throw new Error("Invalid barn date");
  const d = new Date(`${value}T00:00:00Z`);
  if (d.toISOString().slice(0, 10) !== value) throw new Error("Invalid barn date");
  d.setUTCDate(d.getUTCDate() + offset - (toMonday ? (d.getUTCDay() + 6) % 7 : 0));
  return d.toISOString().slice(0, 10);
}

const words = value => String(value || "").replace(/_/g, " ");

function Session({ item, date, onSelect }) {
  switch (item.kind) {
    case "program_work":
      return <>
        <span>Planned {words(item.planned)} · slot {item.slot}</span>{" "}
        <StatusPill tone="neutral">{words(item.state)}</StatusPill>{" "}
        <button type="button" className="underline min-h-[44px]" onClick={onSelect}
          aria-label={`View work record for ${date}, slot ${item.slot}`}>View work record</button>
      </>;
    case "lesson":
      return <>Lesson · {item.actual_recorded ? "Actual horse recorded" : "Planned horse"}
        {item.trainer_name && ` · ${item.trainer_name}`}{item.attendance && ` · ${words(item.attendance)}`}</>;
    case "training_log":
      return <>Training log{item.discipline && ` · ${item.discipline}`}{item.trainer_name && ` · ${item.trainer_name}`}</>;
    case "other_trainer_session":
      return <>Another trainer’s session</>;
    default:
      return <>Recorded session</>;
  }
}

export default function TrainingWeekPanel({ horseId, user, scope }) {
  if (!["admin", "barn_manager", "trainer"].includes(user?.role)) return null;
  return <HorseWeek key={JSON.stringify([horseId, user.id, user.role, scope.barnId])}
    horseId={horseId} user={user} scope={scope} />;
}

function HorseWeek({ horseId, user, scope }) {
  const [weekOf, setWeekOf] = useState("");
  const [selection, setSelection] = useState(null);
  const [terminal, setTerminal] = useState("");
  const [notice, setNotice] = useState(null);
  const outcome = useRef(null);
  const { requestConfig, capture } = scope;
  const signedOut = useCallback(() => { setNotice(null); setTerminal("signedOut"); }, []);
  const load = useCallback(async () => {
    const current = capture();
    let monday = weekOf;
    if (!monday) {
      const { data } = await api.get("/training/loggable-horses", requestConfig);
      monday = shiftDay(data?.date, 0, true);
    }
    if (!current()) return null;
    const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/training-week`,
      { ...requestConfig, params: { week_of: monday } });
    if (data?.horse?.id !== horseId || data.week_of !== monday || !Array.isArray(data.days) || data.days.length !== 7 ||
        !data.days.every((day, i) => day.date === shiftDay(monday, i) && Array.isArray(day.sessions)) ||
        !Array.isArray(data.limits)) throw new Error("Invalid week");
    return data;
  }, [capture, horseId, weekOf, requestConfig]);
  const read = useWeekRead(load, capture, signedOut);
  useEffect(() => { if (notice || terminal) outcome.current?.focus(); }, [notice, terminal]);
  const move = offset => {
    setSelection(null); setNotice(null);
    setWeekOf(shiftDay(read.data.week_of, offset));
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
  return <Card hover={false} className="mb-4 space-y-3">
    {notice && <p role="status" ref={outcome} tabIndex={-1}>{notice.line}</p>}
    {read.state !== "ready" ? <WeekReadState {...read} name="the training week" /> : <>
      <h2 className="font-display text-xl">Training week</h2>
      <div className="flex flex-wrap items-center gap-3">
        <button type="button" className="btn-secondary" onClick={() => move(-7)}>Previous week</button>
        <span>Week of {read.data.week_of} · {read.data.barn_timezone}</span>
        <button type="button" className="btn-secondary" onClick={() => move(7)}>Next week</button>
      </div>
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-3">
        {read.data.days.map(day => <section key={day.date} className="rounded border border-equine-hairline p-3">
          <h3 className="font-medium">{day.date}</h3>
          {day.review && <p className="mt-1"><StatusPill tone="warning">{day.review}</StatusPill></p>}
          {day.sessions.length ? <ul className="space-y-1 mt-2">{day.sessions.map((item, i) =>
            <li key={item.id || i}><Session item={item} date={day.date} onSelect={() => {
              setNotice(null); setSelection({ id: item.id, date: day.date });
            }} /></li>)}</ul> : <p>{read.data.truncated ? "No sessions returned for this day." : "No sessions recorded."}</p>}
        </section>)}
      </div>
      {read.data.truncated && <p>More records may exist for this week.</p>}
      <ul className="text-sm text-equine-inkMuted">{read.data.limits.map(line => <li key={line}>{line}</li>)}</ul>
      {selection && <TrainingWorkRecord key={selection.id} selection={selection} horseId={horseId} user={user} scope={scope}
        zone={read.data.barn_timezone} onSignedOut={signedOut} onRefused={refused} onSaved={saved} />}
    </>}
  </Card>;
}
