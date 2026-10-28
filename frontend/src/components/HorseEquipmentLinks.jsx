import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";

// Founder B7 phase 3 (FACILITY_FEATURES=horse_equipment_links): a horse's
// equipment row may point at its owner's own tack record. The ledger row is not
// changed; the link shows the item's current name and condition, never notes.
const label = (v) => String(v || "").replace(/_/g, " ");

export default function HorseEquipmentLinks({ horseId, equipment = [] }) {
  const [on, setOn] = useState(false);
  const [links, setLinks] = useState({});
  const [options, setOptions] = useState(null);  // null: this person may not link here
  const [busy, setBusy] = useState(false);
  const live = useRef(true);

  const load = useCallback(async () => {
    try {
      const [l, o] = await Promise.all([api.get(`/horse-equipment-links/${horseId}`), api.get(`/horse-equipment-links/${horseId}/linkable`)]);
      if (!live.current) return;
      setLinks(Object.fromEntries((Array.isArray(l.data) ? l.data : []).map((row) => [row.equipment_id, row])));
      setOptions(Array.isArray(o.data) ? o.data : []);
    } catch {
      if (live.current) setOptions(null);
    }
  }, [horseId]);
  useEffect(() => {
    live.current = true;
    api.get("/horse-equipment-links/capabilities").then(({ data }) => {
      if (!live.current) return;
      setOn(Boolean(data?.enabled));
      if (data?.enabled) load();
    }).catch(() => { if (live.current) setOn(false); });
    return () => { live.current = false; };
  }, [load]);
  if (!on || options === null || equipment.length === 0) return null;

  const change = async (equipmentId, itemId) => {
    if (busy) return;
    setBusy(true);
    try {
      await api.put(`/horse-equipment-links/${horseId}/${equipmentId}`, { owner_tack_item_id: itemId || null });
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : detail?.message || "Could not save the link. Refreshed.");
    } finally {
      await load();
      setBusy(false);
    }
  };

  return (
    <div className="mt-3 space-y-1.5" data-testid="horse-equipment-links">
      <div className="text-[10.5px] tracking-[0.18em] uppercase text-equine-platinum/55">Linked tack</div>
      {equipment.map((eq) => {
        const link = links[eq.id];
        return (
          <div key={eq.id} className="flex items-center gap-2 flex-wrap text-[12.5px]" data-testid={`horse-equipment-link-${eq.id}`}>
            <span className="text-equine-silver">{eq.label || eq.category}:</span>
            {link ? (link.available
              ? <span>{link.item.name} · {label(link.item.category)} · {link.item.condition ? label(link.item.condition) : "condition not recorded"}</span>
              : <span className="text-equine-platinum/55">linked item no longer available here</span>)
              : <span className="text-equine-platinum/55">not linked</span>}
            {(options.length > 0 || Boolean(link)) && (
              <select className="input text-[12px]" value={link?.owner_tack_item_id || ""} disabled={busy}
                aria-label={`Link ${eq.label || eq.category} to tack`} onChange={(e) => change(eq.id, e.target.value)}>
                <option value="">No link</option>
                {/* A link to an item no longer listed here can still be cleared. */}
                {link && !options.some((o) => o.id === link.owner_tack_item_id) && (
                  <option value={link.owner_tack_item_id} disabled>Unavailable item</option>
                )}
                {options.map((o) => <option key={o.id} value={o.id}>{o.name}</option>)}
              </select>
            )}
          </div>
        );
      })}
    </div>
  );
}
