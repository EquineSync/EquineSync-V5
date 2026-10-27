import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { Card } from "./Primitives";

// FF-22-R006 (FACILITY_FEATURES=shift_briefing): an optional, private AI
// briefing drawn from selected handoffs. Each point names its sources; nothing
// is changed or sent. With the switch off the context read is 404 and the card
// renders nothing.
const ready = (job) => ["draft_ready", "draft_needs_manual_review"].includes(job?.status);
const refusalText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const newId = () => `brief-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;

export default function ShiftBriefingCard() {
  const [context, setContext] = useState(null);
  const [chosen, setChosen] = useState([]);
  const [view, setView] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  // The same selection asked again after a lost answer keeps its request id.
  const attempt = useRef({ key: "", id: "" });

  useEffect(() => {
    let live = true;
    api.get("/ai/shift-briefings/context").then(({ data }) => {
      if (!live) return;
      setContext(data);
      // A few recent handoffs by default keeps the first briefing within the size limit.
      setChosen((data.sources || []).filter((s) => s.kind === "recorded_handoff").slice(0, 6).map((s) => s.id));
    }).catch(() => { if (live) setContext(null); });
    return () => { live = false; };
  }, []);
  if (!context) return null;

  const toggle = (id) => {
    setView(null);
    if (!chosen.includes(id) && chosen.length >= 12) {
      setMessage("A briefing takes at most 12 sources. Untick one first.");
      return;
    }
    setChosen((now) => (now.includes(id) ? now.filter((x) => x !== id) : [...now, id]));
  };
  const selectionKey = JSON.stringify([context.source_version, chosen]);

  const readReceipt = async (requestId) => {
    const { data } = await api.get(`/ai/shift-briefings/create-receipts/${encodeURIComponent(requestId)}`);
    if (String(data.job?.status || "").includes("failed")) {
      // A failed preparation can be asked again; a new request id does that.
      attempt.current = { key: "", id: "" };
      setMessage("The briefing could not be prepared. You can try again; the handoff reports below are the record.");
      return;
    }
    if (!ready(data.job)) {
      setMessage("The briefing is still being prepared, or could not be prepared. Check again shortly.");
      return;
    }
    attempt.current = { key: "", id: "" };
    setView(data);
    setMessage("");
  };

  const prepare = async () => {
    if (!chosen.length || busy) return;
    const key = selectionKey;
    if (attempt.current.key !== key) attempt.current = { key, id: newId() };
    setBusy(true);
    setMessage("");
    try {
      await api.post("/ai/shift-briefings/prepare", { request_id: attempt.current.id, source_version: context.source_version, source_ids: chosen });
      await readReceipt(attempt.current.id);
    } catch (err) {
      setMessage(refusalText(err, "The briefing is unavailable. The handoff reports below are the record."));
      if (err?.response?.status >= 500) {
        // The preparation may have failed after its receipt was written: read it,
        // so a failed one frees the request id for a real retry.
        await readReceipt(attempt.current.id).catch(() => {});
      }
      if (err?.response?.status === 409) {
        // The handoffs changed: reload them and keep only choices that still exist.
        attempt.current = { key: "", id: "" };
        try {
          const { data } = await api.get("/ai/shift-briefings/context");
          const ids = new Set((data.sources || []).map((s) => s.id));
          setContext(data);
          setChosen((now) => now.filter((id) => ids.has(id)));
        } catch (refreshError) {
          setMessage(refusalText(refreshError, "The handoffs changed and could not be reloaded. Refresh the page."));
        }
      }
    } finally {
      setBusy(false);
    }
  };

  const sources = context.sources || [];
  return (
    <Card hover={false} className="mb-6" data-testid="shift-briefing">
      <div className="label-eyebrow-muted mb-1">AI shift briefing (optional)</div>
      <div className="text-[12.5px] text-equine-inkMuted mb-3">
        A private draft from the handoffs you choose, last {context.window_days} days. It changes no task and sends nothing; the handoffs stay the record.
      </div>
      {sources.length === 0 ? <div className="text-[13px] text-equine-inkMuted">No recent handoffs.</div> : (
        <div className="space-y-1 mb-3">
          {sources.map((s) => (
            <label key={s.id} className="flex items-center gap-2 text-[13px]">
              <input type="checkbox" checked={chosen.includes(s.id)} onChange={() => toggle(s.id)} data-testid={`briefing-source-${s.id}`} />
              <span>{s.kind === "open_task" ? "Open task: " : ""}{s.label}</span>
            </label>
          ))}
        </div>
      )}
      <div className="flex gap-2 flex-wrap">
        <button type="button" className="btn-primary" disabled={busy || !chosen.length || context.configured === false} onClick={prepare}
          data-testid="briefing-prepare">{busy ? "Preparing..." : "Prepare briefing"}</button>
        {attempt.current.id && attempt.current.key === selectionKey && !view && (
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => readReceipt(attempt.current.id).catch((err) => setMessage(refusalText(err, "Not ready yet.")))}>Check again</button>
        )}
      </div>
      {context.configured === false && <div className="text-[13px] text-equine-inkMuted mt-2">AI drafting is not configured here.</div>}
      {message && <div className="text-[13px] text-equine-clay mt-2" role="status">{message}</div>}
      {view && (
        <div className="mt-4 space-y-2" data-testid="briefing-points">
          {!view.source_current && <div className="text-[13px] text-equine-clay">The handoffs changed after this briefing was prepared.</div>}
          {view.briefing.points.map((p, i) => (
            <div key={i} className="text-[13px]">
              <div className="text-equine-ink">{p.text}</div>
              <div className="text-[12px] text-equine-inkMuted">From: {p.sources.map((s) => s.label).join("; ")}</div>
            </div>
          ))}
          {view.briefing.dropped_uncited_points > 0 && (
            <div className="text-[12px] text-equine-inkMuted">{view.briefing.dropped_uncited_points} point(s) left out because they named no chosen handoff.</div>
          )}
        </div>
      )}
    </Card>
  );
}
