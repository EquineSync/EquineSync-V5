import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { Card } from "./Primitives";
import CalendarLinks, { RemovableCalendarLinks } from "./CalendarLinks";
import CalendarImportPreview, { CalendarTrainerSelect, ImportResults, summarizeImport } from "./CalendarImportPreview";

const MAX_FILE_BYTES = 5_000_000;

function readFile(file) {
  return new Promise((resolve, reject) => {
    const reader = new FileReader();
    reader.onload = () => resolve(reader.result);
    reader.onerror = () => reject(new Error("Calendar file unavailable"));
    reader.readAsText(file);
  });
}

async function trainerOptions(requestConfig) {
  try {
    const { data } = await api.get("/calendar-import/trainer-options", requestConfig);
    if (Array.isArray(data?.trainers)) return { trainers: data.trainers, trainerListFailed: false };
  } catch { /* Existing connections can still be used. */ }
  return { trainers: [], trainerListFailed: true };
}

function CalendarFile({ scope, user, trainers, onImported, onMutationPending, onTargetRefused, onUnconfirmed }) {
  const [file, setFile] = useState(null);
  const [target, setTarget] = useState("");
  const [review, setReview] = useState(null);
  const [outcome, setOutcome] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  const generation = useRef(0);
  useEffect(() => () => { generation.current += 1; }, []);
  const clearReview = () => { generation.current += 1; setReview(null); setOutcome(null); setMessage(""); };
  const trainer = trainers ? trainers.find(person => person.id === target)?.id : user.id;

  const submit = async rows => {
    if (busy || !file || !trainer || (rows && !review)) return;
    const current = scope.capture();
    const turn = ++generation.current;
    const active = () => current() && turn === generation.current;
    if (rows) onMutationPending(true);
    setBusy(true); setMessage(""); setOutcome(null);
    setReview(null);
    try {
      // Confirm the exact text reviewed. Clear it on changes to the file, trainer or workspace.
      const ics = rows ? review.ics : await readFile(file);
      if (!active()) return;
      const url = rows ? "/calendar-import/commit" : "/calendar-import/preview";
      const body = { ics, trainer_user_id: trainer, ...(rows ? { rows } : {}) };
      const { data } = await api.post(url, body, scope.requestConfig);
      if (!active()) return;
      if (rows) {
        if (Array.isArray(data?.results)) setOutcome(summarizeImport(review.data, data.results));
        else onUnconfirmed();
      } else if (Array.isArray(data?.rows)) {
        setReview({ ics, data });
      } else {
        setMessage("The result could not be confirmed. Check the schedule and preview the file again.");
      }
    } catch (error) {
      if (!active()) return;
      if (rows) {
        onUnconfirmed();
      } else if (trainers && error?.response?.status === 422 &&
                 error.response.data?.detail === "Choose a current trainer at this barn.") {
        setTarget("");
        setMessage("Choose a current trainer and preview the file again.");
        onTargetRefused();
      } else {
        setMessage("The file could not be previewed. Choose an iCalendar (.ics) file and try again.");
      }
    } finally {
      // A later row can fail after earlier rows were saved. Refresh only in the same workspace.
      if (rows && current()) {
        onMutationPending(false);
        onImported?.();
      }
      if (active()) setBusy(false);
    }
  };

  return <fieldset disabled={busy} className="space-y-3">
    {trainers && <CalendarTrainerSelect label="Trainer for this file" people={trainers} value={target}
      onChange={value => { clearReview(); setTarget(value); }} />}
    <label className="block text-sm">Calendar file (.ics)
      <input className="input mt-1" type="file" accept=".ics,text/calendar" onChange={event => {
        clearReview();
        const chosen = event.target.files?.[0];
        if (chosen && chosen.size > MAX_FILE_BYTES) {
          event.target.value = "";
          setFile(null);
          setMessage("Choose a calendar file of 5 MB or less.");
          return;
        }
        setFile(chosen || null);
      }} />
    </label>
    <button type="button" className="btn-secondary" disabled={busy || !file || !trainer} onClick={() => submit(null)}>Preview File</button>
    {review && <CalendarImportPreview preview={review.data} busy={busy} onConfirm={submit} />}
    {outcome && <ImportResults outcome={outcome} />}
    {busy && <p className="text-sm" role="status">Reading calendar…</p>}
    {message && <p className="text-sm" role="status">{message}</p>}
  </fieldset>;
}

export default function CalendarImport(props) {
  const { capture, requestConfig } = props.scope;
  const [offered, setOffered] = useState(null);
  const [source, setSource] = useState("file");
  const [writing, setWriting] = useState(false);
  const [unconfirmed, setUnconfirmed] = useState(false);
  useEffect(() => {
    const current = capture();
    async function discover() {
      try {
        const { data } = await api.get("/calendar-import/availability", requestConfig);
        if (!current() || !(data?.file_import === true || data?.private_links === true || data?.disconnect_only === true)) return;
        const options = data.can_select_trainer === true ? await trainerOptions(requestConfig) : { trainers: null };
        if (current()) setOffered({ ...data, ...options });
      } catch { /* Unavailable imports have no controls. */ }
    }
    discover();
  }, [capture, requestConfig]);
  const retryTrainers = async () => {
    const current = capture();
    setOffered(last => ({ ...last, trainers: [], trainerListFailed: false }));
    const options = await trainerOptions(requestConfig);
    if (current()) setOffered(last => ({ ...last, ...options }));
  };
  if (!offered) return null;
  const file = offered.file_import === true && offered.can_supply === true;
  const link = offered.private_links === true;
  const chooser = !link && offered.disconnect_only === true ? <RemovableCalendarLinks scope={props.scope} /> : null;
  if (!file && !link) return chooser;
  const showFile = file && (!link || source === "file");
  const Source = showFile ? CalendarFile : CalendarLinks;

  const importer = <section className="sentry-block mb-6" aria-label="Calendar import" data-sentry-block>
    <Card hover={false}>
      <h2 className="font-display text-2xl mb-3">Import Calendar</h2>
      {file && link && <div className="flex flex-wrap items-center gap-2 mb-4" role="group" aria-label="Calendar source">
        <button type="button" className={showFile ? "btn-chosen" : "btn-secondary"} aria-pressed={showFile} disabled={writing}
          onClick={() => setSource("file")}>File</button>
        <button type="button" className={!showFile ? "btn-chosen" : "btn-secondary"} aria-pressed={!showFile} disabled={writing}
          onClick={() => setSource("link")}>Private Link</button>
      </div>}
      {offered.trainerListFailed && <div className="mb-3">
        <p role="status" className="text-sm">The trainer list could not be loaded.</p>
        <button type="button" className="btn-secondary" onClick={retryTrainers}>Retry Trainer List</button>
      </div>}
      {unconfirmed && <p role="status" className="mb-3 text-sm">
        An import could not be confirmed. Some rows may have been saved. Check Lessons and Training Sessions before importing again.
      </p>}
      <Source {...props} trainers={offered.trainers} onMutationPending={setWriting}
        onTargetRefused={retryTrainers} onUnconfirmed={() => setUnconfirmed(true)} />
    </Card>
  </section>;
  return <>{importer}{chooser}</>;
}
