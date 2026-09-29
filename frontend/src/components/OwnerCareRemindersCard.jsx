/**
 * OwnerCareRemindersCard — the care schedules providers keep for the owner's
 * horses (FD-2026-09-28-38 item 4): what is due when, under which provider's
 * name, with a mute toggle per schedule. Muting never changes what the
 * provider can see.
 */
import React, { useCallback, useEffect, useState } from "react";
import { BellOff, Bell } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card } from "./Primitives";

export default function OwnerCareRemindersCard({ className = "" }) {
  const [rows, setRows] = useState(null);
  const load = useCallback(() => {
    api.get("/me/care-reminders").then((r) => setRows(r.data?.schedules || [])).catch(() => setRows([]));
  }, []);
  useEffect(() => { load(); }, [load]);

  const toggle = async (s) => {
    try {
      await api.post(`/me/care-reminders/${s.id}/${s.muted_by_owner ? "unmute" : "mute"}`);
      toast.success(s.muted_by_owner ? `Reminders from ${s.provider_name} are back on.` : `Reminders from ${s.provider_name} for ${s.horse_name} are muted.`);
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not update the reminder.");
    }
  };

  if (!rows || rows.length === 0) return null;
  return (
    <Card className={className} data-testid="owner-care-reminders-card">
      <h2 className="font-display text-2xl text-equine-ink mb-1">Care schedules</h2>
      <div className="text-[12.5px] text-equine-inkMuted mb-4">Kept by your providers. You are reminded seven days before each due date and on the day.</div>
      <div className="space-y-2">
        {rows.map((s) => (
          <div key={s.id} className="flex items-center justify-between gap-3 flex-wrap hairline py-2 text-[13px]" data-testid={`owner-care-reminder-${s.id}`}>
            <div>
              <div className="text-equine-ink">{s.horse_name} · {s.label}</div>
              <div className="text-[12px] text-equine-inkMuted">{s.provider_name} · {s.next_due_date ? `due ${s.next_due_date}` : "no date yet"}{s.muted_by_owner ? " · muted" : ""}</div>
            </div>
            <button type="button" onClick={() => toggle(s)} className="btn-secondary text-[12px] !py-1 !px-2.5 inline-flex items-center gap-1" data-testid={`owner-care-reminder-toggle-${s.id}`}>
              {s.muted_by_owner ? <Bell className="w-3.5 h-3.5" /> : <BellOff className="w-3.5 h-3.5" />} {s.muted_by_owner ? "Unmute" : "Mute"}
            </button>
          </div>
        ))}
      </div>
    </Card>
  );
}
