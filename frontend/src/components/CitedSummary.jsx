import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";

// FF-38-R011: a private AI summary about one record (core/ai_cited_summaries.py).
// It reads the records the server allows this person, prepares on request, and
// shows only points that name their records. Nothing is saved or sent.
const ready = (job) => ["draft_ready", "draft_needs_manual_review"].includes(job?.status);
const refusalText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const newId = (kind) => `${kind}-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const contextRequest = (subject, selected) => (selected ? { params: { subject, selected }, paramsSerializer: { indexes: null } } : { params: { subject } });

export function useSummaryOffered(kind, enabled = true) {
  const [offered, setOffered] = useState(false);
  useEffect(() => {
    let live = true;
    if (!enabled) { setOffered(false); return undefined; }
    api.get(`/ai/summaries/${kind}/offered`).then(() => { if (live) setOffered(true); }).catch(() => { if (live) setOffered(false); });
    return () => { live = false; };
  }, [kind, enabled]);
  return offered;
}

// `selected`: the records the reader picked, for a kind that lets them choose (FF-16-R003). Keep the array stable
// between renders, and give the card a `key` that changes with the pick so a new pick starts clean.
export default function CitedSummary({ kind, subject, prepareLabel = "Prepare", describe, onUnavailable, onUse, useLabel = "Use this text", selected }) {
  const root = `/ai/summaries/${kind}`;
  const [context, setContext] = useState(null);
  const [view, setView] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  // The same records asked again after a lost answer keep their request id.
  const attempt = useRef({ key: "", id: "" });

  const load = () => api.get(`${root}/context`, contextRequest(subject, selected)).then(({ data }) => setContext(data));
  useEffect(() => {
    let live = true;
    api.get(`${root}/context`, contextRequest(subject, selected)).then(({ data }) => { if (live) setContext(data); })
      .catch((err) => {
        if (!live) return;
        if (onUnavailable) onUnavailable(err);
        else setMessage(refusalText(err, "This summary is not available."));
      });
    return () => { live = false; };
  }, [root, subject, onUnavailable, selected]);

  const readReceipt = async (requestId) => {
    const { data } = await api.get(`${root}/create-receipts/${encodeURIComponent(requestId)}`);
    if (String(data.job?.status || "").includes("failed")) {
      attempt.current = { key: "", id: "" };
      setMessage("It could not be prepared. You can try again; the records are unchanged.");
      return;
    }
    if (!ready(data.job)) {
      setMessage("Still being prepared. Check again shortly.");
      return;
    }
    attempt.current = { key: "", id: "" };
    setView({ ...data, requestId });
    setMessage("");
  };

  // Handing points to someone else's message: only while every cited record is still as it was (a session
  // unshared or cancelled since must not travel on), checked again at the moment of use.
  const use = async () => {
    if (!view?.source_current) return;
    setBusy(true);
    try {
      const { data } = await api.get(`${root}/create-receipts/${encodeURIComponent(view.requestId)}`);
      if (!data?.source_current || !ready(data.job)) {
        setView({ ...data, requestId: view.requestId });
        setMessage("The records changed after this was prepared. Prepare it again before using it.");
        return;
      }
      onUse(data.summary.points.map((p) => p.text).join("\n\n"), data);
    } catch (err) {
      setMessage(refusalText(err, "This summary is unavailable. Prepare it again."));
    } finally {
      setBusy(false);
    }
  };

  const prepare = async () => {
    if (busy || !context) return;
    const key = context.source_version;
    if (attempt.current.key !== key) attempt.current = { key, id: newId(kind) };
    setBusy(true);
    setMessage("");
    try {
      await api.post(`${root}/prepare`, { request_id: attempt.current.id, source_version: context.source_version, subject, ...(selected ? { selected } : {}) });
      await readReceipt(attempt.current.id);
    } catch (err) {
      setMessage(refusalText(err, "This summary is unavailable. The records are unchanged."));
      if (err?.response?.status >= 500) await readReceipt(attempt.current.id).catch(() => {});
      if (err?.response?.status === 409) {
        attempt.current = { key: "", id: "" };
        await load().catch(() => {});
      }
    } finally {
      setBusy(false);
    }
  };

  if (!context) return message ? <div className="text-[12.5px] text-equine-inkMuted" role="status">{message}</div> : null;
  const count = (context.sources || []).length;
  return (
    <div className="rounded-lg border border-equine-hairline px-3 py-2" data-testid={`summary-${kind}`}>
      {describe && <div className="text-[12.5px] text-equine-inkMuted mb-2">{describe(context)}</div>}
      {context.notice && <div className="text-[12px] text-equine-inkMuted mb-2" data-testid={`summary-${kind}-notice`}>{context.notice}</div>}
      <div className="flex gap-2 flex-wrap items-center">
        <button type="button" className="btn-secondary text-[12px] !py-2 !px-3" disabled={busy || !count || context.configured === false}
          onClick={prepare} data-testid={`summary-${kind}-prepare`}>{busy ? "Preparing..." : prepareLabel}</button>
        <span className="text-[12px] text-equine-inkMuted">
          {count} record{count === 1 ? "" : "s"}{context.omitted > 0 ? ` (${context.omitted} more not included)` : ""}
        </span>
      </div>
      {context.configured === false && <div className="text-[12.5px] text-equine-inkMuted mt-2">AI drafting is not configured here.</div>}
      {message && <div className="text-[12.5px] text-equine-clay mt-2" role="status">{message}</div>}
      {view && (
        <div className="mt-3 space-y-2" data-testid={`summary-${kind}-points`}>
          {!view.source_current && <div className="text-[12.5px] text-equine-clay">The records changed after this was prepared.</div>}
          {view.summary.points.map((p, i) => (
            <div key={i} className="text-[13px]">
              <div className="text-equine-ink">{p.text}</div>
              <div className="text-[12px] text-equine-inkMuted">From: {p.sources.map((s) => s.label).join("; ")}</div>
              {p.health_record && (
                <div className="text-[12px] text-equine-clay" data-testid={`summary-${kind}-health-${i}`}>
                  From a health record. This only restates it; it is not medical advice. Ask your vet.
                </div>
              )}
            </div>
          ))}
          {view.summary.points.length === 0 && <div className="text-[12.5px] text-equine-inkMuted">No point could be tied to a record.</div>}
          {/* Optional: hand the cited points to a composer the person saves themselves (T3). */}
          {onUse && view.source_current && view.summary.points.length > 0 && (
            <button type="button" className="btn-secondary text-[12px] !py-2 !px-3" data-testid={`summary-${kind}-use`}
              disabled={busy} onClick={use}>{useLabel}</button>
          )}
          {view.summary.dropped_uncited_points > 0 && (
            <div className="text-[12px] text-equine-inkMuted">{view.summary.dropped_uncited_points} point(s) left out because they named no record.</div>
          )}
          {view.summary.left_out_points > 0 && (
            <div className="text-[12px] text-equine-inkMuted" data-testid={`summary-${kind}-left-out`}>{view.summary.left_out_points} point(s) left out: over the limit, or judging safety, suitability, readiness or workload.</div>
          )}
        </div>
      )}
    </div>
  );
}
