import React, { useCallback, useLayoutEffect, useState } from "react";
import { api } from "../lib/api";
import { Card } from "./Primitives";
import SignInAgain from "./SignInAgain";
import { Cadence, ProgramReadStatus, useProgramRead } from "./TrainingProgramUpdateRead";

const DAY = /^\d{4}-\d{2}-\d{2}$/;
const previewConflicts = new Set(["not_completed", "already_published", "no_accepted_update", "no_audience", "update_stale"]);

function SessionPreview({ work, onSignedOut }) {
  const load = useCallback(async config => {
    let data;
    try {
      ({ data } = await api.get(`/training-work/${encodeURIComponent(work.id)}/owner-update/preview`, config));
    } catch (error) {
      if (error?.response?.status === 409 && previewConflicts.has(error.response.data?.detail?.code)) return null;
      throw error;
    }
    if (data?.work_id !== work.id || data.date !== work.date || !data.preview_version ||
      typeof data.text !== "string" || !data.text.trim() || !Array.isArray(data.audience) ||
      !data.audience.length || data.audience.some(owner => !owner?.user_id)) throw new Error("Unconfirmed session preview");
    return data;
  }, [work.id, work.date]);
  const read = useProgramRead(load);
  useLayoutEffect(() => { if (read.status === "signedOut") onSignedOut(true); }, [read.status, onSignedOut]);
  if (read.status !== "ready") return <ProgramReadStatus read={read} name="The preview" unavailable="This preview is unavailable." />;
  const preview = read.data;
  if (!preview) return <p role="status">This update is no longer ready to preview.</p>;
  return <section aria-label="Selected update preview" className="space-y-2 border-l-2 border-equine-hairline pl-4">
    <h3 className="font-display text-xl">Update preview</h3>
    <p className="whitespace-pre-wrap">{preview.text}</p>
    <h4 className="font-medium">Owners listed in this preview</h4>
    <ul>{preview.audience.map(person => <li key={person.user_id}>{person.name || "Name unavailable"}</li>)}</ul>
    <Cadence value={preview.cadence} />
    {preview.will_send_notice === false && <p>No routine notice accompanies publication.</p>}
    {preview.notice === "per_reader_choice" && <p>Routine email follows each reader’s choice of each update, a daily digest or no email.</p>}
  </section>;
}

export default function TrainingProgramUpdatePreviews({ horseId }) {
  const [selectedDay, setSelectedDay] = useState("");
  const [choice, setChoice] = useState(null);
  const [signedOut, setSignedOut] = useState(false);
  const load = useCallback(async config => {
    const day = selectedDay || (await api.get("/training/loggable-horses", config)).data?.date;
    if (!DAY.test(day)) throw new Error("Unconfirmed barn date");
    const { data } = await api.get("/training-work/queue", { ...config, params: { date: day } });
    if (data?.date !== day || !Array.isArray(data.settled_for_this_day) || typeof data.truncated !== "boolean" ||
      data.settled_for_this_day.some(row => !row?.id || !row.horse_id || row.date !== day)) {
      throw new Error("Unconfirmed work queue");
    }
    const items = data.settled_for_this_day.filter(row => {
      const brief = row.completion?.brief_update;
      return row.horse_id === horseId && row.state === "completed" && brief?.state === "accepted" &&
        !brief.stale && !brief.published;
    }).map(({ id, date, slot }) => ({ id, date, slot }));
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
      <input type="date" value={day} className="min-h-[44px] rounded border p-2"
        onChange={event => { setChoice(null); setSelectedDay(event.target.value); }} />
    </label>
    {changingDay && <ProgramReadStatus read={read} name="Owner update previews" />}
    {truncated && <p>Only part of the work queue was returned. There may be other sessions.</p>}
    {read.status === "ready" && !truncated && !items.length && <p>No updates are ready to preview for this horse on this day.</p>}
    {items.length > 0 && <ul>{items.map(item => <li key={item.id}>
      <button type="button" className="underline min-h-[44px]" onClick={() =>
        setChoice(previous => ({ id: item.id, attempt: (previous?.attempt || 0) + 1 }))}>
        Preview update for session {item.slot} · {item.date}
      </button>
    </li>)}</ul>}
    {work && <SessionPreview key={choice.attempt} work={work} onSignedOut={setSignedOut} />}
  </Card>;
}
