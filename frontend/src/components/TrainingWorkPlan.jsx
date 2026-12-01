import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { workCategories, workChoiceLabels } from "../lib/trainingWork";
import { cleanName } from "../lib/eventRiderLabels";
import { readFailure } from "../lib/readFailure";
import { useRequestIds } from "../lib/riderAssessments";
import { isRow } from "../hooks/useWidgetRead";
import { OptionPages, useWorkOptions } from "./TrainingWorkOptions";
import SignInAgain from "./SignInAgain";

const controlClass = "block border rounded px-2 py-1 min-h-[44px] w-full";
const isoDay = /^\d{4}-\d{2}-\d{2}$/;
const planningRow = row => typeof row.horse_id === "string" && row.horse_id &&
  typeof row.horse_name === "string" && typeof row.label === "string" && isoDay.test(row.effective_from) &&
  (row.effective_to === null || isoDay.test(row.effective_to));
const enrollmentNameKey = label => cleanName(label).toLowerCase();

function PlanEnrollment({ eligible, horseId, today, requestConfig, onSaved, unavailable, busy, queueReady, loadingPage, partial, setBusy }) {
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

  const nameCounts = new Map();
  for (const { label } of eligible) {
    const key = enrollmentNameKey(label);
    nameCounts.set(key, (nameCounts.get(key) || 0) + 1);
  }
  const enrollment = eligible.find(row => row.id === enrollmentId);
  const canSubmit = queueReady && !loadingPage && !busy && enrollment && day && category;

  async function submit(event) {
    event.preventDefault();
    if (!canSubmit || gate.current) return;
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

  return <form onSubmit={submit} className="space-y-3" onChange={() => { if (queueReady) setNotice(null); }}>
    <fieldset className="space-y-3" disabled={busy}>
      <label className="block">Enrollment
        <select className={controlClass} required value={enrollmentId} onChange={e => setEnrollmentId(e.target.value)}>
          <option value="">Choose an enrollment</option>
          {eligible.map(row => <option key={row.id} value={row.id}>
            {row.label}{(partial || nameCounts.get(enrollmentNameKey(row.label)) > 1) &&
              ` · ${row.effective_from} – ${row.effective_to || "ongoing"} · ${row.id}`}
          </option>)}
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
        <button type="submit" className="btn-primary" disabled={!canSubmit}>
          {busy ? "Planning…" : "Plan work"}
        </button>
      </>}
    </fieldset>
    {notice && <p role="status" ref={outcome} tabIndex={-1}>{notice.text}</p>}
  </form>;
}

function PlanHorses({ requestConfig, today, queueReady = true, onSaved, onUnavailable, onBusyChange }) {
  const [horseId, setHorseId] = useState("");
  const [busy, setBusy] = useState(false);
  const changeBusy = value => {
    setBusy(value);
    onBusyChange?.(value);
  };
  const [terminal, setTerminal] = useState(null);
  const read = useWorkOptions("/training-work/planning-options", requestConfig, planningRow, setTerminal);
  const horsePicker = useRef(null);
  const partial = Boolean(read.next);
  const horses = workChoiceLabels(read.rows.map(row => [row.horse_id, row.horse_name]), "horse", partial);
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
  if (read.status === "ready" && !horses.size) return <p role="status">No horses are available to plan work.</p>;
  return <section aria-label="Plan day-assigned work" className="space-y-3">
    <OptionPages read={read} noun="Planning options" disabled={busy} pickerRef={horsePicker} />
    {horses.size > 0 && <>
      <label className="block">Horse
        <select ref={horsePicker} className={controlClass} value={horseId} onChange={e => setHorseId(e.target.value)} disabled={busy || !queueReady}>
          <option value="">Choose a horse</option>
          {Array.from(horses, ([id, label]) => <option key={id} value={id}>{label}</option>)}
        </select>
      </label>
      {horseId && <PlanEnrollment key={horseId} eligible={read.rows.filter(row => row.horse_id === horseId)}
        {...{ horseId, today, requestConfig, onSaved, busy, partial, queueReady }}
        loadingPage={read.status === "loading"} setBusy={changeBusy} unavailable={setTerminal} />}
    </>}
  </section>;
}

// The enclosing work queue is the programs switch probe. It opens this form only after an authorized response.
export default function TrainingWorkPlan(props) {
  const { user, requestConfig } = props;
  if (!user?.id || !["trainer", "barn_manager", "admin"].includes(user.role)) return null;
  return <PlanHorses key={JSON.stringify([user.id, user.role, requestConfig?._expectedBarn])} {...props} />;
}
