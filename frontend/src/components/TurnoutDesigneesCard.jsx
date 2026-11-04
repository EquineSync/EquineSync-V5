import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { refusalText } from "../lib/recordWrites";
import { Card } from "./Primitives";

// FF-18-R004 (FACILITY_FEATURES=turnout_plans): management or a trainer names staff who can change turnout plans for them,
// and ends that at any time. With the switch off, or for anyone who can't designate, the server refuses and this shows nothing.
export default function TurnoutDesigneesCard({ className = "mb-6" }) {
  const [rows, setRows] = useState(null);
  const [people, setPeople] = useState([]);
  const [pick, setPick] = useState("");
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  const load = useCallback(async () => {
    try {
      const [list, offered] = await Promise.all([api.get("/turnout-plans/designees"), api.get("/turnout-plans/designees/people")]);
      if (!live.current) return;
      setRows(Array.isArray(list.data) ? list.data : []);
      setPeople(Array.isArray(offered.data) ? offered.data : []);
    } catch { if (live.current) setRows(null); }
  }, []);
  useEffect(() => { live.current = true; load(); return () => { live.current = false; }; }, [load]);
  if (rows === null) return null;
  const change = async (body, done, fallback) => {
    if (busy) return;
    setBusy(true);
    try {
      await api.post("/turnout-plans/designees", body);
      toast.success(done);
      setPick("");
    } catch (err) {
      toast.error(refusalText(err, fallback));
    } finally {
      await load();  // after a refusal too: someone may have ended it already
      if (live.current) setBusy(false);
    }
  };
  // Two people can each name the same person; ending it here ends what the server lets this reader end.
  const named = [...new Map(rows.map((row) => [row.user_id, row])).values()];
  const free = people.filter((p) => !named.some((row) => row.user_id === p.id));
  return (
    <Card hover={false} className={className} data-testid="turnout-designees">
      <div className="label-eyebrow-muted mb-1">Who can change turnout plans for you</div>
      <p className="text-[12.5px] text-equine-inkMuted mb-3">Staff you add here can change turnout plans for you. You can end it at any time.</p>
      {named.length > 0 && <ul className="space-y-1 mb-3">{named.map((row) => (
        <li key={row.user_id} className="flex items-center gap-2 flex-wrap text-sm" data-testid={`turnout-designee-${row.user_id}`}>
          <span>{row.name || "Staff member"}</span>
          <button type="button" className="btn-secondary text-[12px] min-h-[44px]" disabled={busy} data-testid={`turnout-designee-end-${row.user_id}`}
            onClick={() => change({ user_id: row.user_id, revoke: true }, "Ended.", "That couldn't be ended.")}>End</button>
        </li>))}</ul>}
      {free.length > 0 ? <div className="flex gap-2 flex-wrap items-end">
        <label className="block flex-1 min-w-[220px]"><div className="label-eyebrow mb-1.5">Staff member</div>
          <select value={pick} disabled={busy} onChange={(e) => setPick(e.target.value)} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2" data-testid="turnout-designee-pick">
            <option value="">Choose a person…</option>
            {free.map((p) => <option key={p.id} value={p.id}>{p.name} ({String(p.role || "").replace(/_/g, " ")})</option>)}
          </select></label>
        <button type="button" className="btn-secondary min-h-[44px]" disabled={busy || !pick} data-testid="turnout-designee-add"
          onClick={() => change({ user_id: pick }, "Added.", "That person couldn't be added.")}>Add</button>
      </div> : <p className="text-sm text-equine-inkMuted" data-testid="turnout-designee-none">There's nobody else to add.</p>}
    </Card>
  );
}
