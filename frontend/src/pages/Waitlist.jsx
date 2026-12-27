import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, ArrowRight, ClipboardList, Plus, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { activeBarn, api, fmtDate } from "../lib/api";
import { Card, Empty, PageHeader, StatusPill } from "../components/Primitives";
import QuickAddSheet from "../components/QuickAddSheet";
import { useAuth } from "../context/AuthContext";
import { canManageWaitlist, canReadWaitlist } from "../lib/operationalResources";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

const STATUSES = ["new", "contacted", "offered", "scheduled", "closed"];
const MOVE_TO = { contacted: "Contacted", offered: "Offered", scheduled: "Scheduled", closed: "Closed" };
const PRIORITY_TONE = { high: "urgent", normal: "info", low: "neutral" };

const ADD_FIELDS = [
  { key: "client_name", label: "Client", required: true, placeholder: "Client name", full: true },
  { key: "horse_name", label: "Horse", placeholder: "Horse name" },
  { key: "service_type", label: "Service", kind: "select", opts: ["board", "training", "lesson", "rehab"] },
  { key: "priority", label: "Priority", kind: "select", opts: ["low", "normal", "high"] },
  { key: "status", label: "Status", kind: "select", opts: STATUSES },
  { key: "target_date", label: "Target date", type: "date" },
  { key: "notes", label: "Notes", kind: "textarea", rows: 3, full: true },
];

export default function Waitlist() {
  const { user } = useAuth() || {};
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || null;
  const delegated = Array.isArray(user?.delegated_capabilities) ? [...user.delegated_capabilities].sort() : [];
  return <WaitlistWorkspace key={JSON.stringify([user?.id, barn, user?.role, user?.platform_role, user?.disabled, user?.status, user?.account_status, delegated])} />;
}

function WaitlistWorkspace() {
  const [records, setRecords] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [addOpen, setAddOpen] = useState(false);
  const [savingId, setSavingId] = useState(null);

  const requestEpoch = useRef(0);
  const mutations = useRef(new Set());
  const scope = useOperationalContext(() => {
    requestEpoch.current += 1; mutations.current.clear();
    setRecords([]); setAddOpen(false); setSavingId(null); setLoading(false);
  });
  const { capture, requestConfig, lock, locked } = scope;
  const permitted = !locked && Boolean(scope.barnId) && canReadWaitlist(scope.user);
  const canManage = permitted && canManageWaitlist(scope.user);
  const load = useCallback(async () => {
    if (!permitted) { setLoading(false); return; }
    const current = capture(); const epoch = ++requestEpoch.current;
    if (!current()) return;
    const accepts = () => current() && epoch === requestEpoch.current;
    setLoading(true); setError(null); setRecords([]);
    try {
      const r = await api.get("/feature-modules/waitlist", requestConfig);
      if (accepts()) setRecords(r.data.records || []);
    } catch (err) {
      if (!accepts()) return;
      if ([401, 403, 404].includes(err?.response?.status)) lock();
      else setError(err?.response?.data?.detail || "Could not load waitlist.");
    } finally {
      if (accepts()) setLoading(false);
    }
  }, [permitted, capture, requestConfig, lock]);

  useEffect(() => { load(); }, [load]);
  useEffect(() => { if (!canManage) setAddOpen(false); }, [canManage]);

  const grouped = useMemo(() => {
    const out = Object.fromEntries(STATUSES.map((status) => [status, []]));
    records.forEach((record) => {
      const status = (record.data || {}).status || "new";
      (out[status] || out.new).push(record);
    });
    Object.values(out).forEach((rows) => rows.sort((a, b) => {
      const priority = { high: 0, normal: 1, low: 2 };
      const ap = priority[(a.data || {}).priority || "normal"] ?? 1;
      const bp = priority[(b.data || {}).priority || "normal"] ?? 1;
      if (ap !== bp) return ap - bp;
      return String((a.data || {}).target_date || "").localeCompare(String((b.data || {}).target_date || ""));
    }));
    return out;
  }, [records]);

  const changeRecord = async (record, status = null) => {
    if (!canManage || mutations.current.has(record.id)) return;
    const current = capture(); if (!current()) return;
    mutations.current.add(record.id); setSavingId(record.id);
    try {
      if (status) await api.patch(`/feature-modules/waitlist/records/${record.id}`, { data: { status } }, requestConfig);
      else await api.delete(`/feature-modules/waitlist/records/${record.id}`, requestConfig);
      if (!current()) return;
      toast.success(status ? "Waitlist updated" : "Archived");
      load();
    } catch (err) {
      if (!current()) return;
      if ([401, 403, 404].includes(err?.response?.status)) lock();
      else toast.error(err?.response?.data?.detail || "Could not update this prospect.");
    } finally {
      if (current()) { mutations.current.delete(record.id); setSavingId(null); }
    }
  };

  if (!permitted) return <div data-testid="waitlist-access-changed" role="status">Current waitlist access is unavailable. Reopen it from an authorized workspace. Any saved private draft remains held.</div>;

  return (
    <div data-testid="waitlist-page">
      <PageHeader
        eyebrow="Operations"
        title="Waitlist"
        subtitle="Track board, training, lesson, and rehab prospects from first inquiry to scheduled move-in."
        action={
          <div className="flex items-center gap-3">
            <button onClick={load} className="btn-secondary inline-flex items-center gap-2" data-testid="waitlist-refresh">
              <RefreshCw className="w-4 h-4" /> Refresh
            </button>
            {canManage && <button onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2 min-h-[44px]" data-testid="waitlist-add">
              <Plus className="w-4 h-4" /> Add Prospect
            </button>}
          </div>
        }
      />

      {!canManage && <p role="status" className="text-sm text-equine-inkMuted mb-4">You have view-only access to this waitlist.</p>}

      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-sm">Loading waitlist…</div></Card>
      ) : error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Waitlist unavailable</div>
            <div className="text-sm text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      ) : records.length === 0 ? (
        <Empty>
          <ClipboardList strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ivory mb-1">No prospects waiting</div>
          {canManage && <>
            <div className="text-sm text-equine-inkMuted mb-4">Add the first inquiry and keep the pipeline visible.</div>
            <button onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2 min-h-[44px]" data-testid="waitlist-empty-add">
              <Plus className="w-4 h-4" /> Add First Prospect
            </button>
          </>}
        </Empty>
      ) : (
        <div className="grid grid-cols-1 lg:grid-cols-5 gap-4">
          {STATUSES.map((status, index) => (
            <Card key={status} hover={false} className="p-4 min-h-[280px]" data-testid={`waitlist-column-${status}`}>
              <div className="flex items-center justify-between mb-3">
                <div className="label-eyebrow capitalize">{status}</div>
                <StatusPill tone="neutral">{grouped[status].length}</StatusPill>
              </div>
              <div className="space-y-3">
                {grouped[status].map((record) => {
                  const data = record.data || {};
                  const nextStatus = STATUSES[Math.min(index + 1, STATUSES.length - 1)];
                  return (
                    <div key={record.id} className={`rounded-xl border border-equine-hairline bg-equine-soft/55 p-4 ${savingId === record.id ? "opacity-60" : ""}`} data-testid={`waitlist-card-${record.id}`}>
                      <div className="flex items-start justify-between gap-2 mb-2">
                        <div className="min-w-0">
                          <div className="font-display text-xl leading-none text-equine-ink truncate">{data.client_name}</div>
                          <div className="text-sm text-equine-inkMuted mt-1 truncate">{data.horse_name || "Horse TBD"}</div>
                        </div>
                        <StatusPill tone={data.priority === "high" && status === "closed" ? "critical" : PRIORITY_TONE[data.priority] || "info"}>{data.priority || "normal"}</StatusPill>
                      </div>
                      <div className="text-sm text-equine-inkMuted space-y-1">
                        <div>{(data.service_type || "board").replace(/_/g, " ")}</div>
                        <div>Target {fmtDate(data.target_date)}</div>
                      </div>
                      {data.notes && <div className="mt-3 text-sm text-equine-ink leading-relaxed">{data.notes}</div>}
                      {canManage && <div className="hairline mt-3 pt-3 flex items-center justify-between gap-2">
                        {status !== "closed" ? (
                          <button
                            type="button"
                            onClick={() => changeRecord(record, nextStatus)}
                            className="text-sm text-equine-navy underline inline-flex items-center gap-1 min-h-[44px]"
                            data-testid={`waitlist-advance-${record.id}`}
                          >
                            Move to {MOVE_TO[nextStatus]} <ArrowRight className="w-3 h-3" />
                          </button>
                        ) : <span className="text-sm text-equine-inkMuted">Completed pipeline</span>}
                        <button
                          type="button"
                          onClick={() => changeRecord(record)}
                          className="text-sm text-equine-clay hover:text-equine-ink min-h-[44px]"
                          data-testid={`waitlist-archive-${record.id}`}
                        >
                          Archive
                        </button>
                      </div>}
                    </div>
                  );
                })}
              </div>
            </Card>
          ))}
        </div>
      )}

      {canManage && <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Add Waitlist Prospect"
        eyebrow="Operations"
        fields={ADD_FIELDS}
        endpoint="/feature-modules/waitlist/records"
        initialValues={{ priority: "normal", status: "new", service_type: "board" }}
        transform={(form) => ({ data: form })}
        submitLabel="Save Prospect"
        testidPrefix="waitlist-add"
        onCreated={load}
      />}
    </div>
  );
}
