import React, { useCallback, useEffect } from "react";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import { Cadence, goalLine, ProgramReadStatus, useProgramRead } from "./TrainingProgramUpdateRead";

export default function TrainingProgramOwnerUpdates({ horseId, silentInitialRefusal = false, refreshVersion = 0 }) {
  const load = useCallback(async config => {
    const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/training-updates`,
      { ...config, params: { view: "family" } });
    if (data?.horse_id !== horseId || !Array.isArray(data.items) ||
      data.items.some(row => !row?.id || row.horse_id !== horseId || typeof row.text !== "string")) {
      throw new Error("Unconfirmed horse updates");
    }
    // Staff history may include superseded texts and updates shared with a former owner.
    // It cannot be converted to this horse's owner projection by dropping staff identifiers.
    if (data.items.some(row => Object.hasOwn(row, "audience_user_ids") ||
      Object.hasOwn(row, "published_by_user_id") || Object.hasOwn(row, "preview_version"))) return null;
    return data.items;
  }, [horseId]);
  const read = useProgramRead(load, refreshVersion);
  const { retry } = read;
  useEffect(() => {
    const resume = () => { if (document.visibilityState === "visible") retry(); };
    window.addEventListener("focus", resume);
    document.addEventListener("visibilitychange", resume);
    return () => {
      window.removeEventListener("focus", resume);
      document.removeEventListener("visibilitychange", resume);
    };
  }, [retry]);

  if (silentInitialRefusal && read.status === "refused" && !read.seen) return null;
  if (read.status !== "ready") return <ProgramReadStatus read={read} name="Training program updates"
    unavailable="These updates are unavailable." hideInitialRefusal />;
  if (!read.data) return null;
  return <Card hover={false} role="region" aria-label="Training Program Updates" className="space-y-3">
    <h2 className="font-display text-2xl">Training Program Updates</h2>
    <p>This family view shows updates currently available to you for this horse.</p>
    {read.data.length === 0 && <p>No training program updates have been shared here.</p>}
    {read.data.length > 0 && <ul className="space-y-4">{read.data.map(row => <li key={row.id} className="space-y-2">
      <div className="flex flex-wrap items-center gap-2">
        <time dateTime={row.date}>{row.date}</time>
        <StatusPill>{row.delivery?.state === "published" ? "Published" : "Publication status unavailable"}</StatusPill>
        {row.corrected === true && <span>Revision {row.revision}</span>}
      </div>
      <p className="whitespace-pre-wrap">{row.text}</p>
      {goalLine(row.goals) && <p>Training goals: {goalLine(row.goals)}</p>}
      {row.changed_since_shared === true && <p>The session has changed since this update was shared.</p>}
      <Cadence value={row.cadence} />
      {row.delivery?.visible_in_app === true && <p>Visible in EquineSync.</p>}
      {row.delivery?.notice === "not_sent" && <p>No notice was sent.</p>}
      {row.delivery?.notice === "per_reader_choice" && <p>Routine email follows each reader’s choice of each update, a daily digest or no email.</p>}
    </li>)}</ul>}
    <button type="button" className="btn-secondary min-h-[44px]" onClick={retry}>Refresh updates</button>
  </Card>;
}
