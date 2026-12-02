import React, { useCallback, useRef, useState } from "react";
import { api } from "../lib/api";
import { Card } from "./Primitives";
import SignInAgain from "./SignInAgain";
import { hasUnpublishedBrief, SelectedTrainingUpdate } from "./SelectedTrainingUpdate";
import { ProgramReadStatus, useProgramRead } from "./TrainingProgramUpdateRead";

const DAY = /^\d{4}-\d{2}-\d{2}$/;

export default function TrainingProgramUpdatePreviews({ horseId }) {
  const [selectedDay, setSelectedDay] = useState("");
  const [choice, setChoice] = useState(null);
  const [signedOut, setSignedOut] = useState(false);
  const [publicationPending, setPublicationPending] = useState(false);
  const opener = useRef(null);
  const endSession = useCallback(() => setSignedOut(true), []);
  function closePreview() {
    setChoice(null);
    opener.current?.focus();
  }
  const load = useCallback(async config => {
    const day = selectedDay || (await api.get("/training/loggable-horses", config)).data?.date;
    if (!DAY.test(day)) throw new Error("Unconfirmed barn date");
    const { data } = await api.get("/training-work/queue", { ...config, params: { date: day } });
    if (data?.date !== day || !Array.isArray(data.settled_for_this_day) || typeof data.truncated !== "boolean" ||
      data.settled_for_this_day.some(row => !row?.id || !row.horse_id || row.date !== day)) {
      throw new Error("Unconfirmed work queue");
    }
    const items = data.settled_for_this_day.filter(row => row.horse_id === horseId && hasUnpublishedBrief(row))
      .map(({ id, date, slot, horse_id }) => ({ id, date, slot, horse_id }));
    return { day, items, truncated: data.truncated };
  }, [selectedDay, horseId]);
  const read = useProgramRead(load);
  if (signedOut) return <SignInAgain testid="work-preview" />;
  const changingDay = read.seen && (read.status === "loading" || read.status === "failed");
  if (read.status !== "ready" && !changingDay) return <ProgramReadStatus read={read} name="Owner update previews"
    unavailable="These previews are unavailable." hideInitialRefusal />;
  const { day = selectedDay, items = [], truncated } = read.data || {};
  const work = items.find(row => row.id === choice?.id);
  return <Card hover={false} role="region" aria-label="Owner update previews" className="mb-4 space-y-3">
    <h2 className="font-display text-2xl">Owner update previews</h2>
    <label className="flex flex-col items-start gap-1">Session date
      <input type="date" value={day} disabled={publicationPending} className="min-h-[44px] rounded border p-2"
        onChange={event => { setChoice(null); setSelectedDay(event.target.value); }} />
    </label>
    {changingDay && <ProgramReadStatus read={read} name="Owner update previews" />}
    {truncated && <p>Only part of the work queue was returned. There may be other sessions.</p>}
    {read.status === "ready" && !truncated && !items.length && <p>No updates are ready to preview for this horse on this day.</p>}
    {items.length > 0 && <ul>{items.map(item => <li key={item.id}>
      <button type="button" className="underline min-h-[44px]" disabled={publicationPending} onClick={event => {
        opener.current = event.currentTarget;
        setChoice(previous => ({ id: item.id, attempt: (previous?.attempt || 0) + 1 }));
      }}>
        Preview update for session {item.slot} · {item.date}
      </button>
    </li>)}</ul>}
    {work && <SelectedTrainingUpdate key={choice.attempt} work={work} onSignedOut={endSession}
      onClose={closePreview} onPendingChange={setPublicationPending} />}
  </Card>;
}
