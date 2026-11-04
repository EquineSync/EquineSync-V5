// FF-09-R009: the Care home. One day's care work by horse, by location or by person (core/care_views.py, FF-09-R001),
// with the view and the day in the address, so Back returns to exactly this list. A horse links to its care plan and
// its care history. Shown only where the server offers the views; otherwise a safe unavailable state.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { api, fmtTime } from "../lib/api";
import { withMergedHorses } from "../lib/ownerNeeded";
import useCareRead from "../hooks/useCareRead";
import { Card, PageHeader } from "../components/Primitives";
import UnavailableState from "../components/UnavailableState";

const VIEWS = [["horse", "By horse"], ["location", "By location"], ["assignee", "By person"]];
const STATUS = { completed: "Done", skipped: "Not done", overdue: "Overdue", due: "Due", scheduled: "Scheduled",
  in_progress: "In progress", cancelled: "Cancelled" };
const words = (code) => String(code || "").replace(/_/g, " ");
const DAY = /^\d{4}-\d{2}-\d{2}$/;

export default function Care() {
  const [params, setParams] = useSearchParams();
  const view = VIEWS.some(([v]) => v === params.get("view")) ? params.get("view") : null;
  const date = DAY.test(params.get("date") || "") ? params.get("date") : null;
  const [state, setState] = useState({ data: null, failed: null });
  const [names, setNames] = useState({});  // horse id -> name, from the roster this person may read
  const epoch = useRef(0);
  const read = useCareRead(() => { epoch.current += 1; setState({ data: null, failed: "locked" }); });

  const load = useCallback(async () => {
    const attempt = ++epoch.current;
    try {
      const { data } = await read("/care/views", { params: { ...(view ? { view } : {}), ...(date ? { date } : {}) } });
      if (attempt !== epoch.current) return;
      if (!Array.isArray(data?.groups)) throw new Error("not a view");
      setState({ data, failed: null });
    } catch (err) {
      if (attempt !== epoch.current) return;
      const status = err?.response?.status;
      setState({ data: null, failed: status === 403 ? "forbidden" : status === 404 ? "off" : "error" });
    }
  }, [read, view, date]);
  useEffect(() => { load(); return () => { epoch.current += 1; }; }, [load]);
  useEffect(() => {
    let live = true;
    read("/horses", withMergedHorses()).then((r) => {
      if (live && Array.isArray(r?.data)) setNames(Object.fromEntries(r.data.map((h) => [h.id, h.barn_name || h.name])));
    }).catch(() => {});
    return () => { live = false; };
  }, [read]);

  const choose = (next) => {  // the choice lives in the address; the server also remembers it for next time
    setParams((p) => { const n = new URLSearchParams(p); n.set("view", next); return n; });
    Promise.resolve().then(() => api.put("/care/views/preference", { view: next })).catch(() => {});
  };
  // A date being typed passes through partial years: each edit replaces the entry, so Back is one step.
  const setDay = (value) => setParams((p) => { const n = new URLSearchParams(p); if (DAY.test(value)) n.set("date", value); else n.delete("date"); return n; },
                                      { replace: true });

  const header = <PageHeader eyebrow="Care" title="Care" subtitle="Today's care work by horse, by location or by person." />;
  if (state.failed === "locked") return <div data-testid="care-page">{header}<div role="status">Sign in again to view care.</div></div>;
  if (state.failed === "forbidden") return <div data-testid="care-page">{header}<UnavailableState /></div>;
  if (state.failed === "off") return <div data-testid="care-page">{header}<UnavailableState title="Care views are not switched on yet" message="Use Today and each horse's Care Ledger meanwhile." /></div>;
  const data = state.data;
  const current = view || data?.view || "horse";  // the tab follows the click at once
  const stale = !!data && ((view && data.view !== view) || (date && data.date !== date));
  return (
    <div data-testid="care-page">
      {header}
      <div className="flex flex-wrap items-center gap-2 mb-4">
        <div role="tablist" aria-label="Group care work" className="flex flex-wrap gap-2">
          {VIEWS.map(([v, label]) => (
            <button key={v} type="button" role="tab" aria-selected={current === v} onClick={() => choose(v)}
                    className={current === v ? "btn-primary min-h-[44px]" : "btn-secondary min-h-[44px]"} data-testid={`care-view-${v}`}>{label}</button>
          ))}
        </div>
        <label className="text-[13px] ml-auto">Day <input type="date" value={date || data?.date || ""} onChange={(e) => setDay(e.target.value)}
                                                          className="ml-2 bg-transparent border rounded px-2 py-1" data-testid="care-day" /></label>
      </div>
      {state.failed === "error" && <Card hover={false}><p role="status" className="text-[13px]">Care work could not be loaded.</p>
        <button type="button" className="btn-secondary mt-2" onClick={load}>Try again</button></Card>}
      {(!data || stale) && !state.failed && <div className="text-equine-platinum/60" role="status" data-testid="care-loading">Loading…</div>}
      {data && data.location_basis && current === "location" && <p className="text-[12px] text-equine-platinum/60 mb-2">Grouped by the {data.location_basis}.</p>}
      {data && data.groups.length === 0 && <Card hover={false}><p className="text-[13px]" role="status">No care work is scheduled for this day.</p></Card>}
      <div className="space-y-4">
        {(data?.groups || []).map((g) => (
          <Card key={g.key} hover={false} data-testid={`care-group-${g.key}`}>
            <div className="flex flex-wrap items-baseline justify-between gap-2 mb-2">
              <h2 className="font-display text-xl text-equine-ivory">{g.label}</h2>
              {g.horse_id && (
                <span className="flex gap-3 text-[13px]">
                  <Link to={`/horses/${encodeURIComponent(g.horse_id)}?tab=care#care-plan`} data-testid={`care-plan-link-${g.horse_id}`}>Care plan</Link>
                  <Link to={`/horses/${encodeURIComponent(g.horse_id)}?tab=care#care-history`} data-testid={`care-history-link-${g.horse_id}`}>Care history</Link>
                </span>
              )}
            </div>
            <ul className="divide-y divide-equine-hairline text-[13px]">
              {g.occurrence_ids.map((id) => data.occurrences[id]).filter(Boolean).map((o) => (
                <li key={o.id} className="py-1.5 flex flex-wrap gap-x-3" data-testid={`care-occurrence-${o.id}`}>
                  <span className="text-equine-platinum/60 w-16">{o.scheduled_at ? fmtTime(o.scheduled_at) : ""}</span>
                  <span className="text-equine-ivory">{o.title || words(o.category)}</span>
                  <span className="text-equine-platinum/60">{STATUS[o.status] || words(o.status)}{o.outcome && o.outcome !== "done" ? ` · ${words(o.outcome)}` : ""}</span>
                  {!g.horse_id && (o.linked_horse_ids || []).filter((hid) => names[hid]).map((hid) => (
                    <span key={hid} className="basis-full sm:basis-auto">
                      <Link to={`/horses/${encodeURIComponent(hid)}?tab=care#care-history`} data-testid={`care-occurrence-horse-${o.id}-${hid}`}>{names[hid]}</Link>
                      {g.planned_for_horse?.[hid]?.pasture ? <span className="text-equine-platinum/55"> · planned: {g.planned_for_horse[hid].pasture}</span> : null}
                      {g.stale_for_horse?.[hid] ? <span className="text-equine-platinum/55"> · location may be out of date ({g.stale_for_horse[hid].reason})</span> : null}
                      {(g.ambiguous_name_horse_ids || []).includes(hid) ? <span className="text-equine-platinum/55"> · its name matches more than one place</span> : null}
                    </span>
                  ))}
                </li>
              ))}
            </ul>
          </Card>
        ))}
      </div>
    </div>
  );
}
