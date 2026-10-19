import React, { useCallback, useEffect, useRef, useState } from "react";
import { useAuth } from "../context/AuthContext";
import { activeBarn } from "../lib/api";
import useCareRead from "../hooks/useCareRead";
import { scheduledFeedLines, validCurrentFeed } from "../lib/feedTaskPresentation";

function CurrentHorseFeed({ horseId, horseName, templateId }) {
  const [data, setData] = useState(null);
  const [error, setError] = useState(false);
  const [busy, setBusy] = useState(false);
  const epoch = useRef(0);
  const read = useCareRead(() => { setData(null); setError(true); }, horseId);
  const refresh = useCallback(async () => {
    const attempt = ++epoch.current;
    setData(null); setError(false); setBusy(true);
    try {
      const result = await read(`/horses/${encodeURIComponent(horseId)}/feed`);
      if (!validCurrentFeed(result.data, horseId)) throw new Error("Current feed plan could not be confirmed");
      if (attempt === epoch.current) setData(result.data);
    } catch {
      if (attempt === epoch.current) { setData(null); setError(true); }
    } finally { if (attempt === epoch.current) setBusy(false); }
  }, [horseId, read]);
  useEffect(() => { refresh(); return () => { epoch.current += 1; }; }, [refresh]);
  return <section aria-label={`Current feed plan for ${horseName || "this horse"}`} className="space-y-2">
    <h4 className="font-medium">Current feed plan{horseName ? ` · ${horseName}` : ""}</h4>
    {error ? <div><p role="alert">Current feed instructions are unavailable. Refresh before recording care.</p><button type="button" className="underline min-h-[44px]" onClick={refresh} disabled={busy}>Refresh feed instructions</button></div>
      : !data ? <p role="status">Loading current feed instructions…</p>
        : <>
          {data.feed_plan && <p className="whitespace-pre-wrap">{data.feed_plan}</p>}
          {data.meals.length === 0 ? <p>No current meals are recorded.</p> : <ul className="space-y-3">{data.meals.map(meal => <li key={meal.feed_template_id}>
            <p>{[meal.meal || "Meal", meal.time, meal.on_schedule ? "On schedule" : "Not on schedule"].filter(Boolean).join(" · ")}</p>
            {templateId && meal.task_template_id === templateId && <p className="text-equine-inkMuted">Current meal linked to this task</p>}
            {meal.ration && <p className="whitespace-pre-wrap">{meal.ration}</p>}
            <p className="whitespace-pre-wrap">{meal.instructions || "No meal instructions recorded."}</p>
          </li>)}</ul>}
          <button type="button" className="underline min-h-[44px]" onClick={refresh} disabled={busy}>Refresh feed instructions</button>
        </>}
  </section>;
}

export default function FeedTaskInstructions({ task, horses = {} }) {
  const { user } = useAuth() || {};
  const barn = activeBarn.get() || user?.barn_id || user?.primary_barn_id;
  if (task.category !== "feed") return null;
  const lines = scheduledFeedLines(task.payload);
  const ids = [...new Set((Array.isArray(task.linked_horse_ids) ? task.linked_horse_ids : []).filter(id => typeof id === "string" && id))];
  const context = JSON.stringify([user?.id, barn, user?.role, user?.platform_role, task.id, task.updated_at, task.template_id]);
  return <div className="mt-3 rounded-xl border border-equine-hairline p-3 space-y-4 text-sm break-words" data-testid={`feed-instructions-${task.id}`}
    onTouchStart={event => event.stopPropagation()} onTouchMove={event => event.stopPropagation()} onTouchEnd={event => event.stopPropagation()}>
    <section><h4 className="font-medium">Scheduled instructions</h4><p className="text-equine-inkMuted text-xs mb-2">Recorded with this scheduled task. This is not a record of the amount fed.</p>
      {lines.length ? <ul className="space-y-1">{lines.map((line,index) => <li className="whitespace-pre-wrap" key={index}>{line}</li>)}</ul> : <p>No instructions were recorded with this task.</p>}
    </section>
    {ids.length ? ids.map(id => <CurrentHorseFeed key={`${context}:${id}`} horseId={id} horseName={horses[id]?.name} templateId={task.template_id}/>)
      : <p>No horse is linked to this task. Ask the barn to confirm the current feed plan.</p>}
  </div>;
}
