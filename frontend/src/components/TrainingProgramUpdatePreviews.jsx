import React, { useCallback, useLayoutEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { Card } from "./Primitives";
import SignInAgain from "./SignInAgain";
import { SelectedTrainingUpdate, usePublicationSession } from "./SelectedTrainingUpdate";
import { ProgramReadStatus, useProgramRead } from "./TrainingProgramUpdateRead";

const DAY = /^\d{4}-\d{2}-\d{2}$/;
const noop = () => {};
const validId = value => typeof value === "string" && value.trim().length > 0;

// HorseProfile already keys its body by horse, user, role and active barn. Only a
// started publication (including its receipt) needs to survive leaving Training.
export function HorseProfileUpdatePreviews({ horseId, active, onPublished }) {
  const session = usePublicationSession();
  const [heldSession, setHeldSession] = useState(null);
  const retain = useCallback(keep => setHeldSession(keep ? session : null), [session]);
  if (!active && heldSession !== session) return null;
  return <div hidden={!active}>
    <TrainingProgramUpdatePreviews key={session} horseId={horseId} active={active} retain={retain} onPublished={onPublished} />
  </div>;
}

export default function TrainingProgramUpdatePreviews({ horseId, active = true, retain = noop, onPublished = noop }) {
  const [selectedDay, setSelectedDay] = useState("");
  const [choice, setChoice] = useState(null);
  const [signedOut, setSignedOut] = useState(false);
  const [visitAuthorized, setVisitAuthorized] = useState(false);
  const publicationPending = choice?.phase === "pending";
  const opener = useRef(null);
  const exclusionNotice = useRef(null);
  const dateInput = useRef(null);
  const workDay = useRef("");
  const endSession = useCallback(() => setSignedOut(true), []);
  function closePreview() {
    setChoice(null);
    retain(false);
    (opener.current?.isConnected ? opener.current : dateInput.current)?.focus();
  }
  const load = useCallback(async config => {
    if (!active) return null;
    const day = selectedDay || workDay.current || (await api.get("/training/loggable-horses", config)).data?.date;
    if (!DAY.test(day)) throw new Error("Unconfirmed barn date");
    const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/training-update-options`,
      { ...config, params: { date: day } });
    if (data?.horse_id !== horseId || data.date !== day || typeof data.truncated !== "boolean" ||
        !Array.isArray(data.items) || data.items.some(row => !validId(row?.id) || !validId(row.enrollment_id) ||
          row.date !== day || !Number.isInteger(row.slot))) throw new Error("Unconfirmed work options");
    return data;
  }, [selectedDay, horseId, active]);
  const read = useProgramRead(load);
  const { retry } = read;
  const refreshExcludedChoice = useCallback(() => {
    setChoice({ phase: "excluded" });
    if (active && read.status === "ready") retry();
  }, [active, read.status, retry]);
  const showExclusion = active && visitAuthorized && choice?.phase === "excluded";
  useLayoutEffect(() => {
    if (showExclusion) {
      retain(false);
      exclusionNotice.current?.focus();
    }
  }, [showExclusion, retain]);
  useLayoutEffect(() => {
    if (!active || read.status === "refused" || read.status === "signedOut") setVisitAuthorized(false);
    else if (read.data) setVisitAuthorized(true);
  }, [active, read.status, read.data]);
  useLayoutEffect(() => {
    if (read.status === "signedOut") endSession();
    if (read.status === "refused" || read.status === "signedOut") {
      setChoice(null);
      retain(false);
    }
  }, [read.status, endSession, retain]);
  function publicationChanged(phase) {
    setChoice(previous => previous && { ...previous, phase });
    retain(Boolean(phase));
    if (phase === "published") {
      read.retry();
      onPublished();
    }
  }
  if (signedOut) return <SignInAgain testid="work-preview" />;
  const changingDay = read.seen && (read.status === "loading" || read.status === "failed");
  if (read.status !== "ready" && !changingDay) return <ProgramReadStatus read={read} name="Owner update previews"
    unavailable="These previews are unavailable." hideInitialRefusal />;
  const { date: day = selectedDay || workDay.current, items = [], truncated } = read.data || {};
  // A receipt stays visible through its own refresh. Returning to Training
  // starts a new visit, which must first read this horse's authorized choices.
  const listed = items.some(row => row.id === choice?.work?.id);
  const showChoice = active && (choice?.phase === "published"
    ? visitAuthorized : read.data != null && (listed || publicationPending));
  const slotCounts = new Map();
  for (const item of items) slotCounts.set(item.slot, (slotCounts.get(item.slot) || 0) + 1);
  return <Card hover={false} role="region" aria-label="Owner update previews" className="mb-4 space-y-3">
    <h2 className="font-display text-2xl">Owner update previews</h2>
    <label className="flex flex-col items-start gap-1">Session date
      <input ref={dateInput} type="date" value={day} disabled={publicationPending} className="min-h-[44px] rounded border p-2"
        onChange={event => {
          setChoice(null); retain(false); workDay.current = ""; setSelectedDay(event.target.value);
        }} />
    </label>
    {changingDay && <ProgramReadStatus read={read} name="Owner update previews" />}
    {truncated && <p>Only part of the work queue was returned. There may be other sessions.</p>}
    {read.data && !truncated && !items.length && <p>No updates are ready to preview for this horse on this day.</p>}
    {items.length > 0 && <ul>{items.map(item => {
      const context = truncated || slotCounts.get(item.slot) > 1 ? `Enrollment ${item.enrollment_id}` : null;
      return <li key={item.id}>
        <button type="button" className="underline min-h-[44px]" disabled={publicationPending} onClick={event => {
          opener.current = event.currentTarget;
          workDay.current = item.date;
          retain(false);
          setChoice(previous => ({ work: { ...item, horse_id: horseId }, context, attempt: (previous?.attempt || 0) + 1 }));
        }}>
          Preview update for session {item.slot} · {item.date}{context && ` · ${context}`}
        </button>
      </li>;
    })}</ul>}
    {showExclusion && <p role="status" tabIndex={-1} ref={exclusionNotice}>This update is no longer ready to preview.</p>}
    {choice?.work && <SelectedTrainingUpdate key={choice.attempt} work={choice.work} enrollmentContext={choice.context}
      foreground={showChoice} disabled={read.status !== "ready"} onSignedOut={endSession}
      onClose={closePreview} onExcluded={refreshExcludedChoice} onPublicationChange={publicationChanged} />}
  </Card>;
}
