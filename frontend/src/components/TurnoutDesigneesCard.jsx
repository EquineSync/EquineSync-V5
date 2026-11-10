import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { refusalText } from "../lib/recordWrites";
import { Card } from "./Primitives";

// FF-18-R004 (FACILITY_FEATURES=turnout_plans): management or a trainer names staff who can change turnout plans for them,
// and ends that at any time. Under C72 (trainer_authority) turnout changes are requests, so a designation has no effect and
// this shows nothing (lead, 4 Nov 2026).
const WHO = { trainer: "a trainer", barn_manager: "a manager", barn_owner: "the owner", admin: "an admin" };

export default function TurnoutDesigneesCard({ className = "mb-6" }) {
  const { user } = useAuth();
  const [shown, setShown] = useState(false);
  const [rows, setRows] = useState(undefined);  // undefined: not read yet; a later failed read keeps what's on screen
  const [people, setPeople] = useState([]);
  const [failed, setFailed] = useState(false);
  const [pick, setPick] = useState("");
  const [busy, setBusy] = useState(false);
  const live = useRef(true);
  const load = useCallback(async () => {
    try {
      const [list, offered] = await Promise.all([api.get("/turnout-plans/designees"), api.get("/turnout-plans/designees/people")]);
      if (!live.current) return;
      setRows(Array.isArray(list.data) ? list.data : []);
      setPeople(Array.isArray(offered.data) ? offered.data : []);
      setFailed(false);
    } catch { if (live.current) setFailed(true); }
  }, []);
  useEffect(() => {
    live.current = true;
    api.get("/turnout-plans/designees/capabilities").then(({ data }) => {
      if (!live.current || !data?.can_designate || data.superseded) return;
      setShown(true);
      load();
    }).catch(() => {});
    return () => { live.current = false; };
  }, [load]);
  if (!shown) return null;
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
  const list = rows || [];
  const mine = list.filter((row) => row.designated_by === user?.id);
  const others = list.filter((row) => row.designated_by !== user?.id);
  const free = people.filter((p) => !mine.some((row) => row.user_id === p.id));
  const line = (row, words) => (
    <li key={`${row.user_id}:${row.designated_by}`} className="flex items-center gap-2 flex-wrap text-sm" data-testid={`turnout-designee-${row.user_id}-${row.designated_by}`}>
      <span>{words}</span>
      <button type="button" className="btn-secondary text-[12px] min-h-[44px]" disabled={busy} data-testid={`turnout-designee-end-${row.user_id}-${row.designated_by}`}
        onClick={() => change({ user_id: row.user_id, designated_by: row.designated_by, revoke: true }, "Ended.", "That couldn't be ended.")}>End</button>
    </li>);
  return (
    <Card hover={false} className={className} data-testid="turnout-designees">
      <div className="label-eyebrow-muted mb-1">Who can change turnout plans for you</div>
      <p className="text-[12.5px] text-equine-inkMuted mb-3">Staff you add here can change turnout plans for you. You can end it at any time.</p>
      {failed && <p role="alert" className="text-sm mb-3" data-testid="turnout-designee-failed">This list couldn't be loaded. Reload the page to try again.</p>}
      {mine.length > 0 && <ul className="space-y-1 mb-3">{mine.map((row) => line(row, row.name || "Staff member"))}</ul>}
      {others.length > 0 && <>
        <div className="label-eyebrow-muted mb-1">Added by someone else</div>
        <p className="text-[12.5px] text-equine-inkMuted mb-1">They work within what that person can change. Ending one here ends it for them.</p>
        <ul className="space-y-1 mb-3">{others.map((row) => line(row, `${row.name || "Staff member"}, added by ${WHO[row.designated_by_role] || "someone else"}`))}</ul>
      </>}
      {rows !== undefined && (free.length > 0 ? <div className="flex gap-2 flex-wrap items-end">
        <label className="block flex-1 min-w-[220px]"><div className="label-eyebrow mb-1.5">Staff member</div>
          <select value={pick} disabled={busy} onChange={(e) => setPick(e.target.value)} className="w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2" data-testid="turnout-designee-pick">
            <option value="">Choose a person…</option>
            {free.map((p) => <option key={p.id} value={p.id}>{p.name} ({String(p.role || "").replace(/_/g, " ")})</option>)}
          </select></label>
        <button type="button" className="btn-secondary min-h-[44px]" disabled={busy || !pick} data-testid="turnout-designee-add"
          onClick={() => change({ user_id: pick }, "Added.", "That person couldn't be added.")}>Add</button>
      </div> : <p className="text-sm text-equine-inkMuted" data-testid="turnout-designee-none">There's nobody else to add.</p>)}
    </Card>
  );
}
