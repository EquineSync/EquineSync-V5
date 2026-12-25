import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { activeBarn, parseDate } from "../lib/api";
import { invoiceDollars } from "../lib/invoiceFinancialProjection";
import { useAuth } from "../context/AuthContext";
import useCareRead from "../hooks/useCareRead";
import {
  UtensilsCrossed, Pill, Hammer, Stethoscope, Activity, Sparkles, Calendar,
  Trees, BedDouble, Circle,
} from "lucide-react";
import { SHARED_TASK, SHARED_TASK_NOTE } from "../lib/sharedTaskNote";

const CATEGORY_META = {
  feed:        { label: "Feeding",    icon: UtensilsCrossed },
  medication:  { label: "Medication", icon: Pill            },
  farrier:     { label: "Farrier",    icon: Hammer          },
  vet:         { label: "Veterinary", icon: Stethoscope     },
  rehab:       { label: "Rehab",      icon: Activity        },
  turnout_out: { label: "Turnout",    icon: Trees           },
  turnout_in:  { label: "Bring-in",   icon: Trees           },
  stall_clean: { label: "Stall",      icon: BedDouble       },
  custom:      { label: "Task",       icon: Circle          },
  identity:    { label: "Identity",   icon: Sparkles        },   // identity, passport and lifecycle events (FF-06-R003)
};

const OUTCOME_PHRASING = {
  done:    "completed",
  partial: "partially completed",
  skipped: "skipped",
  refused: "refused",
  issue:   "noted as an issue",
};

// Founder C58: a dose's event says the founder's word, where the server sends it (CARE_DOSE_OUTCOMES_ENABLED).
const DOSE_PHRASING = { administered: "administered", partial: "partly given", "not given": "not given",
  refused: "refused", error: "error recorded" };

const fmtFollowUp = (raw) => {
  if (!raw) return null;
  try {
    const d = parseDate(raw);
    if (isNaN(d)) return null;
    return d.toLocaleDateString("en-US", { month: "short", day: "numeric" });
  } catch { return null; }
};

// Founder, 31 Oct 2026 15:21Z: owners see every care task, so each kind of event says what happened.
const EVENT_PHRASING = {
  "task.created":           () => "scheduled",
  "task.skipped":           (snap) => (snap.outcome === "refused" ? "refused" : "skipped"),
  "task.partial_recorded":  () => "partially completed",
  "task.voided":            () => "record withdrawn by the barn",
  "task.reassigned":        () => "reassigned",
  "task.outcome_corrected": (snap) => `corrected to ${OUTCOME_PHRASING[snap.after] || "a new outcome"}`,
};

const phrase = (ev) => {
  const cat = CATEGORY_META[ev.category];
  if (!cat) return ev.payload_snapshot?.title || "Care update";
  const snap = ev.payload_snapshot || {};
  if (ev.category === "identity") return snap.title || cat.label;   // the server words these in full
  const title = snap.title || cat.label;
  if (ev.category === "medication" && typeof ev.outcome_word === "string" && ev.outcome_word) {
    const said = DOSE_PHRASING[ev.outcome_word] || ev.outcome_word;
    return ev.event_type === "task.outcome_corrected" ? `${title} corrected to ${ev.outcome_word}` : `${title} ${said}`;
  }
  const byEvent = EVENT_PHRASING[ev.event_type];
  if (byEvent) return `${title} ${byEvent(snap)}`;
  const outcome = snap.outcome;
  const verb = outcome ? OUTCOME_PHRASING[outcome] || "completed" : "completed";
  return `${title} ${verb}`;
};

// FF-06-R003 (Q7): who did it and who recorded it, where the server names them (staff, and the owner side). One person
// reads "By A"; two read "Done by A · Recorded by B"; no person on record (the system) reads nothing.
const named = (value) => (typeof value === "string" && value.trim() ? value.trim() : null);
const peopleLine = (people) => {
  if (!people || typeof people !== "object") return null;
  const by = named(people.by), done = named(people.done_by), saved = named(people.recorded_by);
  if (done && saved) return `Done by ${done} · Recorded by ${saved}`;
  if (by || done) return `By ${by || done}`;
  return saved ? `Recorded by ${saved}` : null;
};

/** Returns small grey footnote lines underneath the headline. */
const detailsFor = (ev) => {
  const snap = ev.payload_snapshot || {};
  const lines = [];
  const people = peopleLine(ev.people);
  if (people) lines.push(people);
  if (snap.vet_name) lines.push(`with ${snap.vet_name}`);
  if (snap.farrier_name) lines.push(`with ${snap.farrier_name}`);
  if (snap.cost && snap.cost > 0) lines.push(invoiceDollars(snap.cost));   // cents included, as on the invoice
  const followUp = fmtFollowUp(snap.follow_up_due || snap.next_visit_due);
  if (followUp) lines.push(`next due ${followUp}`);
  if (snap.notes) lines.push(snap.notes);
  if (ev.notes_state === "under_review") lines.push(UNDER_REVIEW);  // owner transparency T4
  if (ev.notes_state === SHARED_TASK) lines.push(SHARED_TASK_NOTE);  // G-067
  return lines;
};

// FF-06-R003: when the care happened (the server's happened_at; older responses carry occurred_at only).
const happened = (ev) => {
  if (ev.time_known === false) return null;   // the server could not read it: never guessed from occurred_at here
  const value = ev.time_known === undefined ? ev.occurred_at : ev.happened_at;
  if (typeof value !== "string" || !value) return null;   // new Date(null) would be 1970, never a real time
  const t = new Date(value);
  return Number.isFinite(t.getTime()) ? t : null;
};

// Founder C82: a day and a time read on the barn's clock, wherever the reader is, so they match the date filter. A
// response without a zone this browser can read (an older server, or a name newer than the browser) reads on the
// viewer's clock, as it always did, and the page says so.
const readableZone = (zone) => {
  if (typeof zone !== "string" || !zone) return null;
  try { new Intl.DateTimeFormat("en-US", { timeZone: zone }); return zone; } catch { return null; }
};
const barnDay = (d, zone) => {
  const parts = new Intl.DateTimeFormat("en-US", { timeZone: zone || undefined, year: "numeric", month: "2-digit", day: "2-digit" }).formatToParts(d);
  const part = (type) => parts.find((p) => p.type === type).value;
  return `${part("year")}-${part("month")}-${part("day")}`;
};
const barnTime = (value, zone) => parseDate(value).toLocaleTimeString("en-US", { hour: "numeric", minute: "2-digit", timeZone: zone || undefined });
const dayHeading = (day) => {
  const [y, m, d] = day.split("-").map(Number);
  return new Date(Date.UTC(y, m - 1, d, 12)).toLocaleDateString("en-US", { month: "short", day: "numeric", year: "numeric", timeZone: "UTC" });
};

// Days newest first, in the server's order within a day; items whose time is not recorded come last, together.
const groupByDay = (items, zone) => {
  const groups = new Map();
  const unknown = [];
  for (const ev of items) {
    const d = happened(ev);
    if (!d) { unknown.push(ev); continue; }
    const day = ev.asserted_date || barnDay(d, zone);   // a stated day is that day, whatever the clock
    if (!groups.has(day)) groups.set(day, { day, items: [] });
    groups.get(day).items.push(ev);
  }
  const days = Array.from(groups.values()).sort((a, b) => b.day.localeCompare(a.day));
  return unknown.length ? [...days, { day: null, items: unknown }] : days;
};

const UNDER_REVIEW = "An older note the barn is reviewing";

// A date input reports a partly typed year (0002-10-03) as a real date; nothing is read until the year is whole.
const wholeDate = (value) => !value || value >= "1900";

/**
 * Owner-visible timeline. For the owner view the backend returns every task
 * category and event (founder, 31 Oct 2026), holding notes and custom titles on
 * events owners never saw before (task_engine.owner_timeline_view). Pass
 * `owner_view=true` for explicit signal. Owner transparency T4 (founder Q1-Q4, 31 Oct 2026 18:21Z): where the
 * server offers notes, "Show notes" asks for them; one the barn is still reviewing says so.
 */
export default function CuratedTimeline({ horseId, limit = 40, ownerView = true, recordLink }) {
  const { user } = useAuth() || {};
  const barn = activeBarn.get() || user?.barn_id || user?.primary_barn_id;
  return <ScopedTimeline key={JSON.stringify([horseId,limit,ownerView,user?.id,barn,user?.role,user?.platform_role])} horseId={horseId} limit={limit} ownerView={ownerView} recordLink={recordLink}/>;
}

function ScopedTimeline({horseId,limit,ownerView,recordLink}) {
  const [items, setItems] = useState(null);
  const [failed,setFailed] = useState(false);
  const [offered,setOffered] = useState(false);
  const [more,setMore] = useState(false);
  const [zone,setZone] = useState(null);
  const [showNotes,setShowNotes] = useState(false);
  // FF-06-R003 (founder C82): inclusive dates, read by the server in the barn's time zone.
  const [from,setFrom] = useState("");
  const [to,setTo] = useState("");
  const epoch = useRef(0);
  const keep = useRef(false);  // a Show-notes tap keeps the list (and the button's focus) while it reloads
  const read = useCareRead(()=>{setItems(null);setFailed(true);},horseId);
  const refresh = useCallback(async()=>{
    if(!wholeDate(from)||!wholeDate(to)){setItems(shown=>shown??[]);return;}   // this may have stopped a read in flight
    const attempt=++epoch.current;if(!keep.current)setItems(null);keep.current=false;setFailed(false);setMore(false);
    if(!horseId||(from&&to&&from>to)){setItems([]);return;}
    try {
      const {data}=await read(`/horses/${encodeURIComponent(horseId)}/timeline?owner_view=${ownerView}&limit=${limit}${showNotes?"&notes=1":""}${from?`&from=${from}`:""}${to?`&to=${to}`:""}`);
      // A row whose time is not recorded is shown as such (FF-06-R003); only a malformed row fails the read.
      if(!Array.isArray(data?.items)||data.items.some(row=>!row||typeof row.id!=="string"||!row.id||(row.time_known!==false&&!happened(row))))throw new Error("Recent care could not be confirmed");
      if(attempt===epoch.current){setItems(data.items);setOffered(data.notes_available===true);setMore(data.more===true);setZone(readableZone(data.barn_timezone));}
    } catch {if(attempt===epoch.current){setItems(null);setFailed(true);}}
  },[horseId,limit,ownerView,read,showNotes,from,to]);
  useEffect(() => {
    refresh();
    return ()=>{epoch.current+=1;};
  }, [refresh]);

  const toggleNotes = () => { keep.current = true; setShowNotes(v=>!v); };
  const filtered = Boolean(from || to);
  const crossed = Boolean(from && to && from > to);
  // Always on view and never remounted, so a date can be typed digit by digit, and one that found nothing changed.
  const dateFilter = (
    <div className="flex flex-wrap items-end gap-3 mb-4 text-sm" data-testid="timeline-date-filter">
      <label className="flex flex-col">
        <span>From</span>
        <input type="date" value={from} max={to || undefined} onChange={(e)=>setFrom(e.target.value)} className="border rounded px-2 py-1" data-testid="timeline-from" />
      </label>
      <label className="flex flex-col">
        <span>To</span>
        <input type="date" value={to} min={from || undefined} onChange={(e)=>setTo(e.target.value)} className="border rounded px-2 py-1" data-testid="timeline-to" />
      </label>
      {filtered && <button type="button" className="underline" onClick={()=>{setFrom("");setTo("");}} data-testid="timeline-clear-dates">Clear dates</button>}
      <span className="text-equine-inkMuted" data-testid="timeline-zone">{zone ? `Dates and times are ${zone.replace(/_/g, " ")}.` : "The dates you choose follow the barn's clock."}</span>
    </div>
  );
  let body;
  if(failed)body = <div className="py-6 space-y-3"><p role="alert">Recent care activity is unavailable in this account or facility.</p><button type="button" className="btn-secondary" onClick={refresh}>Refresh recent care</button>
    {showNotes && <button type="button" className="btn-secondary ml-2" onClick={()=>setShowNotes(false)} data-testid="timeline-hide-notes-after-failure">Hide notes</button>}</div>;
  else if (items === null) body = (
    <div className="py-10 text-center text-equine-inkMuted text-sm">
      Gathering recent care…
    </div>
  );
  else if (!items.length) body = (
    <div className="py-10 text-center">
      <Sparkles className="w-6 h-6 text-equine-lavender mx-auto mb-2" />
      <div className="text-[15px] text-equine-ink">{crossed ? "The From date is after the To date." : filtered ? "Nothing recorded between these dates." : "No recent care activity returned."}</div>
      <div className="text-sm text-equine-inkMuted mt-1">
        {filtered ? "Change or clear the dates to see more." : "Recorded care milestones will appear here when available."}
      </div>
    </div>
  );
  else body = <TimelineDays items={items} offered={offered} showNotes={showNotes} toggleNotes={toggleNotes} more={more} zone={zone} recordLink={recordLink} />;

  return <div>{dateFilter}{body}</div>;
}

function TimelineDays({items,offered,showNotes,toggleNotes,more,zone,recordLink}) {
  const days = groupByDay(items, zone);

  return (
    <div data-testid="curated-timeline" className="space-y-7">
      {more && <p className="text-sm text-equine-inkMuted" data-testid="timeline-more">Showing the latest {items.length} in these dates. Narrow the dates to see earlier ones.</p>}
      {(offered || showNotes) && <div className="flex justify-end">
        <button type="button" className="btn-secondary" aria-pressed={showNotes} onClick={toggleNotes}
                data-testid="timeline-show-notes">{showNotes ? "Hide notes" : "Show notes"}</button>
      </div>}
      {days.map(({ day, items: dayItems }) => (
        <section key={day || "time-not-recorded"} data-testid={day ? undefined : "timeline-time-not-recorded"}>
          <div className="flex items-center gap-3 mb-3">
            <Calendar className="w-3.5 h-3.5 text-equine-inkMuted" />
            <div className="text-sm uppercase tracking-[0.06em] text-equine-inkMuted font-semibold">
              {day ? dayHeading(day) : "Time not recorded"}
            </div>
            <div className="flex-1 h-px bg-equine-hairline" />
          </div>
          <ol className="relative ml-2 pl-5 border-l border-equine-hairline space-y-3.5">
            {dayItems.map((ev) => {
              const meta = CATEGORY_META[ev.category] || { label: "Update", icon: Sparkles };
              const Icon = meta.icon;
              // FF-06-R003 (Q8): where this page shows the record to this reader, the page says (never a refusal).
              const opens = typeof recordLink === "function" ? recordLink(ev) : null;
              return (
                <li key={ev.id} className="relative">
                  <span className="absolute -left-[27px] top-1.5 w-3.5 h-3.5 rounded-full bg-equine-card border-2 border-equine-lavender" />
                  <div className="bg-equine-card rounded-xl border border-equine-hairline px-4 py-3">
                    <div className="flex items-start gap-3">
                      <div className="w-9 h-9 rounded-lg bg-equine-soft flex items-center justify-center flex-shrink-0">
                        <Icon strokeWidth={1.5} className="w-4 h-4 text-equine-navy" />
                      </div>
                      <div className="flex-1 min-w-0">
                        <div className="text-[15px] text-equine-ink font-medium">{phrase(ev)}</div>
                        <div className="text-sm text-equine-inkMuted mt-0.5 flex items-center gap-2 flex-wrap">
                          {happened(ev) && !ev.asserted_date && <span>{barnTime(ev.happened_at || ev.occurred_at, zone)}</span>}
                          {detailsFor(ev).map((line, i) => (
                            <React.Fragment key={i}>
                              <span className="text-equine-inkMuted">·</span>
                              <span className="break-words max-w-[260px]">{line}</span>
                            </React.Fragment>
                          ))}
                        </div>
                        {typeof opens === "string" && opens && <Link to={opens} data-testid="timeline-open-record"
                          className="inline-block mt-1 py-1 text-sm text-equine-deepIce underline underline-offset-4">Open Record</Link>}
                      </div>
                    </div>
                  </div>
                </li>
              );
            })}
          </ol>
        </section>
      ))}
    </div>
  );
}
