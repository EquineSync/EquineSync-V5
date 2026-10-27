import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { Card } from "./Primitives";

// FF-38-R011, Barn Operations B1 (AI_FEATURES=assistant_day_plan): an optional,
// private AI summary of what needs attention today. Managers see the whole
// barn and grooms their own assigned tasks. Each point names its records;
// nothing is changed or sent. With the switch off the context read is 404 and
// the card renders nothing.
const ROOT = "/ai/summaries/day-plan";
const ready = (job) => ["draft_ready", "draft_needs_manual_review"].includes(job?.status);
const refusalText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const newId = () => `dayplan-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

export default function DayPlanCard() {
  const [context, setContext] = useState(null);
  const [view, setView] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  // The same records asked again after a lost answer keep their request id.
  const attempt = useRef({ key: "", id: "" });

  const load = () => api.get(`${ROOT}/context`).then(({ data }) => setContext(data));
  useEffect(() => {
    let live = true;
    api.get(`${ROOT}/context`).then(({ data }) => { if (live) setContext(data); }).catch(() => { if (live) setContext(null); });
    return () => { live = false; };
  }, []);
  if (!context) return null;

  const readReceipt = async (requestId) => {
    const { data } = await api.get(`${ROOT}/create-receipts/${encodeURIComponent(requestId)}`);
    if (String(data.job?.status || "").includes("failed")) {
      attempt.current = { key: "", id: "" };
      setMessage("The day plan could not be prepared. You can try again; today's list below is the record.");
      return;
    }
    if (!ready(data.job)) {
      setMessage("The day plan is still being prepared. Check again shortly.");
      return;
    }
    attempt.current = { key: "", id: "" };
    setView(data);
    setMessage("");
  };

  const prepare = async () => {
    if (busy) return;
    const key = context.source_version;
    if (attempt.current.key !== key) attempt.current = { key, id: newId() };
    setBusy(true);
    setMessage("");
    try {
      await api.post(`${ROOT}/prepare`, { request_id: attempt.current.id, source_version: context.source_version });
      await readReceipt(attempt.current.id);
    } catch (err) {
      setMessage(refusalText(err, "The day plan is unavailable. Today's list below is the record."));
      if (err?.response?.status >= 500) await readReceipt(attempt.current.id).catch(() => {});
      if (err?.response?.status === 409) {
        // The records changed: reload them; the next press is a new request.
        attempt.current = { key: "", id: "" };
        await load().catch((refreshError) => setMessage(refusalText(refreshError, "The records changed. Refresh the page.")));
      }
    } finally {
      setBusy(false);
    }
  };

  const count = (context.sources || []).length;
  const own = context.scope?.view === "assigned_tasks";
  return (
    <Card hover={false} className="mb-6" data-testid="day-plan">
      <div className="label-eyebrow-muted mb-1">AI day plan (optional)</div>
      <div className="text-[12.5px] text-equine-inkMuted mb-3">
        A private summary of {own ? "the tasks assigned to you" : "today's open tasks, missed care, stall rest and handoffs"}.
        Each point names its records. It changes nothing and sends nothing; the list below stays the record.
      </div>
      <div className="flex gap-2 flex-wrap items-center">
        <button type="button" className="btn-primary" disabled={busy || !count || context.configured === false} onClick={prepare}
          data-testid="day-plan-prepare">{busy ? "Preparing..." : "Prepare day plan"}</button>
        {attempt.current.id && attempt.current.key === context.source_version && !view && (
          <button type="button" className="btn-secondary" disabled={busy}
            onClick={() => readReceipt(attempt.current.id).catch((err) => setMessage(refusalText(err, "Not ready yet.")))}>Check again</button>
        )}
        <span className="text-[12px] text-equine-inkMuted">{count ? `${count} record${count === 1 ? "" : "s"}` : "Nothing recorded for today."}
          {context.omitted > 0 && ` (${context.omitted} more not included; see the list below)`}</span>
      </div>
      {context.configured === false && <div className="text-[13px] text-equine-inkMuted mt-2">AI drafting is not configured here.</div>}
      {message && <div className="text-[13px] text-equine-clay mt-2" role="status">{message}</div>}
      {view && (
        <div className="mt-4 space-y-2" data-testid="day-plan-points">
          {!view.source_current && <div className="text-[13px] text-equine-clay">The records changed after this day plan was prepared.</div>}
          {view.omitted > 0 && <div className="text-[12px] text-equine-inkMuted">{view.omitted} more record(s) were not summarised. The list below has them all.</div>}
          {view.summary.points.map((p, i) => (
            <div key={i} className="text-[13px]">
              <div className="text-equine-ink">{p.text}</div>
              <div className="text-[12px] text-equine-inkMuted">From: {p.sources.map((s) => s.label).join("; ")}</div>
            </div>
          ))}
          {view.summary.points.length === 0 && <div className="text-[13px] text-equine-inkMuted">No point could be tied to a record.</div>}
          {view.summary.dropped_uncited_points > 0 && (
            <div className="text-[12px] text-equine-inkMuted">{view.summary.dropped_uncited_points} point(s) left out because they named no record.</div>
          )}
        </div>
      )}
    </Card>
  );
}
