import React, { useCallback, useEffect, useId, useImperativeHandle, useRef, useState } from "react";
import { api, sessionIdentity } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import TrainingWorkRecord from "./TrainingWorkRecord";
import { useWeekRead, WeekReadState } from "./TrainingWeekRead";
import { readFailure } from "../lib/readFailure";
import { newRequestId } from "../lib/recordWrites";

function weekDate(monday, offset) {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(monday)) throw new Error("Invalid week");
  const d = new Date(`${monday}T00:00:00Z`);
  if (d.getUTCDay() !== 1 || d.toISOString().slice(0, 10) !== monday) throw new Error("Invalid week");
  d.setUTCDate(d.getUTCDate() + offset);
  return d.toISOString().slice(0, 10);
}

const words = value => String(value || "").replace(/_/g, " ");
const savedText = { exception: "Exception recorded.", correction: "Correction saved.", goals: "Goal links saved.",
  practice: "Practice links saved." };
// FF-13-R002 C3: who planned a day off, by the side the server names.
const DAY_OFF_SIDES = { owner: "the horse's owner", trainer: "the program trainer", barn: "barn management" };

function dayOffOf(day) {
  const off = day?.day_off;
  return off && typeof off === "object" && !Array.isArray(off) && typeof off.id === "string" && off.id ? off : null;
}

function DayOff({ day, working, onChange }) {
  const off = dayOffOf(day);
  const name = typeof off?.recorded_by_name === "string" && off.recorded_by_name.trim() ? off.recorded_by_name.trim() : null;
  const side = DAY_OFF_SIDES[off?.recorded_as];
  const busy = working === day.date;
  if (!off && day.may_plan_day_off !== true) return null;
  return <div className="mt-2 space-y-1" data-testid={`training-week-day-off-${day.date}`}>
    {off && <p>Day off{name || side ? ` · planned by ${name ? `${name}${side ? ` (${side})` : ""}` : side}` : ""}</p>}
    {off && off.may_remove === true && <button type="button" className="btn-secondary min-h-[44px]" disabled={Boolean(working)}
      data-testid={`training-week-remove-day-off-${day.date}`} onClick={() => onChange(day.date, off)}>
      {busy ? "Saving..." : "Remove Day Off"}</button>}
    {!off && <button type="button" className="btn-secondary min-h-[44px]" disabled={Boolean(working)}
      data-testid={`training-week-plan-day-off-${day.date}`} onClick={() => onChange(day.date, null)}>
      {busy ? "Saving..." : "Plan Day Off"}</button>}
  </div>;
}

function Session({ item, date, canOpenWork, onSelect }) {
  switch (item.kind) {
    case "program_work":
      return <>
        <span>Planned {words(item.planned)} · slot {item.slot}</span>{" "}
        <StatusPill tone="neutral">{words(item.state)}</StatusPill>{" "}
        {canOpenWork && typeof item.id === "string" && item.id && <button type="button" className="underline min-h-[44px]" onClick={onSelect}
          aria-label={`View work record for ${date}, slot ${item.slot}`}>View work record</button>}
      </>;
    case "lesson":
      return <>Lesson · {item.actual_recorded ? "Actual horse recorded" : "Planned horse"}
        {item.trainer_name && ` · ${item.trainer_name}`}{canOpenWork && item.attendance && ` · ${words(item.attendance)}`}</>;
    case "training_log":
      return <>Training log{item.discipline && ` · ${item.discipline}`}{item.trainer_name && ` · ${item.trainer_name}`}</>;
    case "ride_entry":
      // FF-13-R002 C2: a ride its rider added from their own device. Never its rider, as on the training log.
      return <>A ride{Number.isInteger(item.duration_min) && item.duration_min > 0 && ` · ${item.duration_min} min`}</>;
    case "other_trainer_session":
      return <>Another trainer’s session</>;
    default:
      return <>Recorded session</>;
  }
}

export default function TrainingWeekPanel({ horseId, user, scope, ownerView = false }) {
  if (scope.locked || !user?.id) return null;
  return <HorseWeek key={JSON.stringify([horseId, user.id, user.role, scope.barnId, ownerView, sessionIdentity?.version()])}
    horseId={horseId} user={user} scope={scope} ownerView={ownerView} />;
}

function HorseWeek({ scope, ...props }) {
  const [page, setPage] = useState({ weekOf: null, returnTo: null });
  const currentVisit = useRef(null);
  const inFlight = useRef(new Set());
  const [pendingKeys, setPendingKeys] = useState([]);
  const captureScope = scope.capture;
  const capture = useCallback(() => {
    const current = captureScope();
    const session = sessionIdentity?.version();
    return () => current() && session === sessionIdentity?.version();
  }, [captureScope]);
  // Week navigation replaces the editor, but the mounted horse still owns its outstanding command.
  const beginCommand = key => {
    const commands = inFlight.current;
    if (commands.has(key)) return null;
    commands.add(key);
    setPendingKeys([...commands]);
    return () => {
      commands.delete(key);
      setPendingKeys([...commands]);
    };
  };
  return <WeekPage key={page.weekOf || "current"} {...props} scope={{ ...scope, capture }} {...page} setPage={setPage}
    currentVisit={currentVisit} pendingKeys={pendingKeys} beginCommand={beginCommand} />;
}

function WeekPage({ horseId, user, scope, ownerView, weekOf, returnTo, setPage, currentVisit, pendingKeys, beginCommand }) {
  const canOpenWork = !ownerView && ["admin", "barn_manager", "trainer"].includes(user.role);
  const [selection, setSelection] = useState(null);
  const [terminal, setTerminal] = useState("");
  const [notice, setNotice] = useState(null);
  const outcome = useRef(null);
  const selectedDetail = useRef(null);
  const visitId = useId();
  const { requestConfig, capture } = scope;
  const signedOut = useCallback(() => {
    if (currentVisit.current?.id !== visitId) return;
    currentVisit.current = null;
    setNotice(null);
    setTerminal("signedOut");
  }, [currentVisit, visitId]);
  const load = useCallback(async (requestedWeek = weekOf) => {
    const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/training-week`,
      // FF-13-R002 C2 and C3: this screen shows rider-added rides and planned days off, so it asks for both.
      { ...requestConfig, params: requestedWeek === null ? { rides: "shown", days_off: "shown" } :
        { week_of: requestedWeek, rides: "shown", days_off: "shown" } });
    if (data?.horse?.id !== horseId || (requestedWeek !== null && data.week_of !== requestedWeek)) throw new Error("Invalid week");
    const dates = Array.from({ length: 7 }, (_, i) => weekDate(data.week_of, i));
    if (!Array.isArray(data.days) || !data.days.length ||
        !data.days.every((day, i) => dates.includes(day?.date) && Array.isArray(day.sessions) &&
          day.sessions.every(item => item !== null && typeof item === "object" && !Array.isArray(item)) &&
          (i === 0 || day.date > data.days[i - 1].date)) ||
        !Array.isArray(data.limits)) throw new Error("Invalid week");
    return data;
  }, [horseId, weekOf, requestConfig]);
  const read = useWeekRead(load, capture, signedOut, { retainOnRefreshFailure: true });
  // Whether this visit has shown the card: a week, or a failed read with Try again. A refusal before then is the first
  // answer (programs off, or a week this person is not admitted to), so the current week stays silent; a refusal
  // after it, including one that answers Try again, is said aloud.
  const [seen, setSeen] = useState(false);
  useEffect(() => { if (read.state !== "loading" && read.state !== "refused") setSeen(true); }, [read.state]);
  const refreshWeek = read.refresh;
  const displayedMonday = terminal ? null : read.data?.week_of;
  // An explicit return may still be loading a pre-commit snapshot. Refresh supersedes that GET.
  const monday = displayedMonday ?? (["loading", "refreshing"].includes(read.state) ? weekOf : null);
  useImperativeHandle(currentVisit, () => terminal ? null : ({
    id: visitId,
    monday,
    synchronize(result, rowId, savedVersion) {
      const detail = selectedDetail.current?.id === rowId ? selectedDetail.current : null;
      if (result === "saved" || result === "conflict") {
        refreshWeek(monday);
        if (result === "saved") detail?.reconcile(savedVersion);
        else detail?.refresh();
      } else if (result === "refused") detail?.reauthorize();
    },
  }), [terminal, visitId, monday, refreshWeek]);
  useEffect(() => { if (notice || terminal) outcome.current?.focus(); }, [notice, terminal]);
  // FF-13-R002 C3: one day-off change at a time. Either answer reads the week again, which shows how that read went.
  const dayOffBusy = useRef(false);
  const [dayOffWorking, setDayOffWorking] = useState(null);
  // One request id per change: the same change sent again after its answer was lost carries the same id, so the
  // server answers it as the first and makes it once. An answer, either way, settles it: the next change is new.
  const dayOffAttempt = useRef(null);
  const changeDayOff = async (date, off) => {
    if (dayOffBusy.current || !displayedMonday) return;
    dayOffBusy.current = true;
    setDayOffWorking(date);
    setNotice(null);
    const current = capture();
    const horse = encodeURIComponent(horseId);
    const change = JSON.stringify(off ? ["remove", off.id] : ["plan", date]);
    if (dayOffAttempt.current?.change !== change) dayOffAttempt.current = { change, id: newRequestId() };
    const request_id = dayOffAttempt.current.id;
    try {
      if (off) await api.post(`/horses/${horse}/training-week/days-off/${encodeURIComponent(off.id)}/remove`, { request_id }, requestConfig);
      else await api.post(`/horses/${horse}/training-week/days-off`, { date, request_id }, requestConfig);
      dayOffAttempt.current = null;
      if (current()) setNotice({ line: off ? `Day off removed for ${date}.` : `Day off planned for ${date}.` });
    } catch (error) {
      if (error?.response?.status && error.response.status < 500) dayOffAttempt.current = null;
      if (!current()) return;
      if (readFailure(error) === "signedOut") {
        signedOut();
        return;
      }
      const status = error?.response?.status;
      const detail = error?.response?.data?.detail;
      const words = status && status < 500 && typeof detail === "string" && detail.trim() ? detail.trim() :
        `Could not confirm the day off for ${date}. Try again.`;
      setNotice({ line: `${words} Reading this week again.` });
    } finally {
      dayOffBusy.current = false;
      setDayOffWorking(null);
    }
    if (current()) read.refresh(displayedMonday);
  };
  const move = offset => {
    const monday = read.data.week_of;
    setPage({ weekOf: weekDate(monday, offset), returnTo: monday });
  };
  const settleCommand = (result, action, row, originatingEditor, savedVersion) => {
    const visit = currentVisit.current;
    if (!displayedMonday || visit?.monday !== displayedMonday) return false;
    if (visit.id !== visitId) {
      visit.synchronize(result, row.id, savedVersion);
      return false;
    }
    const record = `${row.date}, slot ${row.slot}`;
    const detail = selectedDetail.current?.id === row.id ? selectedDetail.current : null;
    switch (result) {
      case "signedOut":
        signedOut();
        break;
      case "refused":
        if (originatingEditor) {
          // Preserve the current editor's neutral refusal. A detached refusal belongs to its record alone.
          currentVisit.current = null;
          setNotice(null);
          setTerminal("refused");
        } else {
          setNotice({ line: `The change to the work record for ${record} is unavailable.` });
          detail?.reauthorize();
        }
        break;
      case "conflict":
        setNotice({ line: originatingEditor ? "The record needs another review. Loading the current version." :
          `The record for ${record} needs another review. Refreshing this week.` });
        read.refresh(displayedMonday);
        detail?.refresh();
        break;
      case "invalid":
        setNotice({ line: originatingEditor ? "Check the choices and try again." : `Check the choices for ${record} and try again.` });
        break;
      case "saved":
        setNotice({ line: savedText[action] });
        if (!originatingEditor) detail?.reconcile(savedVersion);
        if (action === "exception") {
          if (originatingEditor) setSelection(selected => selected === selection ? null : selected);
          read.refresh(displayedMonday);
        }
        break;
      default:
        setNotice({ line: `Could not confirm the change for ${record}. Try again.` });
    }
    return true;
  };
  if (terminal) return <div tabIndex={-1} ref={outcome}><WeekReadState state={terminal} /></div>;
  // The current week renders nothing while its first read is loading or after that read is refused, so the horse
  // profile's Training tab shows no card when programs are off. The owner view also hides a later refusal.
  if (weekOf === null && (read.state === "loading" || read.state === "refused") && (ownerView || !seen)) return null;
  const showSelectedWork = canOpenWork && selection && read.data?.days.some(day => day.date === selection.date &&
    day.sessions.some(item => item.kind === "program_work" && item.id === selection.id));
  return <Card hover={false} className="mb-4 space-y-3">
    {notice && displayedMonday && <p role="status" ref={outcome} tabIndex={-1}>{notice.line}</p>}
    {read.state !== "ready" ? <>
      <WeekReadState {...read} name="the training week"
        retry={displayedMonday ? () => read.refresh(displayedMonday) : read.retry} />
      {read.state === "refused" && returnTo && <button type="button" className="btn-secondary"
        onClick={() => setPage({ weekOf: returnTo, returnTo: null })}>Return to week of {returnTo}</button>}
    </> : <>
      <h2 className="font-display text-xl">Training Week</h2>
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
          <DayOff day={day} working={dayOffWorking} onChange={changeDayOff} />
          {day.sessions.length ? <ul className="space-y-1 mt-2">{day.sessions.map((item, i) =>
            <li key={item.id || i}><Session item={item} date={day.date} canOpenWork={canOpenWork} onSelect={() => {
              setNotice(null);
              setSelection(selected => selected && selected.id === item.id && selected.date === day.date ?
                selected : { id: item.id, date: day.date });
            }} /></li>)}</ul> : <p>No sessions to show for this day.</p>}
        </section>)}
      </div>
      {read.data.truncated && <p>More records may exist for this week.</p>}
      <ul className="text-sm text-equine-inkMuted">{read.data.limits.map(line => <li key={line}>{line}</li>)}</ul>
    </>}
    {showSelectedWork && <TrainingWorkRecord key={selection.id} selection={selection} horseId={horseId} user={user} scope={scope}
      zone={read.data.barn_timezone} detailRef={selectedDetail} pendingKeys={pendingKeys} beginCommand={beginCommand}
      onSignedOut={signedOut} onSettlement={settleCommand} />}
  </Card>;
}
