// F-35-6 (7 Oct 2026): a horse on the barn's feed schedule. The setup
// wizard describes the barn's meals; this panel puts the horse on them.
// Switching a meal on gives the horse a daily feed task at that meal's time;
// off takes it away. Management and trainers switch; everyone else reads.
// FF-08-R001/R003: a meal a versioned hay instruction holds says in words when it starts or ended, and the people who
// set instructions see each meal's instruction and, where one can start, set it (HayInstructionPanel).
import React, { useCallback, useEffect, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { UtensilsCrossed } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";
import HayInstructionPanel from "./HayInstructionPanel";
import { heldMealStatus } from "../lib/hayInstruction";

export default function HorseFeedPanel({ horseId, canManage = false, className = "" }) {
  const [data, setData] = useState(null);
  const [failed, setFailed] = useState(false);
  const [busy, setBusy] = useState(null);

  // The instructions read exists only where versioned hay instructions are switched on, and only for barn leads.
  const [instructions, setInstructions] = useState(null);
  const [query] = useSearchParams();
  const draftMeal = query.get("careDraft") === "hay_instruction" ? query.get("record") : null;
  const load = useCallback(() => Promise.all([
    api.get(`/horses/${horseId}/feed`).then((r) => { setData(r.data); setFailed(false); }).catch(() => setFailed(true)),
    canManage ? api.get(`/care/w1/horses/${encodeURIComponent(horseId)}/instructions`)
      .then((r) => setInstructions(r.data?.horse_id === horseId ? r.data : null)).catch(() => setInstructions(null)) : null,
  ]), [horseId, canManage]);
  useEffect(() => { load(); }, [load]);

  const toggle = async (meal) => {
    setBusy(meal.feed_template_id);
    try {
      const r = await api.put(`/horses/${horseId}/feed/${meal.feed_template_id}`, { on: !meal.on_schedule });
      toast.success(r.data.on_schedule ? `${label(meal.meal)} feed on the schedule` : `${label(meal.meal)} feed taken off`);
      await load();
    } catch (err) {
      toast.error(errorText(err, "Could not change the feed schedule"));
    } finally {
      setBusy(null);
    }
  };

  if (failed) return <Card className={className}><p className="text-equine-inkMuted/80">The feed schedule could not be loaded.</p></Card>;
  if (!data) return null;
  const meals = data.meals || [];
  const onCount = meals.filter((m) => m.on_schedule).length;
  const versioned = Object.fromEntries((instructions?.meals || []).map((row) => [row.meal_id, row]));

  return (
    <Card className={className} data-testid="horse-feed-panel">
      <div className="flex items-start justify-between gap-3">
        <div>
          <div className="label-eyebrow mb-1">Feed Schedule</div>
          <h3 className="font-display text-2xl text-equine-ink flex items-center gap-2">
            <UtensilsCrossed className="w-5 h-5 text-equine-lilac" /> Meals
          </h3>
        </div>
        <StatusPill tone={onCount ? "success" : "neutral"} data-testid="horse-feed-count">
          {onCount ? `${onCount} of ${meals.length} on` : "not on the schedule"}
        </StatusPill>
      </div>

      {data.feed_plan && (
        <p className="mt-3 text-[15px] text-equine-inkMuted/80" data-testid="horse-feed-plan">{data.feed_plan}</p>
      )}

      {meals.length === 0 ? (
        <p className="mt-4 text-[15px] text-equine-inkMuted/80" data-testid="horse-feed-empty">
          The barn has no meals yet.{canManage && <> Describe them in <Link to="/setup/facility" className="text-equine-deepIce underline underline-offset-2">Setup → Feed</Link>, then switch them on here.</>}
        </p>
      ) : (
        <ul className="mt-4 divide-y divide-equine-graphite/40" data-testid="horse-feed-meals">
          {meals.map((m) => (
            <li key={m.feed_template_id} className="py-3 flex flex-wrap items-center justify-between gap-3" data-testid={`horse-feed-meal-${m.feed_template_id}`}>
              <div className="min-w-0">
                <div className="text-equine-ink text-[15px]">{label(m.meal)}{m.time ? <span className="text-equine-inkMuted/60"> · {m.time}</span> : null}</div>
                {m.ration && <div className="text-sm text-equine-inkMuted/80">{m.ration}</div>}
                {m.instructions && <div className="text-sm text-equine-inkMuted/60">{m.instructions}</div>}
                {m.care_assignment_held && (
                  <div id={`horse-feed-held-${m.feed_template_id}`} className="text-sm text-equine-inkMuted/80" data-testid={`horse-feed-held-${m.feed_template_id}`}>
                    Held: a versioned care instruction manages this meal, so it cannot be switched here.
                  </div>
                )}
              </div>
              {heldMealStatus(m) ? (
                <StatusPill tone={heldMealStatus(m).tone} data-testid={`horse-feed-held-status-${m.feed_template_id}`}>{heldMealStatus(m).text}</StatusPill>
              ) : canManage ? (
                <button
                  type="button"
                  onClick={() => toggle(m)}
                  disabled={busy === m.feed_template_id || Boolean(m.care_assignment_held)}
                  aria-pressed={m.on_schedule}
                  aria-describedby={m.care_assignment_held ? `horse-feed-held-${m.feed_template_id}` : undefined}
                  data-testid={`horse-feed-toggle-${m.feed_template_id}`}
                  className={`shrink-0 rounded-full px-3 py-1 text-sm border ${m.on_schedule ? "bg-equine-lilac/20 border-equine-lilac text-equine-ink" : "border-equine-graphite/60 text-equine-inkMuted/80"}`}
                >
                  {m.on_schedule ? "On" : "Off"}
                </button>
              ) : (
                <StatusPill tone={m.on_schedule ? "success" : "neutral"}>{m.on_schedule ? "On" : "Off"}</StatusPill>
              )}
              {versioned[m.feed_template_id] && <div className="basis-full">
                <HayInstructionPanel horseId={horseId} row={versioned[m.feed_template_id]} zone={instructions.zone}
                  zoneChosen={instructions.zone_chosen} onSaved={load} openOnLoad={draftMeal === m.feed_template_id} />
              </div>}
            </li>
          ))}
        </ul>
      )}
    </Card>
  );
}

function label(meal) {
  const m = String(meal || "").trim();
  return m ? m.charAt(0).toUpperCase() + m.slice(1) : "Feed";
}

// A refusal's detail is a string, or {code, message} for a structured hold
// (care_assignment_held). Never hand an object to the toast: React cannot
// render one and the whole page goes blank.
function errorText(err, fallback) {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string" && detail.trim()) return detail;
  if (detail && typeof detail.message === "string" && detail.message.trim()) return detail.message;
  return fallback;
}
