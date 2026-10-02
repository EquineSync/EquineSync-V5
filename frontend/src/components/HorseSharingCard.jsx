// FD-2026-10-02-43 item 7: a horse's owner decides what fellow barn members
// see beyond the basics (name, breed, colour, photo, stall). Barn staff and the
// horse's own people always see the full record; this card does not change that.
import React, { useCallback, useEffect, useState } from "react";
import { Eye } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card } from "./Primitives";

export default function HorseSharingCard({ className = "" }) {
  const [horses, setHorses] = useState([]);
  const load = useCallback(
    () => api.get("/horses/member-sharing").then((r) => setHorses(Array.isArray(r.data) ? r.data : [])).catch(() => setHorses([])),
    [],
  );
  useEffect(() => { load(); }, [load]);
  if (!horses.length) return null;

  const toggle = async (horse, group) => {
    try {
      const r = await api.put(`/horses/${horse.horse_id}/member-sharing`, { [group.key]: !group.shared });
      setHorses((rows) => rows.map((h) => (h.horse_id === horse.horse_id ? { ...h, groups: r.data.groups } : h)));
      toast.success(group.shared ? "No longer shared" : "Shared with barn members");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not save");
    }
  };

  return (
    <Card className={className} data-testid="horse-sharing-card">
      <div className="label-eyebrow">Privacy</div>
      <h3 className="font-display text-2xl text-equine-ivory mt-1 flex items-center gap-2"><Eye className="w-5 h-5 text-equine-lilac" /> What I share about my horses</h3>
      <p className="text-equine-silver/70 text-[13.5px] mt-2 max-w-xl">
        Other members of the barn always see a horse's name, breed, colour, photo and stall. Everything else stays private until you turn it on here. Barn staff see the full record either way, so they can care for the horse.
      </p>
      {horses.map((horse) => (
        <div key={horse.horse_id} className="mt-4 pt-3 hairline" data-testid={`horse-sharing-${horse.horse_id}`}>
          <div className="text-equine-ivory text-[15px] mb-2">{horse.name || "Horse"}</div>
          <div className="space-y-2">
            {horse.groups.map((group) => (
              <label key={group.key} className="flex items-center gap-2.5 text-[13.5px] text-equine-platinum/85 min-h-[32px]">
                <input type="checkbox" checked={!!group.shared} onChange={() => toggle(horse, group)} data-testid={`horse-sharing-${horse.horse_id}-${group.key}`} />
                {group.label}
              </label>
            ))}
          </div>
        </div>
      ))}
    </Card>
  );
}
