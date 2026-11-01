// WS-D4 (FD-2026-09-20-06): queued field writes the server held on arrival
// because a matching record already existed. Nothing was duplicated; a staff
// member decides. Barn management (admin, barn owner, barn manager) resolves; other staff see the list.
import React, { useCallback, useEffect, useState } from "react";
import { api, fmtDateTime } from "../lib/api";
import { useAuth } from "../context/AuthContext";

const KIND_LABEL = { daily_check: "Daily check", medication_log: "Medication note", incident: "Incident report" };
const RESOLVER_ROLES = new Set(["admin", "barn_owner", "barn_manager"]);  // barn_scope.is_barn_management

export default function SyncConflictsCard({ horseId = null, title = "Held for review" }) {
  const { user } = useAuth();
  const [items, setItems] = useState(null);
  const [busy, setBusy] = useState(null);
  const [error, setError] = useState(null);
  const canResolve = RESOLVER_ROLES.has(String(user?.role || "").toLowerCase());

  const load = useCallback(async () => {
    try {
      const params = { status: "open" };
      if (horseId) params.horse_id = horseId;
      const { data } = await api.get("/sync-conflicts", { params });
      setItems(data.items || []);
      setError(null);
    } catch (e) {
      if (e?.response?.status === 403) setItems([]);
      else setError("Could not load held writes.");
    }
  }, [horseId]);

  useEffect(() => { load(); }, [load]);

  const resolve = async (id, decision) => {
    setBusy(id);
    try {
      await api.post(`/sync-conflicts/${id}/resolve`, { decision });
      await load();
    } catch (e) {
      setError(e?.response?.data?.detail?.message || e?.response?.data?.detail || "Could not resolve.");
    } finally { setBusy(null); }
  };

  if (!items || items.length === 0) return null;
  return (
    <section data-testid="sync-conflicts-card" className="mb-5 rounded-lg border border-equine-amber/40 bg-equine-amber/5 p-4">
      <div className="flex items-center justify-between mb-2">
        <div className="label-eyebrow">{title}</div>
        <span className="text-[11px] text-equine-platinum/60" data-testid="sync-conflicts-count">{items.length}</span>
      </div>
      <p className="text-[12.5px] text-equine-platinum/70 mb-3">
        These field notes arrived while a matching record already existed. They were not saved twice; choose what to keep.
      </p>
      {error && <div role="alert" className="text-[12px] text-equine-clay mb-2">{error}</div>}
      <ul className="space-y-2">
        {items.map((c) => (
          <li key={c.id} data-testid={`sync-conflict-${c.id}`} className="rounded border border-equine-silver/15 bg-equine-black/30 px-3 py-2">
            <div className="text-[13px] text-equine-ivory">
              {KIND_LABEL[c.kind] || c.kind}{c.item_label ? ` · ${c.item_label}` : ""}
            </div>
            <div className="text-[11.5px] text-equine-platinum/60 mt-0.5">
              {c.incoming_written_id ? "Written and flagged as a possible duplicate. " : "Held, not written. "}
              {c.differences?.length ? `Differs in: ${c.differences.join(", ")}.` : "No field differences."}
              {c.queued_at ? ` Queued ${fmtDateTime(c.queued_at)}.` : ""}
            </div>
            {canResolve ? (
              <div className="flex flex-wrap gap-2 mt-2">
                <button type="button" disabled={busy === c.id} onClick={() => resolve(c.id, "keep_existing")}
                        data-testid={`sync-conflict-keep-${c.id}`}
                        className="min-h-9 text-[11px] tracking-[0.16em] uppercase border border-equine-silver/25 px-3 py-1.5 rounded">
                  {c.incoming_written_id ? "Noted, keep both" : "Keep existing"}
                </button>
                {!c.incoming_written_id && (
                  <button type="button" disabled={busy === c.id} onClick={() => resolve(c.id, "both_distinct")}
                          data-testid={`sync-conflict-both-${c.id}`}
                          className="min-h-9 text-[11px] tracking-[0.16em] uppercase border border-equine-lilac/40 text-equine-lilac px-3 py-1.5 rounded">
                    Both were real, save it
                  </button>
                )}
              </div>
            ) : (
              <div className="text-[11px] text-equine-platinum/50 mt-1" data-testid={`sync-conflict-readonly-${c.id}`}>An admin or barn manager will review this.</div>
            )}
          </li>
        ))}
      </ul>
    </section>
  );
}
