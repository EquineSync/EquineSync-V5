import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Plus, RefreshCw, Search, Wrench } from "lucide-react";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import { ADMIN_ROLES } from "../lib/permissions";
import useWorkspaceEditor from "../hooks/useWorkspaceEditor";
import CareEditorStatus from "../components/CareEditorStatus";
import { api, fmtDate } from "../lib/api";
import { Card, Empty, PageHeader, StatusPill } from "../components/Primitives";
import QuickAddSheet from "../components/QuickAddSheet";
import TackLoansCard from "../components/TackLoansCard";
import { ClientTackKeptHere } from "../components/OwnerTackCard";
import { Link } from "react-router-dom";
import { useMaintenanceCapabilities } from "../lib/maintenanceCapability";
// The server's reason when it is words; a structured detail is read for its message, never rendered whole.
const loadErrorText = (err) => { const detail = err?.response?.data?.detail;
  return typeof detail === "string" ? detail : typeof detail?.message === "string" ? detail.message : ""; };

const CATEGORIES = ["all", "tack", "equipment", "blanket", "vehicle", "tool"];
const CONDITIONS = ["excellent", "good", "repair", "retired"];
const CONDITION_TONE = {
  excellent: "success",
  good: "info",
  repair: "warning",
  retired: "critical",
};

// FF-25-R011: each line is said only while its feature is off here. A capability that cannot be read keeps
// its line, so the page never claims something is available that may not be.
const EQUIPMENT_UNAVAILABLE = [
  { feature: "setups", text: "Tack setups (the pieces a horse goes in for an activity) are not available yet." },
  { feature: "loans", text: "Loans, check-out and returns with a custodian are not available yet. \"Assigned to\" is a note, not custody." },
  { feature: "setups", text: "Sharing a setup with a rider or guardian is not available yet." },
  { feature: "comparison", text: "AI comparison of equipment photos is not available yet." },
];
const FEATURE_CAPABILITIES = {
  setups: ["/tack-setups/capabilities", (c) => c?.enabled === true],
  loans: ["/tack-loans/capabilities", (c) => c?.enabled === true],
  comparison: ["/ai/equipment-comparison/capabilities", (c) => c?.enabled === true && c?.configured === true],
};

function useAvailableFeatures() {
  const [available, setAvailable] = useState({});
  useEffect(() => {
    let live = true;
    Object.entries(FEATURE_CAPABILITIES).forEach(([feature, [url, isOn]]) => {
      api.get(url)
        .then((r) => { if (live && isOn(r?.data)) setAvailable((a) => ({ ...a, [feature]: true })); })
        .catch(() => {});  // unknown: the line stays
    });
    return () => { live = false; };
  }, []);
  return available;
}

const ADD_FIELDS = [
  { key: "name", label: "Item", required: true, placeholder: "Saddle or equipment name", full: true },
  { key: "category", label: "Category", kind: "select", opts: CATEGORIES.filter((c) => c !== "all") },
  { key: "assigned_to", label: "Assigned to", placeholder: "Horse name" },
  { key: "condition", label: "Condition", kind: "select", opts: CONDITIONS },
  { key: "location", label: "Location", placeholder: "Storage location" },
  { key: "serial_number", label: "Serial / tag", placeholder: "Serial or tag" },
  { key: "notes", label: "Notes", kind: "textarea", rows: 3, full: true },
];

export default function Equipment() {
  const { user } = useAuth();
  const canManage = [...ADMIN_ROLES, "trainer", "groom"].includes(user?.role);
  // FF-20: "Report a problem" on an item, only where maintenance is switched on.
  const maintenance = useMaintenanceCapabilities();
  const canReport = Boolean(maintenance?.enabled && maintenance?.can_report);
  const available = useAvailableFeatures();
  const unavailable = EQUIPMENT_UNAVAILABLE.filter((line) => !available[line.feature]);
  const [records, setRecords] = useState([]);
  // B7 (equipment_owner): who owns each item, as its own record says.
  const [ownerOnRecord, setOwnerOnRecord] = useState(false);
  // Items whose loan settings name a client the record does not carry: never shown as barn property.
  // null until read (or when the read fails): no owner is claimed for any item then.
  const [claims, setClaims] = useState(null);
  useEffect(() => {
    let live = true;
    api.get("/equipment-ownership/capabilities")
      .then((r) => {
        if (!live) return;
        const on = Boolean(r?.data?.enabled);
        setOwnerOnRecord(on);
        if (on) api.get("/equipment-ownership/unresolved")
          .then((u) => { if (live && Array.isArray(u?.data)) setClaims(Object.fromEntries(u.data.map((c) => [c.item_id, c.claimed_owner_name]))); })
          .catch(() => { if (live) setClaims(null); });
      })
      .catch(() => { if (live) setOwnerOnRecord(false); });
    return () => { live = false; };
  }, []);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [addOpen, setAddOpen] = useState(false);
  const [category, setCategory] = useState("all");
  const [query, setQuery] = useState("");
  const [actionForm,setActionForm] = useState({target_id:"",data:{}});
  // The item last acted on. Its refusal is said on its own card too: the notice at the top of the page can be out of
  // sight from the item. Kept here, because the cards are gone while the list reloads after a refusal.
  const [actedOn, setActedOn] = useState(null);
  // Bumped when this list is read again, so the Loans card below is read again too: an item added, archived or
  // borrowed since the page opened changes what can be lent.
  const [loansRead, setLoansRead] = useState(0);
  // A released action, accepted reviewed values and a restored draft with nothing held each read the version, then
  // the rows, again. Only the newest load sets the rows, and only the newest version read sets the base
  // (useWorkspaceEditor), so an older answer arriving last can't undo a newer one. A completed action reads
  // the version before this load too (useWorkspaceEditor), so the base is never newer than the rows shown.
  const loadRef = useRef(null);
  const loadSeq = useRef(0);
  const actionEditor = useWorkspaceEditor({adapter:"workspace_module",subjectId:"equipment",onRejected:()=>loadRef.current?.(),onReviewAccepted:()=>loadRef.current?.(),onRestore:(saved)=>saved?.pendingCreate?undefined:loadRef.current?.(),form:actionForm,setForm:setActionForm,emptyForm:{target_id:"",data:{}},label:"Record action",enabled:canManage,onSuccess:async()=>{await load();}});
  const {capture, requestConfig} = actionEditor;
  const actionRef = useRef(actionEditor); actionRef.current = actionEditor;
  const savingId = actionEditor.busy ? "pending" : null;

  const load = useCallback(async () => {
    const seq = ++loadSeq.current;
    const page = capture();
    const current = () => page() && seq === loadSeq.current;
    setLoading(true);
    setError(null);
    try {
      // Row actions are checked against the version of the list shown: an item added (or changed) elsewhere on
      // this page must not leave them refused as "the module changed" (found on staging, 31 Oct). The version is
      // read before the list, so a change between the two reads is refused, never overwritten.
      await actionRef.current.refreshSource?.();
      const r = await api.get("/feature-modules/equipment", requestConfig);
      if(current()) setRecords(r.data.records || []);
    } catch (err) {
      if(current()) setError(loadErrorText(err) || "Could not load equipment.");
    } finally {
      if(current()) { setLoading(false); if(seq > 1) setLoansRead(seq); }  // the card makes its own first reading
    }
  }, [capture, requestConfig]);

  loadRef.current = load;
  useEffect(() => { load(); }, [load]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return records.filter((record) => {
      const data = record.data || {};
      const matchesCategory = category === "all" || data.category === category;
      const haystack = [data.name, data.assigned_to, data.location, data.serial_number, data.notes]
        .filter(Boolean).join(" ").toLowerCase();
      return matchesCategory && (!q || haystack.includes(q));
    }).sort((a, b) => String((a.data || {}).name || "").localeCompare(String((b.data || {}).name || "")));
  }, [records, category, query]);

  // FF-25-R002: an item with no recorded condition is not "good".
  const stats = useMemo(() => Object.fromEntries(CONDITIONS.map((condition) => [
    condition,
    records.filter((record) => (record.data || {}).condition === condition).length,
  ])), [records]);
  const unrecorded = records.filter((record) => !CONDITIONS.includes((record.data || {}).condition)).length;

  const setCondition = async (record, condition) => {
    setActedOn(record.id);
    try {
      const response = await actionEditor.execute("update",{target_id:record.id,data:{condition}});
      if(!response)return;
      toast.success("Condition updated");
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not update condition");
    }
  };

  const archiveRecord = async (record) => {
    setActedOn(record.id);
    try {
      const response = await actionEditor.execute("archive",{target_id:record.id,data:{}});
      if(!response)return;
      toast.success("Archived");
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not archive item");
    }
  };

  return (
    <div data-testid="equipment-page">
      {canManage && <CareEditorStatus editor={actionEditor} />}
      <PageHeader
        eyebrow="Operations"
        title="Equipment & Tack"
        subtitle="Track tack, blankets, tools, vehicles, assignments, locations, condition, and repair needs."
        action={
          <div className="flex items-center gap-3">
            <button onClick={load} className="btn-secondary inline-flex items-center gap-2" data-testid="equipment-refresh">
              <RefreshCw className="w-4 h-4" /> Refresh
            </button>
            <button disabled={!canManage || actionEditor.locked} onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2" data-testid="equipment-add">
              <Plus className="w-4 h-4" /> Add item
            </button>
          </div>
        }
      />

      {/* The counts come from the list, so they show only once a read has succeeded: while one runs, or after one
          fails, they would read 0 or stay from an older read. */}
      {!error && !loading && (<>
      <div className="grid grid-cols-2 lg:grid-cols-4 gap-4 mb-6" data-testid="equipment-condition-summary">
        {CONDITIONS.map((condition) => (
          <Card key={condition} hover={false} className="p-4">
            <div className="label-eyebrow-muted mb-2 capitalize">{condition}</div>
            <div className="flex items-end justify-between gap-3">
              <div className="font-display text-4xl text-equine-ink leading-none">{stats[condition]}</div>
              <StatusPill tone={CONDITION_TONE[condition]}>{condition}</StatusPill>
            </div>
          </Card>
        ))}
      </div>
      {unrecorded > 0 && (
        <p className="-mt-3 mb-6 text-[12.5px] text-equine-inkMuted" data-testid="equipment-condition-unrecorded">
          {unrecorded} {unrecorded === 1 ? "item has" : "items have"} no condition recorded.
        </p>
      )}
      </>)}

      <TackLoansCard reloadKey={loansRead} />
      <ClientTackKeptHere />
      <Card hover={false} className="mb-6 p-4">
        <div className="flex flex-col lg:flex-row gap-3 lg:items-center">
          <div className="relative flex-1">
            <Search className="w-4 h-4 text-equine-inkMuted absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search item, assignment, location, tag…"
              aria-label="Search equipment"
              className="w-full bg-equine-soft border border-equine-hairline rounded-xl pl-9 pr-3 py-2.5 text-equine-ink placeholder:text-equine-inkMuted outline-none focus:border-equine-lilac"
              data-testid="equipment-search"
            />
          </div>
          <div className="flex gap-2 overflow-x-auto scrollbar-luxe pb-1 lg:pb-0">
            {CATEGORIES.map((c) => (
              <button
                key={c}
                type="button"
                onClick={() => setCategory(c)}
                className={`px-3 py-2 rounded-full text-[12px] border whitespace-nowrap ${
                  category === c
                    ? "bg-equine-navy text-white border-equine-navy"
                    : "bg-equine-soft text-equine-inkMuted border-equine-hairline hover:text-equine-ink"
                }`}
                data-testid={`equipment-filter-${c}`}
              >
                {c}
              </button>
            ))}
          </div>
        </div>
      </Card>

      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-[13px]">Loading equipment…</div></Card>
      ) : error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Equipment unavailable</div>
            <div className="text-[13px] text-equine-inkMuted">{error}</div>
            {/* The items and their actions are not shown, so none is offered against a list that was not read. Add item
                and the lending card write on their own and are not affected. The note names actions, so it is said
                only to people who have them. */}
            {canManage && <div className="text-[13px] text-equine-inkMuted mt-1" data-testid="equipment-load-error">The items, and the actions on them, are hidden until the list loads. Use Refresh to try again.</div>}
          </div>
        </Card>
      ) : records.length === 0 ? (
        <Empty>
          <Wrench strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ivory mb-1">No tack or equipment tracked</div>
          <div className="text-[13px] text-equine-inkMuted mb-4">Add saddles, blankets, vehicles, tools, or repair items.</div>
          <button disabled={!canManage || actionEditor.locked} onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2" data-testid="equipment-empty-add">
            <Plus className="w-4 h-4" /> Add first item
          </button>
        </Empty>
      ) : filtered.length === 0 ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-[13px]">No items match this search.</div></Card>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-2 xl:grid-cols-3 gap-5">
          {filtered.map((record) => {
            const data = record.data || {};
            const condition = CONDITIONS.includes(data.condition) ? data.condition : null;
            return (
              <Card key={record.id} hover={false} className={savingId === record.id ? "opacity-60" : ""} data-testid={`equipment-card-${record.id}`}>
                <div className="flex items-start justify-between gap-3 mb-4">
                  <div className="min-w-0">
                    <div className="font-display text-2xl text-equine-ink truncate">{data.name}</div>
                    <div className="text-[12.5px] text-equine-inkMuted capitalize">{data.category || "equipment"}</div>
                  </div>
                  <StatusPill tone={condition ? CONDITION_TONE[condition] : "neutral"} data-testid={`equipment-condition-${record.id}`}>{condition || "condition not recorded"}</StatusPill>
                </div>
                <div className="grid grid-cols-2 gap-3 text-[13px]">
                  <Field label="Assigned" value={data.assigned_to || "Unassigned"} />
                  <Field label="Location" value={data.location || "—"} />
                  <Field label="Serial / tag" value={data.serial_number || "—"} />
                  <Field label="Updated" value={fmtDate(record.updated_at)} />
                  {ownerOnRecord && (
                    <Field label="Owner" value={claims === null ? "Owner unknown"
                      : claims[record.id] ? `Claimed by ${claims[record.id]}; not recorded on the item`
                      : record.ownership?.kind === "client" ? `Owned by ${record.ownership?.owner?.name || "a client"}` : "Barn property"} />
                  )}
                </div>
                {data.notes && <div className="mt-4 text-[13px] text-equine-inkMuted leading-relaxed">{data.notes}</div>}
                {canReport && (
                  <Link to={`/maintenance?kind=equipment_item&target=${encodeURIComponent(record.id)}&label=${encodeURIComponent(data.name || "")}`}
                    state={{ from: "/equipment" }} className="mt-3 inline-block text-[12.5px] underline" data-testid={`equipment-report-${record.id}`}>
                    Report a problem
                  </Link>
                )}
                {canManage && actedOn === record.id && actionEditor.error && (
                  <p className="mt-4 text-[13px] text-equine-clay break-words" data-testid={`equipment-refused-${record.id}`}>{actionEditor.error}</p>
                )}
                <div className="hairline mt-4 pt-3 flex flex-wrap items-center gap-2">
                  {/* Condition buttons only for people who can change it; the current one reads as selected (as the
                      category chips do) instead of a faded disabled button, which measured 1.57:1. */}
                  {canManage && CONDITIONS.map((next) => (
                    <button
                      key={next}
                      type="button"
                      aria-pressed={next === condition}
                      disabled={actionEditor.disabled || next === condition}
                      onClick={() => setCondition(record, next)}
                      className={`text-[11.5px] px-2.5 py-1.5 rounded-full border disabled:pointer-events-none ${
                        next === condition
                          ? "bg-equine-navy text-white border-equine-navy"
                          : "border-equine-hairline bg-equine-soft text-equine-inkMuted hover:text-equine-ink disabled:opacity-35"
                      }`}
                    >
                      {next}
                    </button>
                  ))}
                  <button type="button" disabled={!canManage || actionEditor.disabled} onClick={() => archiveRecord(record)} className="ml-auto text-[12px] text-equine-clay hover:text-equine-ink">
                    Archive
                  </button>
                </div>
              </Card>
            );
          })}
        </div>
      )}

      <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Add equipment or tack"
        eyebrow="Operations"
        fields={ADD_FIELDS}
        endpoint="/feature-modules/equipment/records"
        initialValues={{ category: "tack" }}
        transform={(form) => ({ data: form })}
        submitLabel="Save item"
        testidPrefix="equipment-add"
        onCreated={load}
      />
      {/* FF-25-R011: what this page cannot do yet, said rather than hidden, and only while it is true. */}
      {unavailable.length > 0 && (
        <section aria-label="Not available yet" className="mt-8 text-[12.5px] text-equine-inkMuted" data-testid="equipment-unavailable">
          <div className="label-eyebrow-muted mb-1">Not available yet</div>
          <ul className="list-disc ml-5">
            {unavailable.map((line) => <li key={line.text}>{line.text}</li>)}
          </ul>
        </section>
      )}
    </div>
  );
}

const Field = ({ label, value }) => (
  <div>
    <div className="label-eyebrow-muted mb-1">{label}</div>
    <div className="text-equine-ink break-words">{value}</div>
  </div>
);
