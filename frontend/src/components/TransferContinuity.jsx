import React, { useRef, useState } from "react";
import { api, fmtDate } from "../lib/api";

// Staged ownership transfer (FF-07-R005): acceptance changes the owner, the
// horse moves through its own facility move, and the case stays open until
// each critical care item is confirmed handed over.

const STAGES = [
  ["proposal", "Proposed"],
  ["acceptance", "Accepted by the new owner"],
  ["physical_movement", "Horse moved"],
  ["responsibility_access", "Ownership and access changed"],
  ["reconciliation", "Care handed over"],
];

const STATE_COPY = {
  recorded: "Done",
  not_applicable: "Not needed: the horse stays at its barn",
  not_required: "Not needed: no critical care to hand over",
  pending: "Waiting to start",
  starting: "Starting the move…",
  in_progress: "Waiting for the receiving barn",
  completed: "Done",
  open: "Waiting",
};

const ACCESS_COPY = {
  membership_granted: "The new owner can open the barn the horse is at.",
  already_at_barn: "The new owner is already at the barn the horse is at.",
  same_barn: "The horse stays at the same barn.",
  pending: "Giving the new owner access to the barn the horse is at…",
  failed: "The new owner could not be given access to the barn the horse is at.",
};

const KIND_COPY = { medication: "Active medication", injury: "Open injury", stall_rest: "Stall rest" };

export const errorText = (e, fallback) => {
  const detail = e?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};

// One stable id per intended action, kept for this browser tab so a retry after
// a lost response repeats the same attempt instead of making a new one.
export function useAttemptId(key) {
  const ref = useRef(null);
  if (!ref.current) {
    let stored = null;
    try { stored = window.sessionStorage.getItem(key); } catch (_) { /* storage unavailable */ }
    ref.current = stored || `${key.replace(/[^A-Za-z0-9_-]/g, "-").slice(0, 80)}-${Date.now().toString(36)}`;
    try { window.sessionStorage.setItem(key, ref.current); } catch (_) { /* storage unavailable */ }
  }
  const clear = () => {
    try { window.sessionStorage.removeItem(key); } catch (_) { /* storage unavailable */ }
    ref.current = null;
  };
  return [ref.current, clear];
}

const button = "min-h-11 text-[11px] tracking-[0.18em] uppercase border border-equine-silver/20 text-equine-platinum/70 hover:text-equine-silver hover:bg-equine-silver/10 px-4 py-2 rounded disabled:opacity-40";

export default function TransferContinuity({ transfer, onChanged, readOnly = false }) {
  const continuity = readOnly   // founder C103: a minor sees where it stands and acts on nothing
    ? { ...transfer.continuity, can_start_move: false, can_retry_successor_access: false, can_reconcile: false } : transfer.continuity;
  const [working, setWorking] = useState(false);
  const [error, setError] = useState(null);
  const [checked, setChecked] = useState([]);
  const [note, setNote] = useState("");
  const [reconcileId, clearReconcileId] = useAttemptId(`transfer-reconcile-${transfer.id}`);
  const stages = continuity.stages || {};
  const items = continuity.critical_items || [];

  const act = async (fn, fallback, after) => {
    setWorking(true);
    setError(null);
    try {
      await fn();
      if (after) after();
      onChanged();
    } catch (e) {
      setError(errorText(e, fallback));
    } finally {
      setWorking(false);
    }
  };

  const startMove = () => act(() => api.post(`/horse-transfers/${transfer.id}/start-move`, {}),
    "Could not start the move.");
  const retryAccess = () => act(() => api.post(`/horse-transfers/${transfer.id}/successor-access`, {}),
    "Could not give the new owner access.");
  const reconcile = () => act(() => api.post(`/horse-transfers/${transfer.id}/reconcile`, {
    request_id: reconcileId, continuity_version: continuity.version,
    acknowledged_item_ids: checked, note: note || null,
  }), "Could not record the handover.", clearReconcileId);

  const toggle = (id) => setChecked((current) =>
    current.includes(id) ? current.filter((x) => x !== id) : [...current, id]);

  return (
    <section data-testid={`transfer-continuity-${transfer.id}`}
      className="mt-4 rounded border border-equine-silver/10 bg-equine-silver/5 p-3 space-y-3">
      <div className="text-[12px] text-equine-platinum/80">
        {continuity.state === "completed"
          ? `Transfer complete${continuity.completed_at ? ` · ${fmtDate(continuity.completed_at)}` : ""}`
          : "Ownership has changed. This transfer stays open until the horse has moved and its care is handed over."}
      </div>
      <ol className="space-y-1 text-[12px]">
        {STAGES.map(([key, label]) => {
          const stage = stages[key] || {};
          return (
            <li key={key} data-testid={`transfer-stage-${key}`} className="flex justify-between gap-3">
              <span className="text-equine-platinum/70">{label}</span>
              <span className="text-equine-platinum/55 text-right">
                {STATE_COPY[stage.state] || stage.state}
                {stage.at ? ` · ${fmtDate(stage.at)}` : ""}
              </span>
            </li>
          );
        })}
      </ol>
      {stages.responsibility_access?.successor_access ? (
        <p className="text-[12px] text-equine-platinum/60" data-testid="transfer-successor-access">
          {ACCESS_COPY[stages.responsibility_access.successor_access]}
        </p>
      ) : null}
      {stages.physical_movement?.last_move_outcome ? (
        <p className="text-[12px] text-equine-platinum/60">
          The last move was {stages.physical_movement.last_move_outcome}. Start it again when the receiving barn is ready.
        </p>
      ) : null}
      <div className="flex flex-wrap gap-2">
        {continuity.can_start_move ? (
          <button type="button" className={button} disabled={working} onClick={startMove}
            data-testid={`transfer-start-move-${transfer.id}`}>Start the move</button>
        ) : null}
        {continuity.can_retry_successor_access ? (
          <button type="button" className={button} disabled={working} onClick={retryAccess}
            data-testid={`transfer-retry-access-${transfer.id}`}>Try access again</button>
        ) : null}
      </div>
      {continuity.can_reconcile ? (
        <fieldset className="space-y-2" data-testid={`transfer-reconcile-${transfer.id}`}>
          <legend className="text-[12px] text-equine-platinum/80">Confirm each item has been handed over</legend>
          {items.length ? items.map((item) => (
            <label key={item.id} className="flex items-center gap-2 text-[12px] text-equine-platinum/70">
              <input type="checkbox" checked={checked.includes(item.id)} onChange={() => toggle(item.id)}
                data-testid={`transfer-item-${item.id}`} />
              {item.label || KIND_COPY[item.kind] || item.kind}
            </label>
          )) : <p className="text-[12px] text-equine-platinum/60">No critical care items were open at acceptance.</p>}
          <textarea value={note} onChange={(e) => setNote(e.target.value)} maxLength={1000} rows={2}
            placeholder="Handover note (optional)" aria-label="Handover note"
            className="w-full rounded bg-equine-black/40 border border-equine-silver/20 p-2 text-[12px] text-equine-platinum/80" />
          <button type="button" className={button} onClick={reconcile}
            disabled={working || checked.length !== items.length}
            data-testid={`transfer-reconcile-submit-${transfer.id}`}>Record handover</button>
        </fieldset>
      ) : !continuity.can_reconcile && continuity.state === "held" && items.length ? (
        <p className="text-[12px] text-equine-platinum/60">
          {items.length} critical care item{items.length === 1 ? "" : "s"} to hand over once the horse has moved.
        </p>
      ) : null}
      {error ? <p role="alert" className="text-[12.5px] text-equine-platinum/85">{error}</p> : null}
    </section>
  );
}
