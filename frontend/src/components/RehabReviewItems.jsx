// FF-10-R007 slice 2 (CARE_REHAB_LIMITS_ENABLED): rehab steps recorded over their limits, for barn management or a
// trainer to review. Shown nowhere when the lane is off or the reader may not review (the read is refused), and
// never for a horse whose owner removed the reader (the server leaves those out).
import React, { useCallback, useEffect, useState } from "react";
import { AlertTriangle } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDateTime } from "../lib/api";
import { reasonText } from "../lib/rehabLimits";
import { Card } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[13px]";

export default function RehabReviewItems({ horseId = null, className = "", onAvailable }) {
  const [items, setItems] = useState(null);
  const [open, setOpen] = useState(null);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);

  const load = useCallback(() => api.get("/care/rehab-flags", horseId ? { params: { horse_id: horseId } } : undefined)
    .then((r) => { setItems(r.data?.items || []); if (onAvailable) onAvailable(true); })
    .catch(() => { setItems(null); if (onAvailable) onAvailable(false); }), [horseId, onAvailable]);
  useEffect(() => { load(); }, [load]);
  if (!items || items.length === 0) return null;

  const resolve = async (id) => {
    if (!note.trim()) return;
    setBusy(true);
    try {
      await api.post(`/care/rehab-flags/${id}/resolve`, { note: note.trim() });
      toast.success("Review item resolved"); setOpen(null); setNote(""); load();
    } catch (err) {
      toast.error(err?.response?.data?.detail?.message || err?.response?.data?.detail || "Could not resolve it");
      load();
    } finally { setBusy(false); }
  };

  return (
    <Card hover={false} className={className} data-testid="rehab-review-items">
      <div className="label-eyebrow mb-1 flex items-center gap-2"><AlertTriangle className="w-3.5 h-3.5 text-equine-amber" /> Rehab steps over their limits</div>
      <p className="text-[12px] text-equine-platinum/60 mb-1">Each was recorded as done. Check what happened; resolving it does not change the horse's restrictions.</p>
      {items.map((item) => (
        <div key={item.id} className="py-2 hairline" data-testid={`rehab-review-item-${item.id}`}>
          <div className="text-equine-ivory text-[13.5px]">{item.task_title || "Rehab step"}</div>
          <div className="text-[12px] text-equine-platinum/60">{(item.reasons || []).map(reasonText).join(" · ")}</div>
          <div className="text-[12px] text-equine-platinum/50">
            {item.check?.total_minutes != null ? `${item.check.total_minutes} min recorded · ` : ""}
            {item.recorded_by_name || "Staff"} · {fmtDateTime(item.created_at)}
          </div>
          {open === item.id ? (
            <div className="mt-2 space-y-2">
              <input value={note} onChange={(e) => setNote(e.target.value)} placeholder="What was done about it"
                data-testid={`rehab-review-note-${item.id}`} className={input} />
              <div className="flex gap-2">
                <button type="button" disabled={!note.trim() || busy} onClick={() => resolve(item.id)}
                  data-testid={`rehab-review-resolve-${item.id}`} className="btn-primary text-[12px] !py-2 !px-3 disabled:opacity-40">Resolve</button>
                <button type="button" onClick={() => { setOpen(null); setNote(""); }} className="btn-secondary text-[12px] !py-2 !px-3">Not now</button>
              </div>
            </div>
          ) : (
            <button type="button" onClick={() => { setOpen(item.id); setNote(""); }} data-testid={`rehab-review-open-${item.id}`}
              className="btn-secondary text-[12px] !py-1.5 !px-3 mt-2">Review</button>
          )}
        </div>
      ))}
    </Card>
  );
}
