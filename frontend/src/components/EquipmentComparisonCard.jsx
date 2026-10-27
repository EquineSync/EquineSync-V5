import React, { useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { Card } from "./Primitives";

// FF-25-R007 (FACILITY_FEATURES=equipment_comparison,tack_setups): an optional,
// private AI comparison of equipment you may use, while building a horse's setup.
// Each point names the items it compares; location, condition and loan status are
// shown from today's records. It reserves nothing, orders nothing and changes no
// setup: you check fit. With the switch off the card renders nothing.
const ready = (job) => ["draft_ready", "draft_needs_manual_review"].includes(job?.status);
const refusalText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : detail?.message || fallback;
};
const newId = () => `compare-${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 10)}`;
const MAX = 12;

function loanText(status) {
  if (!status) return "loan status unknown";
  if (status.out_of_service) return "out of service";
  if (status.on_loan) return status.due_back ? `on loan, due back ${new Date(status.due_back).toLocaleDateString()}` : "on loan";
  if (status.waiting_for_review) return "back from a loan, waiting for a check";
  return "not on loan";
}

export default function EquipmentComparisonCard({ horseId }) {
  const [caps, setCaps] = useState(null);
  const [open, setOpen] = useState(false);
  const [context, setContext] = useState(null);
  const [chosen, setChosen] = useState([]);
  const [need, setNeed] = useState("");
  const [filter, setFilter] = useState("");
  const [view, setView] = useState(null);
  const [message, setMessage] = useState("");
  const [busy, setBusy] = useState(false);
  // The same selection and need asked again after a lost answer keeps its request id.
  const attempt = useRef({ key: "", id: "" });
  const live = useRef(true);

  useEffect(() => {
    live.current = true;
    api.get("/ai/equipment-comparison/capabilities", { params: { horse_id: horseId } })
      .then(({ data }) => { if (live.current) setCaps(data); })
      .catch(() => { if (live.current) setCaps(null); });
    return () => { live.current = false; };
  }, [horseId]);

  const load = async () => {
    try {
      const { data } = await api.get("/ai/equipment-comparison/context", { params: { horse_id: horseId } });
      if (!live.current) return null;
      setContext(data);
      return data;
    } catch (err) {
      if (live.current) setMessage(refusalText(err, "The equipment could not be loaded."));
      return null;
    }
  };
  // Only for the people who may compare equipment for this horse.
  if (!caps?.enabled || !caps?.may_compare) return null;

  const start = async () => {
    setOpen(true);
    setMessage("");
    if (!context) await load();
  };
  const toggle = (id) => {
    setView(null);
    if (!chosen.includes(id) && chosen.length >= MAX) {
      setMessage(`A comparison takes at most ${MAX} items. Untick one first.`);
      return;
    }
    setChosen((now) => (now.includes(id) ? now.filter((x) => x !== id) : [...now, id]));
  };
  const selectionKey = JSON.stringify([context?.source_version, chosen, need.trim()]);

  const readReceipt = async (requestId) => {
    const { data } = await api.get(`/ai/equipment-comparison/create-receipts/${encodeURIComponent(requestId)}`);
    if (String(data.job?.status || "").includes("failed")) {
      attempt.current = { key: "", id: "" };
      setMessage("The comparison could not be prepared. You can try again; the equipment list is the record.");
      return;
    }
    if (!ready(data.job)) {
      setMessage("The comparison is still being prepared, or could not be prepared. Check again shortly.");
      return;
    }
    attempt.current = { key: "", id: "" };
    setView(data);
    setMessage("");
  };

  const prepare = async () => {
    if (!chosen.length || need.trim().length < 3 || busy || !context) return;
    const key = selectionKey;
    if (attempt.current.key !== key) attempt.current = { key, id: newId() };
    setBusy(true);
    setMessage("");
    try {
      await api.post("/ai/equipment-comparison/prepare", { request_id: attempt.current.id, horse_id: horseId,
        source_version: context.source_version, source_ids: chosen, need: need.trim() });
      await readReceipt(attempt.current.id);
    } catch (err) {
      setMessage(refusalText(err, "The comparison is unavailable. The equipment list is the record."));
      if (err?.response?.status >= 500) await readReceipt(attempt.current.id).catch(() => {});
      if (err?.response?.status === 409) {
        // The equipment changed: reload it and keep only choices that are still offered.
        attempt.current = { key: "", id: "" };
        const data = await load();
        if (data) {
          const ids = new Set((data.sources || []).map((s) => s.id));
          setChosen((now) => now.filter((id) => ids.has(id)));
        }
      }
    } finally {
      setBusy(false);
    }
  };

  const sources = context?.sources || [];
  const q = filter.trim().toLowerCase();
  // Chosen items stay listed whatever the filter, so nothing is compared unseen.
  const shown = q ? sources.filter((s) => chosen.includes(s.id) || s.label.toLowerCase().includes(q)) : sources;
  return (
    <Card hover={false} className="mt-4" data-testid="equipment-comparison">
      <div className="label-eyebrow-muted mb-1">Compare equipment (AI, optional)</div>
      <div className="text-[12.5px] text-equine-inkMuted mb-3">
        A private draft comparing equipment you may use. It reserves nothing, orders nothing and changes no setup; you check fit.
      </div>
      {!open ? (
        <button type="button" className="btn-secondary" onClick={start} data-testid="comparison-open">Compare equipment</button>
      ) : (
        <>
          <label className="block text-[13px] mb-2">
            <span className="text-equine-inkMuted">What do you need it for?</span>
            <input className="input w-full mt-1" value={need} maxLength={1000} onChange={(e) => { setView(null); setNeed(e.target.value); }}
              placeholder="A saddle for Saturday's jumping lesson" aria-label="What the equipment is for" />
          </label>
          {context && sources.length === 0 && <div className="text-[13px] text-equine-inkMuted">No equipment you may use is recorded.</div>}
          {sources.length > 8 && (
            <input className="input w-full mb-2" value={filter} onChange={(e) => setFilter(e.target.value)}
              placeholder="Filter by name" aria-label="Filter equipment by name" />
          )}
          {context?.truncated && (
            <div className="text-[12px] text-equine-inkMuted mb-2" data-testid="comparison-truncated">
              Showing {sources.length} of {context.total} items, by name. Items further down the list are not offered here.
            </div>
          )}
          {shown.length > 0 && (
            <div className="space-y-1 mb-3">
              {shown.map((s) => (
                <label key={s.id} className="flex items-center gap-2 text-[13px] flex-wrap">
                  <input type="checkbox" checked={chosen.includes(s.id)} onChange={() => toggle(s.id)} data-testid={`comparison-source-${s.item_id}`} />
                  <span className="text-equine-ink">{s.label}</span>
                  <span className="text-equine-inkMuted">
                    {[s.values?.condition, s.values?.location, loanText(s.loan_status), s.owner === "you" ? "yours" : null].filter(Boolean).join(" · ")}
                  </span>
                </label>
              ))}
            </div>
          )}
          <div className="flex gap-2 flex-wrap">
            <button type="button" className="btn-primary" disabled={busy || !chosen.length || need.trim().length < 3 || caps.configured === false}
              onClick={prepare} data-testid="comparison-prepare">{busy ? "Comparing..." : "Compare"}</button>
            {attempt.current.id && attempt.current.key === selectionKey && !view && (
              <button type="button" className="btn-secondary" disabled={busy}
                onClick={() => readReceipt(attempt.current.id).catch((err) => setMessage(refusalText(err, "Not ready yet.")))}>Check again</button>
            )}
          </div>
          {caps.configured === false && <div className="text-[13px] text-equine-inkMuted mt-2">AI drafting is not configured here.</div>}
        </>
      )}
      {message && <div className="text-[13px] text-equine-clay mt-2" role="status">{message}</div>}
      {view && (
        <div className="mt-4 space-y-3" data-testid="comparison-points">
          {!view.source_current && <div className="text-[13px] text-equine-clay">The equipment changed after this comparison was prepared; the details below are today's.</div>}
          {view.comparison.points.map((p, i) => (
            <div key={i} className="text-[13px]">
              <div className="text-equine-ink">{p.text}</div>
              {p.items.map((it) => (
                <div key={it.item_id} className="text-[12px] text-equine-inkMuted">
                  {it.name}: {it.no_longer_available ? "no longer offered to you"
                    : [it.condition || "condition not recorded", it.location || "location not recorded", loanText(it.loan_status)].join(" · ")}
                </div>
              ))}
              {p.fit_checks.length > 0 && <div className="text-[12px] text-equine-inkMuted">Check: {p.fit_checks.join("; ")}</div>}
            </div>
          ))}
          {view.comparison.dropped_uncited_points > 0 && (
            <div className="text-[12px] text-equine-inkMuted">{view.comparison.dropped_uncited_points} point(s) left out because they named no chosen item.</div>
          )}
        </div>
      )}
    </Card>
  );
}
