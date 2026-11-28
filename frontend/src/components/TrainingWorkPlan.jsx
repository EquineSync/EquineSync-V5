import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { workCategories } from "../lib/trainingWork";
import { readFailure } from "../lib/readFailure";
import { useRequestIds } from "../lib/riderAssessments";
import useWidgetRead, { isRow } from "../hooks/useWidgetRead";
import SignInAgain from "./SignInAgain";

const controlClass = "block border rounded px-2 py-1 min-h-[44px] w-full";
const horsesFrom = (data) => Array.isArray(data) && data.every(isRow) ? data : null;

function ReadState({ read, retry, noun, unavailable }) {
  const { status } = read;
  useEffect(() => {
    if (status === "signedOut" || status === "refused") unavailable(status);
  }, [status, unavailable]);
  if (status === "loading") return <p role="status">Loading {noun.toLowerCase()}…</p>;
  if (status === "failed") return <div>
    <p role="status">{noun} could not be loaded.</p>
    <button type="button" className="btn-utility" onClick={retry} disabled={read.retrying}>Try again</button>
  </div>;
  return null;
}

function PlanEnrollment({ user, horseId, today, requestConfig, onSaved, unavailable, busy, setBusy }) {
  const pick = useCallback(data => (
    data?.horse_id === horseId && Array.isArray(data.items) && data.items.every(row => isRow(row) && row.horse_id === horseId)
      ? data.items : null
  ), [horseId]);
  const [read, retry] = useWidgetRead(`/horses/${encodeURIComponent(horseId)}/training-enrollments`, pick, requestConfig);
  const [enrollmentId, setEnrollmentId] = useState("");
  const [day, setDay] = useState(today);
  const [slot, setSlot] = useState("1");
  const [category, setCategory] = useState("");
  const [notice, setNotice] = useState(null);
  const outcome = useRef(null);
  const gate = useRef(false);
  const live = useRef(false);
  const { idFor, reset } = useRequestIds();
  useEffect(() => {
    live.current = true;
    return () => { live.current = false; };
  }, []);
  useEffect(() => { if (notice) outcome.current?.focus(); }, [notice]);

  if (read.status !== "answered") return <ReadState read={read} retry={retry} noun="Enrollments" unavailable={unavailable} />;
  const eligible = read.rows.filter(row => row.state === "accepted" &&
    (user.role !== "trainer" || row.trainer_user_id === user.id));
  if (!eligible.length) return <p role="status">No accepted enrollments are available to plan work for this horse.</p>;
  const enrollment = eligible.find(row => row.id === enrollmentId);

  async function submit(event) {
    event.preventDefault();
    if (gate.current || !enrollment || !day || !category) return;
    gate.current = true;
    setBusy(true);
    setNotice(null);
    const fields = { date: day, slot: Number(slot), planned_category: category };
    const body = { ...fields, request_id: idFor([enrollment.id, fields]) };
    try {
      const { data } = await api.post(`/training-enrollments/${encodeURIComponent(enrollment.id)}/work`, body, requestConfig);
      if (!live.current) return;
      const planned = data?.items?.[0];
      const dates = data?.created_dates;
      const matchingItem = Array.isArray(data?.items) && data.items.length === 1 && isRow(planned) &&
        planned.enrollment_id === enrollment.id && planned.horse_id === horseId &&
        planned.date === day && planned.slot === fields.slot && planned.planned_category === category;
      const matchingDates = Array.isArray(dates) && (dates.length === 0 || (dates.length === 1 && dates[0] === day));
      if (!matchingItem || !matchingDates) throw new Error("Missing plan receipt");
      reset();
      setNotice({ text: data.created_dates.includes(day) ? `Work planned for ${day}.` : `Work was already planned for ${day}.` });
      onSaved?.(data.items, planned.date);
    } catch (error) {
      if (!live.current) return;
      const kind = readFailure(error);
      if (kind === "signedOut" || kind === "refused") { unavailable(kind); return; }
      const status = error?.response?.status;
      if (status === 409 || status === 422) {
        reset();
        setNotice({ text: "This plan could not be saved. Review the date, slot and enrollment." });
      } else {
        setNotice({ text: "We couldn’t confirm this plan. Try planning the same work again." });
      }
    } finally {
      if (live.current) { gate.current = false; setBusy(false); }
    }
  }

  return <form onSubmit={submit} className="space-y-3" onChange={() => setNotice(null)}>
    <fieldset className="space-y-3" disabled={busy}>
      <label className="block">Enrollment
        <select className={controlClass} required value={enrollmentId} onChange={e => setEnrollmentId(e.target.value)}>
          <option value="">Choose an enrollment</option>
          {eligible.map(row => <option key={row.id} value={row.id}>{row.terms?.name || row.id}</option>)}
        </select>
      </label>
      {enrollment && <>
        <label className="block">Work date
          <input className={controlClass} required type="date" value={day} min={enrollment.effective_from}
            max={enrollment.effective_to || undefined} onChange={e => setDay(e.target.value)} />
        </label>
        <label className="block">Session slot
          <select className={controlClass} value={slot} onChange={e => setSlot(e.target.value)}>
            {[1, 2, 3].map(number => <option key={number} value={number}>{number}</option>)}
          </select>
        </label>
        <label className="block">Planned activity
          <select className={controlClass} required value={category} onChange={e => setCategory(e.target.value)}>
            <option value="">Choose the planned activity</option>
            {Object.entries(workCategories).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <button type="submit" className="btn-primary" disabled={!day || !category || busy}>
          {busy ? "Planning…" : "Plan work"}
        </button>
      </>}
    </fieldset>
    {notice && <p role="status" ref={outcome} tabIndex={-1}>{notice.text}</p>}
  </form>;
}

function PlanHorses({ user, requestConfig, today, onSaved, onUnavailable, onBusyChange }) {
  const [read, retry] = useWidgetRead("/horses", horsesFrom, requestConfig);
  const [horseId, setHorseId] = useState("");
  const [busy, setBusy] = useState(false);
  const changeBusy = value => {
    setBusy(value);
    onBusyChange?.(value);
  };
  const [terminal, setTerminal] = useState(null);
  const terminalOutcome = useRef(null);
  useEffect(() => {
    if (terminal) {
      terminalOutcome.current?.focus();
      onUnavailable?.(terminal);
    }
  }, [terminal, onUnavailable]);
  if (terminal) return <div ref={terminalOutcome} tabIndex={-1}>
    {terminal === "signedOut" ? <SignInAgain testid="work-plan" /> : <p role="status">Work planning is unavailable.</p>}
  </div>;
  if (read.status !== "answered") return <ReadState read={read} retry={retry} noun="Horses" unavailable={setTerminal} />;
  if (!read.rows.length) return <p role="status">No horses are available to plan work.</p>;
  return <section aria-label="Plan day-assigned work" className="space-y-3">
    <label className="block">Horse
      <select className={controlClass} value={horseId} onChange={e => setHorseId(e.target.value)} disabled={busy}>
        <option value="">Choose a horse</option>
        {read.rows.map(horse => <option key={horse.id} value={horse.id}>{horse.name || horse.id}</option>)}
      </select>
    </label>
    {horseId && <PlanEnrollment key={horseId} {...{ user, horseId, today, requestConfig, onSaved, busy }} setBusy={changeBusy}
      unavailable={setTerminal} />}
  </section>;
}

// The enclosing work queue is the programs switch probe. It opens this form only after an authorized response.
export default function TrainingWorkPlan(props) {
  const { user, requestConfig } = props;
  if (!user?.id || !["trainer", "barn_manager", "admin"].includes(user.role)) return null;
  return <PlanHorses key={JSON.stringify([user.id, user.role, requestConfig?._expectedBarn])} {...props} />;
}
