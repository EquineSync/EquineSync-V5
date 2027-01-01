// FF-13-R003. The programs read determines whether Training offers this workspace.
// All queue dates come from a barn-local server answer or an explicit day selection.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { readFailure } from "../lib/readFailure";
import { Card, StatusPill } from "./Primitives";
import SignInAgain from "./SignInAgain";
import TrainingWorkPlan from "./TrainingWorkPlan";
import TrainingWorkSession from "./TrainingWorkSession";
import WorkUpdatePublication, { publicationChoice, usePublicationSession } from "./SelectedTrainingUpdate";
import { isRow } from "../hooks/useWidgetRead";
import { activityName, workChoiceLabels } from "../lib/trainingWork";
import TrainingProgramsLink from "../features/trainingPrograms/TrainingProgramsLink";

function Unavailable({ kind, focus = false }) {
  const ref = useRef(null);
  useEffect(() => { if (focus) ref.current?.focus(); }, [focus, kind]);
  return <div ref={ref} tabIndex={-1}>
    {kind === "signedOut" ? <SignInAgain testid="program-work" /> : <p role="status">Training work is unavailable.</p>}
  </div>;
}

const actionClass = "min-h-[44px] underline focus-visible:outline";
function validWork(row) {
  return isRow(row) && typeof row.horse_id === "string" && /^\d{4}-\d{2}-\d{2}$/.test(row.date) &&
    Number.isInteger(row.slot) && Number.isInteger(row.version) && ["open", "completed", "exception"].includes(row.state) &&
    (row.state !== "completed" || (Array.isArray(row.completion?.segments) && row.completion.segments.every(segment => typeof segment?.category === "string")));
}

// A horse, date and slot can refer to different enrollments across outcomes.
function workContexts(rows) {
  const groups = new Map();
  for (const row of rows) {
    if (!row.enrollment_id) continue;
    const key = JSON.stringify([row.horse_id, row.date, row.slot]);
    if (!groups.has(key)) groups.set(key, []);
    groups.get(key).push(row);
  }
  const contexts = new Set();
  for (const group of groups.values()) {
    if (new Set(group.map(row => row.enrollment_id)).size < 2) continue;
    for (const row of group) {
      contexts.add(row.id);
    }
  }
  return contexts;
}

function WorkList({ title, items, empty, truncated, horseName, contexts, onSelect }) {
  return <section aria-label={title} className="mt-5">
    <h3 className="font-medium">{title}</h3>
    {items.length === 0 ? <p className="text-equine-inkMuted">{truncated ? "No items shown in this part of the limited queue." : empty}</p> : (
      <ul className="divide-y divide-equine-hairline">
        {items.map(row => {
          const actionable = Boolean(onSelect) && row.state !== "exception";
          const showEnrollment = contexts.has(row.id) || (truncated === true && actionable);
          const context = showEnrollment && row.enrollment_id ? `Enrollment ${row.enrollment_id}` : null;
          const name = horseName(row.horse_id);
          const action = row.state === "open" ? "Record completion" : "Review session";
          const actionName = `${action} for ${name}, ${row.date}, slot ${row.slot}${context ? `, ${context}` : ""}`;
          return <li key={row.id} className="flex flex-wrap items-center gap-x-3 py-2">
            <span>{name}</span>
            <time dateTime={row.date}>{row.date}</time>
            <span>Slot {row.slot}</span>
            <span>Planned activity · {activityName(row.planned_category)}</span>
            {context && <span>{context}</span>}
            <StatusPill tone={row.state === "completed" ? "success" : "neutral"}>
              {{ open: "Open", completed: "Completed", exception: "Exception recorded" }[row.state]}
            </StatusPill>
            {actionable && <button className={actionClass} type="button"
              aria-label={actionName} onClick={() => onSelect(row, context)}>{action}</button>}
          </li>;
        })}
      </ul>
    )}
  </section>;
}

// A new queue read may confirm the same decision with newer notes or a publication marker.
function matchingPublication(held, row) {
  return held && held.id === row?.id && held.key === publicationChoice(row)?.key ? held : null;
}

function DayQueue({ user, requestConfig, horses, onUnavailable, busy, onBusyChange, selected, setSelected, setHeldPublication }) {
  const [today, setToday] = useState("");
  const [day, setDay] = useState("");
  const [read, setRead] = useState({ status: "loading" });
  const [retry, setRetry] = useState(0);
  const [planning, setPlanning] = useState(false);
  const generation = useRef(0);
  const heading = useRef(null);
  const returning = useRef(false);
  useEffect(() => {
    const current = ++generation.current;
    let live = true;
    const isStale = () => !live || generation.current !== current;
    async function load() {
      setSelected(null);
      setRead({ status: "loading" });
      try {
        let requested = day;
        if (!requested) {
          const { data } = await api.get("/training/loggable-horses", requestConfig);
          if (isStale()) return;
          if (!/^\d{4}-\d{2}-\d{2}$/.test(data?.date)) throw new Error();
          requested = data.date;
          setToday(requested);
        }
        const { data } = await api.get("/training-work/queue", { ...requestConfig, params: { date: requested } });
        if (isStale()) return;
        if (data?.date !== requested || ![data.open, data.outside_enrollment, data.settled_for_this_day]
          .every(rows => Array.isArray(rows) && rows.every(validWork))) throw new Error();
        setHeldPublication(held => {
          if (!held || held.date !== requested) return held;
          const row = data.settled_for_this_day.find(item => item.id === held.id);
          return !row && data.truncated === true ? held : matchingPublication(held, row);
        });
        setRead({ status: "ready", data });
      } catch (error) {
        if (isStale()) return;
        const kind = readFailure(error);
        if (kind === "failed") setRead({ status: "failed" });
        else onUnavailable(kind);
      }
    }
    load();
    return () => { live = false; };
  }, [day, requestConfig, retry, onUnavailable, setHeldPublication, setSelected]);

  useEffect(() => {
    if (returning.current && read.status !== "loading") {
      heading.current?.focus();
      returning.current = false;
    }
  }, [read]);

  const handleWorkUnavailable = useCallback(kind => {
    if (kind !== "refused") {
      onUnavailable(kind);
      return;
    }
    returning.current = true;
    setSelected(null);
    setHeldPublication(held => held?.id === selected?.row.id ? null : held);
    setRead({ status: "workRefused" });
  }, [onUnavailable, selected, setSelected, setHeldPublication]);

  function refreshQueue() {
    setRead({ status: "loading" });
    setRetry(n => n + 1);
  }
  function returnToQueue(targetDay) {
    returning.current = true;
    setSelected(null);
    if (targetDay) setDay(targetDay);
    refreshQueue();
  }
  function chooseDay(next) {
    generation.current++;
    setSelected(null);
    setPlanning(false);
    setRead({ status: "loading" });
    setDay(next);
  }
  function update(row) {
    setHeldPublication(held => held?.id === row.id ? matchingPublication(held, row) : held);
    setSelected(previous => ({ ...previous, row }));
    setRead(previous => {
      if (previous.status !== "ready") return previous;
      const data = previous.data;
      const settled = data.settled_for_this_day.filter(item => item.id !== row.id);
      if (row.date === data.date) settled.push(row);
      return { status: "ready", data: { ...data, open: data.open.filter(item => item.id !== row.id), settled_for_this_day: settled } };
    });
  }
  function review(row, context) {
    setSelected({ row, context });
    setPlanning(false);
  }
  const requireReread = useCallback(() => {
    setSelected(previous => previous && { ...previous, needsReread: true });
  }, [setSelected]);
  const data = read.data;
  const queueRows = data ? [...data.open, ...data.outside_enrollment, ...data.settled_for_this_day] : [];
  const contexts = workContexts(queueRows);
  const horseLabels = workChoiceLabels(horses.map(horse => [horse.id, horse.name]), "horse", data?.truncated === true);
  const horseName = id => horseLabels.get(id) || id;
  return <>
    <h2 ref={heading} tabIndex={-1} className="font-display text-2xl">Training Work</h2>
    <fieldset disabled={busy}>
      {today && <label className="flex flex-wrap items-center gap-2 mt-3">Review day
        <input type="date" className="border rounded p-2" value={day || today} max={today}
          onChange={event => {
            const { value, validity } = event.currentTarget;
            if (value && validity.valid && value <= today) chooseDay(value);
          }} />
      </label>}
      {read.status === "loading" && <p role="status">Loading training work…</p>}
      {read.status === "failed" && <p role="alert">Training work could not be loaded.{" "}
        <button className={actionClass} onClick={refreshQueue}>Try again</button></p>}
      {read.status === "workRefused" && <>
        <p role="status">This work is unavailable.</p>
        <button type="button" className={actionClass} onClick={() => returnToQueue(day || today)}>Reload work queue</button>
      </>}
      {data && <>
        {selected ? <TrainingWorkSession key={selected.row.id} row={selected.row} user={user} workContext={selected.context} requestConfig={requestConfig}
          horseName={horseName(selected.row.horse_id)} onBusyChange={onBusyChange} onUpdate={update} onUnavailable={handleWorkUnavailable}
          onClose={returnToQueue} onChanged={requireReread} /> : <>
          <button type="button" className={actionClass} aria-expanded={planning}
            onClick={() => setPlanning(!planning)}>{planning ? "Close work planner" : "Plan day-assigned work"}</button>
          {data.truncated && <p role="status">This queue is limited. More work may be recorded.</p>}
          <WorkList truncated={data.truncated} title="Open This Day" empty="No open work for this day." items={data.open.filter(r => !r.carried_from_earlier_day)}
            horseName={horseName} contexts={contexts} onSelect={review} />
          <WorkList truncated={data.truncated} title="Earlier Open Work" empty="No earlier work is still open." items={data.open.filter(r => r.carried_from_earlier_day)}
            horseName={horseName} contexts={contexts} onSelect={review} />
          <WorkList truncated={data.truncated} title="Outside Enrollment" empty="No open work outside its enrollment period." items={data.outside_enrollment} horseName={horseName} contexts={contexts} />
          <WorkList truncated={data.truncated} title="Settled This Day" empty="No outcomes recorded for this day." items={data.settled_for_this_day}
            horseName={horseName} contexts={contexts} onSelect={review} />
        </>}
      </>}
    </fieldset>
    {planning && <TrainingWorkPlan user={user} requestConfig={requestConfig} today={day || today}
      queueReady={read.status === "ready"} onSaved={refreshQueue} onUnavailable={onUnavailable} onBusyChange={onBusyChange} />}
  </>;
}

export default function TrainingWorkQueue(props) {
  const session = usePublicationSession();
  return <WorkQueue key={session} {...props} />;
}

function WorkQueue({ user, requestConfig, horses }) {
  const [status, setStatus] = useState("checking");
  const [open, setOpen] = useState(false);
  const [busy, setBusy] = useState(false);
  const [attempt, setAttempt] = useState(0);
  const [selected, setSelected] = useState(null);
  const [heldPublication, setHeldPublication] = useState(null);
  const unavailable = useCallback(kind => {
    setSelected(null);
    setHeldPublication(null);
    setStatus(kind);
  }, []);
  useEffect(() => {
    let live = true;
    api.get("/training-programs", requestConfig).then(({ data }) => {
      if (live) setStatus(Array.isArray(data?.items) ? "offered" : "failed");
    }).catch(error => {
      if (!live) return;
      const kind = readFailure(error);
      setStatus(kind === "refused" ? "hidden" : kind);
    });
    return () => { live = false; };
  }, [requestConfig, attempt]);
  if (status === "checking" || status === "hidden") return null;
  if (status === "refused" || status === "signedOut") return <Unavailable kind={status} focus={open} />;
  if (status === "failed") return <p role="alert">Training work could not be checked.{" "}
    <button className={actionClass} onClick={() => { setStatus("checking"); setAttempt(n => n + 1); }}>Try again</button></p>;
  const current = open && !selected?.needsReread ? publicationChoice(selected?.row) : null;
  // Keep the approved publisher mounted. Only the selection from the open queue can show it.
  const publishers = current ? [current] : [];
  if (heldPublication && heldPublication.key !== current?.key) publishers.push(heldPublication);
  return <>
    <TrainingProgramsLink user={user} />
    <button type="button" className={actionClass} disabled={busy} aria-expanded={open} onClick={() => {
      setSelected(null);
      setOpen(!open);
    }}>
      {open ? "Close training work" : "Training work"}
    </button>
    <Card hidden={!open} hover={false} className="mb-5" data-sentry-block>
      {open && <DayQueue user={user} requestConfig={requestConfig} horses={horses} onUnavailable={unavailable} busy={busy}
        onBusyChange={setBusy} selected={selected} setSelected={setSelected} setHeldPublication={setHeldPublication} />}
      {publishers.length > 0 && <fieldset disabled={busy}>
        {publishers.map(work => <WorkUpdatePublication key={work.key} work={work} foreground={work.key === current?.key}
          disabled={busy} otherPending={heldPublication?.pending && heldPublication.key !== work.key}
          retain={setHeldPublication} onSignedOut={() => unavailable("signedOut")} />)}
      </fieldset>}
    </Card>
  </>;
}
