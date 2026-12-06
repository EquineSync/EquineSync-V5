import React, { useCallback, useLayoutEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { readFailure } from "../lib/readFailure";
import { Card } from "./Primitives";
import SignInAgain from "./SignInAgain";
import { SelectedTrainingUpdate, usePublicationSession } from "./SelectedTrainingUpdate";
import { ProgramReadStatus, useProgramRead } from "./TrainingProgramUpdateRead";

function calendarDay(value) {
  if (typeof value !== "string" || !/^\d{4}-\d{2}-\d{2}$/.test(value) || value.startsWith("0000")) return false;
  const date = new Date(`${value}T00:00:00Z`);
  return Number.isFinite(date.getTime()) && date.toISOString().slice(0, 10) === value;
}
const noop = () => {};
const validId = value => typeof value === "string" && value.trim().length > 0;

async function getOptions(horseId, date, config, cursor) {
  const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/training-update-options`,
    date ? { ...config, params: cursor ? { date, cursor } : { date } } : config);
  const day = data?.date;
  if (data?.horse_id !== horseId || !calendarDay(day) || (date && day !== date) || typeof data.truncated !== "boolean" ||
      !Array.isArray(data.items) || data.items.some(row => !validId(row?.id) || !validId(row.enrollment_id) ||
        row.date !== day || !Number.isInteger(row.slot)) ||
      (data.next_cursor != null && (!data.truncated || !validId(data.next_cursor) || data.next_cursor === cursor))) {
    throw new Error("Unconfirmed work options");
  }
  return data;
}

function useChoicePages(load, horseId, onInvalidCursor) {
  const first = useProgramRead(load);
  const [more, setMore] = useState(null);
  const pending = useRef(null);
  // A new first read (including a refresh on the same date) owns a new set of pages.
  useLayoutEffect(() => {
    setMore(null);
    return () => { pending.current = null; };
  }, [first.data, load]);
  const page = more && more.base === first.data ? more : null;
  const data = page ? page.data : first.data;
  async function loadMore() {
    if (pending.current || !data?.next_cursor) return;
    const current = first.capture();
    pending.current = current;
    const base = first.data;
    setMore({ base, data, status: "loading" });
    try {
      const next = await getOptions(horseId, data.date, first.requestConfig, data.next_cursor);
      if (pending.current !== current || !current()) return;
      const byId = new Map(data.items.map(row => [row.id, row]));
      const firstAdded = next.items.find(row => !byId.has(row.id));
      for (const row of next.items) byId.set(row.id, row);
      setMore({ base, data: { ...next, items: [...byId.values()] }, status: "ready", firstAddedId: firstAdded?.id });
    } catch (error) {
      if (pending.current !== current || !current()) return;
      if (error?.response?.status === 422) {
        onInvalidCursor(data.date);
        first.retry();
        return;
      }
      const status = readFailure(error);
      setMore({ base, data: status === "failed" ? data : null, status });
    } finally {
      if (pending.current === current) pending.current = null;
    }
  }
  const status = page && !page.data ? page.status : first.status;
  return { read: { ...first, data, status }, moreStatus: page?.status, firstAddedId: page?.firstAddedId, loadMore };
}

// HorseProfile already keys its body by horse, user, role and active barn. Only a
// started publication (including its receipt) needs to survive leaving Training.
export function HorseProfileUpdatePreviews({ horseId, active, onPublished }) {
  const session = usePublicationSession();
  const [heldSession, setHeldSession] = useState(null);
  const lastDay = useRef(null);
  const rememberDay = useCallback(day => { lastDay.current = { session, day }; }, [session]);
  const retain = useCallback(keep => setHeldSession(keep ? session : null), [session]);
  if (!active && heldSession !== session) return null;
  return <div hidden={!active}>
    <TrainingProgramUpdatePreviews key={session} horseId={horseId} active={active} retain={retain} onPublished={onPublished}
      initialDay={lastDay.current?.session === session ? lastDay.current.day : ""} rememberDay={rememberDay} />
  </div>;
}

export default function TrainingProgramUpdatePreviews({ horseId, active = true, retain = noop, onPublished = noop,
  initialDay = "", rememberDay = noop }) {
  const [selectedDay, setSelectedDay] = useState(initialDay);
  const [choice, setChoice] = useState(null);
  const [signedOut, setSignedOut] = useState(false);
  const [visitAuthorized, setVisitAuthorized] = useState(false);
  const publicationPending = choice?.phase === "pending";
  const opener = useRef(null);
  const exclusionNotice = useRef(null);
  const dateInput = useRef(null);
  const moreButton = useRef(null);
  const firstAddedButton = useRef(null);
  const [pagingFromButton, setPagingFromButton] = useState(false);
  const workDay = useRef("");
  const endSession = useCallback(() => setSignedOut(true), []);
  function closePreview() {
    setChoice(null);
    retain(false);
    (opener.current?.isConnected ? opener.current : dateInput.current)?.focus();
  }
  const load = useCallback(async config => active ? getOptions(horseId, selectedDay || workDay.current, config) : null,
    [selectedDay, horseId, active]);
  function invalidateChoices(day) {
    workDay.current = day;
    setVisitAuthorized(false);
    // Only an already submitted publication owns an independent command/receipt.
    setChoice(previous => previous?.phase === "pending" || previous?.phase === "published"
      ? { ...previous, context: null } : null);
  }
  const { read, moreStatus, firstAddedId, loadMore } = useChoicePages(load, horseId, invalidateChoices);
  useLayoutEffect(() => {
    if (!pagingFromButton || moreStatus === "loading") return;
    const button = moreButton.current;
    if (active && moreStatus === "ready" && button && button.ownerDocument.activeElement === button) {
      const destination = firstAddedButton.current || (read.data?.next_cursor ? button : dateInput.current);
      destination?.focus();
    }
    setPagingFromButton(false);
  }, [active, pagingFromButton, moreStatus, read.data]);
  const { retry } = read;
  const refreshExcludedChoice = useCallback(() => {
    setChoice({ phase: "excluded" });
    if (active) retry();
  }, [active, retry]);
  const showExclusion = active && read.data != null && choice?.phase === "excluded";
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
      rememberDay("");
    }
  }, [read.status, endSession, retain, rememberDay]);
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
          const value = event.target.value;
          setChoice(null); retain(false); workDay.current = ""; setSelectedDay(value); rememberDay(value);
        }} />
    </label>
    {changingDay && <ProgramReadStatus read={read} name="Owner update previews" />}
    {truncated && <p>Only part of the work queue was returned. There may be other sessions.</p>}
    {read.data && !truncated && !items.length && <p>No updates are ready to preview for this horse on this day.</p>}
    {items.length > 0 && <ul>{items.map(item => {
      const context = truncated || slotCounts.get(item.slot) > 1 ? `Enrollment ${item.enrollment_id}` : null;
      return <li key={item.id}>
        <button type="button" ref={item.id === firstAddedId ? firstAddedButton : null}
          className="underline min-h-[44px]" disabled={publicationPending} onClick={event => {
          opener.current = event.currentTarget;
          opener.current.focus();
          workDay.current = item.date;
          rememberDay(item.date);
          retain(false);
          setChoice(previous => ({ work: { ...item, horse_id: horseId }, context, attempt: (previous?.attempt || 0) + 1 }));
        }}>
          Preview update for session {item.slot} · {item.date}{context && ` · ${context}`}
        </button>
      </li>;
    })}</ul>}
    {moreStatus === "failed" && <p role="alert">More sessions could not be loaded.</p>}
    {(read.data?.next_cursor || (pagingFromButton && moreStatus === "ready")) &&
      <button type="button" ref={moreButton} className="btn-secondary min-h-[44px]"
        disabled={publicationPending} aria-disabled={moreStatus === "loading" || undefined} onClick={event => {
          if (moreStatus === "loading" || !read.data?.next_cursor) return;
          setPagingFromButton(event.currentTarget.ownerDocument.activeElement === event.currentTarget);
          loadMore();
        }}>
      {moreStatus === "loading" ? "Loading more sessions…" : moreStatus === "failed" ? "Retry loading more sessions" : "Load more sessions"}
    </button>}
    {showExclusion && <p role="status" tabIndex={-1} ref={exclusionNotice}>This update is no longer ready to preview.</p>}
    {choice?.work && <SelectedTrainingUpdate key={choice.attempt} work={choice.work} enrollmentContext={choice.context} openerRef={opener}
      foreground={showChoice} disabled={read.status !== "ready"} onSignedOut={endSession}
      onClose={closePreview} onExcluded={refreshExcludedChoice} onPublicationChange={publicationChanged} />}
  </Card>;
}
