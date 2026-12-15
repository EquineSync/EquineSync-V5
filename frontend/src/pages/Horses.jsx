import React, { useCallback, useEffect, useRef, useState, useSyncExternalStore } from "react";
import { Link, useSearchParams } from "react-router-dom";
import { activeBarn, api, subscribeAuthorityChanges } from "../lib/api";
import { useTemporaryRequestsAvailable } from "../lib/serviceRequestCapabilities";
import StaffTemporaryRequests from "./StaffTemporaryRequests";
import { Card, PageHeader, StatusPill, Empty } from "../components/Primitives";
import { Search, Plus } from "lucide-react";
import { VisibilityTemplateDrawer } from "./CareLedgerTab";
import { useAuth } from "../context/AuthContext";
import QuickAddSheet from "../components/QuickAddSheet";
import { newHorseFields, newHorsePayload, useNewHorseTurnout } from "../lib/turnoutLocation";
import { UsageMeter } from "../components/UsageMeter";
import { useSubscriptionUsage } from "../lib/useSubscriptionUsage";
import { ownerNeeded, seesOwnerNeeded } from "../lib/ownerNeeded";

const ADD_FIELDS = [
  { key: "name", label: "Show name", required: true, placeholder: "Horse name" },
  { key: "barn_name", label: "Barn name", placeholder: "Barn name" },
  { key: "breed", label: "Breed", placeholder: "Breed" },
  { key: "age", label: "Age", type: "number" },
  { key: "color", label: "Color", placeholder: "Color" },
  { key: "height_hands", label: "Height (hh)", type: "number", placeholder: "Height" },
  { key: "discipline", label: "Discipline", placeholder: "Discipline" },
  { key: "stall", label: "Stall / Location", placeholder: "Stall ID" },
  { key: "turnout_group", label: "Turnout group", placeholder: "Turnout group" },
  { key: "turnout_schedule", label: "Turnout schedule", kind: "select", opts: [
    { v: "day", l: "Day (out after morning feed)" }, { v: "night", l: "Night (out after evening feed)" }] },
  { key: "status", label: "Status", kind: "select", opts: ["active", "stall_rest", "rehab", "retired"] },
  { key: "feed_plan", label: "Feed notes", full: true, kind: "textarea", rows: 2 },
];

const currentBarn = () => activeBarn?.get?.() || null;
const listenForBarn = listener => subscribeAuthorityChanges?.(listener) || (() => {});

export default function Horses() {
  const { user } = useAuth();
  const active = useSyncExternalStore(listenForBarn, currentBarn);
  const barn = active || user?.barn_id || user?.primary_barn_id;
  return <HorseDirectory key={JSON.stringify([user?.id, barn, user?.role])} user={user} />;
}

function HorseDirectory({ user }) {

  const [params,setParams] = useSearchParams();
  const canEditTemplates = ["admin","barn_owner","barn_manager"].includes(user?.role);
  const [horses, setHorses] = useState([]);
  // The search is copied into the address (FF-09-R009 / FF-08-R009), so Back from a horse returns to the same
  // list. The box itself stays local state: an address update runs in a transition, which cannot drive a text input.
  const [q, setLocalQ] = useState(() => params.get("q") || "");
  const written = useRef(params.get("q") || "");
  useEffect(() => {  // a navigation (Back, a link) brings its own search; our own replace is already in the box
    const fromAddress = params.get("q") || "";
    if (fromAddress !== written.current) { written.current = fromAddress; setLocalQ(fromAddress); }
  }, [params]);
  const setQ = (value) => {
    setLocalQ(value);
    written.current = value;
    setParams((p) => { const n = new URLSearchParams(p); if (value) n.set("q", value); else n.delete("q"); return n; }, { replace: true });
  };
  const [addOpen, setAddOpen] = useState(false);
  const { usage, refresh: refreshUsage } = useSubscriptionUsage();
  // FD-2026-10-02-43: management and trainers name the owner as they add a
  // horse. The list is refused (403) for an owner, whose horse is their own.
  const [ownerOptions, setOwnerOptions] = useState([]);
  useEffect(() => {
    api.get("/horses/owner-options")
      .then((r) => setOwnerOptions(Array.isArray(r.data) ? r.data : []))
      .catch(() => setOwnerOptions([]));
  }, []);
  const turnoutCaps = useNewHorseTurnout();
  const addFields = newHorseFields(ownerOptions.length
    ? [ADD_FIELDS[0], { key: "owner_id", label: "Owner", kind: "select", required: true, opts: ownerOptions.map((o) => ({ v: o.id, l: o.label })) }, ...ADD_FIELDS.slice(1)]
    : ADD_FIELDS, turnoutCaps);

  const load = useCallback(() => api.get("/horses").then((r) => setHorses(r.data)), []);
  useEffect(() => { load(); }, [load]);
  // FF-46-R005: the request panel shows only where the server has temporary requests on.
  const temporaryRequests = useTemporaryRequestsAvailable(horses.length > 0);

  const filtered = horses.filter((h) =>
    [h.name, h.breed, h.discipline, h.stall].some((v) => (v || "").toLowerCase().includes(q.toLowerCase()))
  );

  return (
    <div data-testid="horses-page">
      {canEditTemplates && params.get("careDraft") === "visibility_template" && <VisibilityTemplateDrawer key={user?.id} onClose={()=>{const next=new URLSearchParams(params);next.delete("careDraft");setParams(next);}} />}
      <PageHeader
        eyebrow="Roster"
        title="Horses"
        subtitle="Every horse in the barn with at-a-glance health, discipline and stall details."
        action={
          <div className="flex items-center gap-3 flex-wrap">
            <UsageMeter usage={usage} kind="horses" variant="inline" />
            <button
              onClick={() => setAddOpen(true)}
              data-testid="horses-add-btn"
              className="btn-primary inline-flex items-center gap-2"
            >
              <Plus className="w-4 h-4" /> Add horse
            </button>
          </div>
        }
      />

      {temporaryRequests && <StaffTemporaryRequests horses={horses} />}

      {horses.length > 0 && (
        <Card hover={false} className="mb-6 !py-3 flex items-center gap-3 !border-equine-field">
          <Search strokeWidth={1.5} className="w-4 h-4 text-equine-inkMuted" />
          <input
            placeholder="Search by name, breed, discipline…"
            value={q} onChange={(e) => setQ(e.target.value)}
            data-testid="horse-search"
            className="flex-1 border-0 bg-transparent outline-none text-equine-ivory placeholder:text-equine-inkMuted px-0 py-1"
          />
        </Card>
      )}

      {horses.length === 0 ? (
        <Empty>
          <div className="font-display text-2xl text-equine-ivory mb-1">No horses yet</div>
          <div className="text-[13px] text-equine-inkMuted mb-4">Add your first horse — or use guided setup to bulk-import via CSV.</div>
          <button onClick={() => setAddOpen(true)} data-testid="horses-empty-add" className="btn-primary inline-flex items-center gap-2">
            <Plus className="w-4 h-4" /> Add first horse
          </button>
        </Empty>
      ) : (
        <div className="grid grid-cols-1 sm:grid-cols-2 lg:grid-cols-3 xl:grid-cols-4 gap-5">
          {filtered.map((h) => (
            <Link
              key={h.id} to={`/horses/${h.id}`}
              data-testid={`horse-card-${h.id}`}
              className="equine-card equine-card-hover overflow-hidden group block"
            >
              <div className="relative aspect-[4/3] overflow-hidden bg-equine-soft">
                {h.photo_url ? (
                  <img src={h.photo_url} alt={h.name} className="w-full h-full object-cover group-hover:scale-[1.03] transition-transform duration-700" />
                ) : (
                  <div className="w-full h-full flex items-center justify-center text-equine-inkMuted/30 font-display text-5xl">
                    {h.name?.[0]}
                  </div>
                )}
                <div className="absolute inset-0 bg-gradient-to-t from-equine-black via-equine-black/30 to-transparent" />
                <div className="absolute top-3 right-3 flex flex-col items-end gap-1">
                  <StatusPill surface="photo" tone={h.status === "active" ? "success" : h.status === "stall_rest" ? "critical" : "warning"}>
                    {(h.status || "active").replace('_', ' ')}
                  </StatusPill>
                  {/* Founder C66 (b): management only (other readers may not see owner fields). */}
                  {seesOwnerNeeded(user) && ownerNeeded(h) && (
                    <span data-testid={`horse-owner-needed-${h.id}`}><StatusPill surface="photo" tone="warning">owner needed</StatusPill></span>
                  )}
                </div>
                <div className="absolute bottom-3 left-4 right-4">
                  <div className="font-display text-2xl text-equine-ivory leading-none">{h.name}</div>
                  <div className="text-[12px] text-equine-ink mt-1.5">
                    {[h.breed, h.age ? `${h.age}yrs` : null, h.height_hands ? `${h.height_hands}hh` : null]
                      .filter(Boolean).join(" · ")}
                  </div>
                </div>
              </div>
              <div className="p-5">
                <div className="flex justify-between items-center text-[12.5px]">
                  <span className="label-eyebrow">{h.discipline || "—"}</span>
                  <span className="text-equine-inkMuted">{h.stall || "—"}</span>
                </div>
                <div className="mt-3 pt-3 hairline flex justify-between items-end">
                  <div>
                    <div className="label-eyebrow text-[10px]">Wellness</div>
                    <div className="font-display text-2xl text-equine-ivory">{h.wellness_score ?? "Not recorded"}</div>
                  </div>
                  <div className="text-right">
                    <div className="label-eyebrow text-[10px]">Turnout</div>
                    <div className="text-[13px] text-equine-silver">{h.turnout_group || "—"}</div>
                    {h.turnout_schedule && <div className="text-[11px] text-equine-silver" data-testid={`horse-turnout-schedule-${h.id}`}>
                      {h.turnout_schedule === "night" ? "Night turnout" : "Day turnout"}</div>}
                  </div>
                </div>
              </div>
            </Link>
          ))}
        </div>
      )}

      <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Add horse"
        eyebrow="Roster"
        fields={addFields}
        transform={(payload) => newHorsePayload(payload, turnoutCaps)}
        endpoint="/horses"
        submitLabel="Add horse"
        testidPrefix="horses-add"
        onCreated={async () => { await load(); await refreshUsage(); }}
        // Phase 15.F — render the soft-warn card meter at the TOP of the
        // add-horse sheet so the user sees plan context BEFORE filling the
        // form. Hidden by the meter itself for unlimited plans and
        // non-`barn:manage` users. CTA stays enabled regardless.
        renderTop={() => (
          usage ? (
            <div className="mb-2" data-testid="horses-add-usage-wrap">
              <UsageMeter usage={usage} kind="horses" variant="card" />
            </div>
          ) : null
        )}
      />
    </div>
  );
}
