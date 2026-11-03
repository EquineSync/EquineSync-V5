import React, { useCallback, useEffect, useRef, useState } from "react";
import { api } from "../lib/api";
import { Card, PageHeader } from "../components/Primitives";
import { TurnoutRequestRow, useTurnoutRequestActions } from "../components/TurnoutRequestsPanel";

// C72: the turnout requests waiting on this person (the owner side for a trainer's or the barn's request; barn
// management for an owner's request, or where the owner gave standing care authority), and their own still
// waiting. The server decides who sees and decides what.
export default function TurnoutRequests() {
  const [box, setBox] = useState(null);
  const [failed, setFailed] = useState(false);
  const live = useRef(true);
  useEffect(() => () => { live.current = false; }, []);
  const load = useCallback(async () => {
    try {
      const caps = await api.get("/trainer-authority/capabilities");
      if (!caps.data?.turnout_requests) { if (live.current) { setBox({ off: true }); setFailed(false); } return; }
      const { data } = await api.get("/trainer-authority/turnout-requests");
      if (live.current) { setBox(data); setFailed(false); }
    } catch { if (live.current) setFailed(true); }
  }, []);
  useEffect(() => { load(); }, [load]);
  const { busy, decide, withdraw } = useTurnoutRequestActions(load);

  const section = (title, rows, empty, testid) => (
    <Card hover={false} className="mb-6" data-testid={testid}>
      <h3 className="font-display text-2xl text-equine-ivory mb-3">{title}</h3>
      {rows.length === 0 ? <div className="text-[13px] text-equine-platinum/60">{empty}</div>
        : rows.map((r) => <TurnoutRequestRow key={r.id} row={r} busy={busy} onDecide={decide} onWithdraw={withdraw} showHorse />)}
    </Card>
  );
  return (
    <div data-testid="turnout-requests-page">
      <PageHeader eyebrow="Turnout" title="Turnout requests" subtitle="Changes to a horse's turnout group, stall or turnout time, waiting on a decision." />
      {failed && <div role="alert" className="text-equine-platinum/60 text-sm flex items-center gap-3 mb-4" data-testid="turnout-requests-failed">
        Turnout requests could not be loaded.
        <button type="button" className="btn-secondary min-h-[44px]" onClick={load}>Try again</button></div>}
      {!failed && !box && <div role="status" className="text-equine-platinum/60 text-sm">Loading…</div>}
      {box?.off && <div className="text-equine-platinum/60 text-sm" data-testid="turnout-requests-off">Turnout requests are not in use at this barn.</div>}
      {box && !box.off && <>
        {section("Waiting on you", box.to_decide, "Nothing is waiting on you.", "turnout-requests-to-decide")}
        {section("Your requests", box.mine, "You have no requests waiting.", "turnout-requests-mine")}
        {box.truncated && <div className="text-[12px] text-equine-platinum/60" data-testid="turnout-requests-truncated">
          This barn has many waiting requests; only the oldest were checked for ones waiting on you.</div>}
      </>}
    </div>
  );
}
