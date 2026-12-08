import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { barnTime, LESSON_TIME } from "../lib/barnTime";

function TrainerDraft({ ask }) {
  const [copyStatus, setCopyStatus] = useState("");
  const copy = async () => {
    try {
      await navigator.clipboard.writeText(ask.draft);
      setCopyStatus("Draft copied.");
    } catch {
      setCopyStatus("Select the draft text to copy it manually.");
    }
  };
  return <div className="space-y-2">
    <label className="block font-semibold">Ask your trainer · Unsent draft
      <textarea className="block w-full font-normal" rows={5} readOnly value={ask.draft} />
    </label>
    <p>{ask.note}</p>
    <button type="button" className="btn-secondary" onClick={copy}>Copy draft</button>
    {copyStatus && <p role="status">{copyStatus}</p>}
  </div>;
}

function SharedPreparation({ sources, ask }) {
  if (!sources) return null;
  const guardianOnly = ask?.reason === "guardian_asks";
  const canCopy = ask?.available === true && ask.sent === false &&
    ["rider", "guardian"].includes(ask.thread) && typeof ask.draft === "string" && ask.draft.trim();
  return <>
    {!guardianOnly && sources.homework?.length > 0 && <>
      <h5 className="font-semibold">Shared practice</h5>
      <ul className="list-disc pl-5">{sources.homework.map(item => <li key={item.source.id}>
        <p>{item.text}</p>
        {item.source.text_version != null && <p className="text-sm">Practice item version {item.source.text_version}</p>}
        {item.ai_note && <p className="text-sm">{item.ai_note}</p>}
      </li>)}</ul>
    </>}
    {!guardianOnly && sources.feedback?.length > 0 && <>
      <h5 className="font-semibold">Shared trainer feedback</h5>
      <ul className="list-disc pl-5">{sources.feedback.map(item => <li key={item.source.report_id}>
        <p>{item.text}</p>
        {item.source.item_version != null && <p className="text-sm">Feedback on practice item version {item.source.item_version}</p>}
        {item.source.item_changed_since && <p className="text-sm">The practice item has changed since this feedback.</p>}
      </li>)}</ul>
    </>}
    {sources.gaps?.length > 0 && <>
      <h5 className="font-semibold">Preparation gaps</h5>
      <ul className="list-disc pl-5">{sources.gaps.map(text => <li key={text}>{text}</li>)}</ul>
    </>}
    {!guardianOnly && canCopy && <TrainerDraft ask={ask} />}
  </>;
}

// Explicit, read-only lesson preparation. No private notes or financial tools.
export default function LessonPreparation({ lessonId, zone }) {
  const when = (value) => barnTime(value, zone, LESSON_TIME, "Not recorded");
  const [view, setView] = useState(null);
  const epoch = useRef(0);
  const gate = useRef(false);
  const { capture, requestConfig, locked, lock } = useOperationalContext(() => { epoch.current += 1; setView(null); });
  const liveLesson = useRef(lessonId); liveLesson.current = lessonId;
  useEffect(() => {
    epoch.current += 1; gate.current = false; setView(null);
    return () => { epoch.current += 1; };
  }, [lessonId]);
  const close = () => { epoch.current += 1; gate.current = false; setView(null); };
  const open = async () => {
    if (locked || gate.current) return;
    const generation = ++epoch.current;
    const id = lessonId;
    const context = capture();
    const current = () => context() && epoch.current === generation && liveLesson.current === id;
    gate.current = true; setView({ id, loading: true });
    try {
      const { data } = await api.get(`/my-lessons/${encodeURIComponent(id)}/preparation`, requestConfig);
      if (!current()) return;
      const result = data?.preparation;
      if (result?.lesson_id !== id || result?.method !== "recorded_lesson_checklist" || result?.read_only !== true ||
          !result?.facts || !Array.isArray(result?.questions) || !Array.isArray(result?.checklist)) throw new Error("Unavailable");
      setView({ id, result });
    } catch (error) {
      if (!current()) return;
      if ([401, 403, 404].includes(error?.response?.status)) { lock(); return; }
      setView({ id, error: error?.response?.status === 409 ? "The lesson changed. Refresh lessons before preparing." : "Lesson preparation could not be loaded. You can try again." });
    } finally { if (current()) gate.current = false; }
  };
  const selected = view?.id === lessonId ? view : null;
  const result = selected?.result;
  if (locked) return <p role="status" className="mt-3">Lesson preparation is unavailable. Reopen your lesson workspace to check your current access.</p>;
  return <section aria-label="Lesson preparation" className="mt-3 border-t border-equine-cloud pt-3">
    <div className="flex gap-3">
      <button type="button" className="btn-secondary" disabled={selected?.loading} onClick={open}>Prepare for lesson</button>
      {selected && <button type="button" className="underline" onClick={close}>Close preparation</button>}
    </div>
    {selected?.loading && <p role="status">Reading the current lesson…</p>}
    {selected?.error && <p role="alert">{selected.error}</p>}
    {result && <div className="mt-3 space-y-2">
      <h4 className="font-semibold">Your lesson preparation</h4>
      <p>{result.message}</p>
      <p className="text-sm">Source: Recorded lesson schedule. Checked {when(result.source?.checked_at)}. {result.source?.recorded_as_of ? `Record updated ${when(result.source.recorded_as_of)}.` : "Record update time is not available."}</p>
      <dl>
        <dt>Rider</dt><dd>{result.facts.rider_name}</dd>
        <dt>Lesson time</dt><dd>{when(result.facts.start_time)}</dd>
        <dt>Duration</dt><dd>{result.facts.duration_min ? `${result.facts.duration_min} minutes` : "Not recorded"}</dd>
        <dt>Trainer</dt><dd>{result.facts.trainer_name || "Not recorded"}</dd>
        <dt>Horse</dt><dd>{result.facts.horse_name || "Not recorded"}</dd>
        <dt>Meeting place</dt><dd>{result.facts.location_name || "Not recorded"}</dd>
      </dl>
      {result.available && <>
        <h5 className="font-semibold">Preparation checklist</h5>
        <ul className="list-disc pl-5">{result.checklist.map((text, index) => <li key={index}>{text}</li>)}</ul>
        {result.questions.length > 0 && <><h5 className="font-semibold">Confirm with your trainer</h5><ul className="list-disc pl-5">{result.questions.map((item) => <li key={item.field}>{item.text}</li>)}</ul></>}
        <SharedPreparation sources={result.shared_sources} ask={result.ask_trainer} />
      </>}
    </div>}
  </section>;
}
