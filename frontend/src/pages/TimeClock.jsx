import React, { useCallback, useEffect, useMemo, useState } from "react";
import { AlertTriangle, Clock3, Download, LogOut, Plus, RefreshCw } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDateTime as fmtDateTimeShared } from "../lib/api";
import { normalizeStaffDirectory, staffNameById, staffOptions } from "../lib/staffDirectory";
import { Card, Empty, PageHeader, StatusPill } from "../components/Primitives";
import QuickAddSheet from "../components/QuickAddSheet";
import PayrollRulesCard from "../components/PayrollRulesCard";

const fmtDateTime = (value) => fmtDateTimeShared(value, "Open"); // G1 A17: shared, date-only safe

// FF-22-R002: an open or unreadable entry has no hours, not zero hours.
// Mirrors backend/routes/backlog.py _entry_hours.
export const hoursFor = (data) => {
  const start = new Date(data.clock_in || "").getTime();
  if (!data.clock_out) return { hours: null, state: Number.isFinite(start) ? "open" : "invalid" };
  const end = new Date(data.clock_out || "").getTime();
  if (!Number.isFinite(start) || !Number.isFinite(end) || end <= start) return { hours: null, state: "invalid" };
  const raw = data.break_minutes;
  const breakMinutes = raw === null || raw === undefined || raw === "" ? 0 : Number(raw);
  const worked = (end - start) / 3600000 - breakMinutes / 60;
  if (!Number.isFinite(breakMinutes) || breakMinutes < 0 || worked < 0) return { hours: null, state: "invalid" };
  return { hours: worked, state: "complete" };
};

// The form shows local wall time; withZone turns it into an instant on save.
const localNow = () => {
  const now = new Date();
  return new Date(now.getTime() - now.getTimezoneOffset() * 60000).toISOString().slice(0, 16);
};

// A typed time without a zone is the person's local time; store the instant.
export const withZone = (value) => {
  if (!value || /(Z|[+-]\d{2}:?\d{2})$/.test(String(value).trim())) return value;
  const parsed = new Date(value);
  return Number.isFinite(parsed.getTime()) ? parsed.toISOString() : value;
};

const csvCell = (value) => `"${String(value ?? "").replace(/"/g, '""')}"`;

export default function TimeClock() {
  const [records, setRecords] = useState([]);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [addOpen, setAddOpen] = useState(false);
  const [savingId, setSavingId] = useState(null);
  const [exporting, setExporting] = useState(false);
  const [exportManifest, setExportManifest] = useState(null);
  const [staff, setStaff] = useState([]);

  const load = useCallback(async () => {
    setLoading(true);
    setError(null);
    try {
      const [r, staffRes] = await Promise.all([
        api.get("/feature-modules/time-clock"),
        api.get("/staff-portal/staff-directory"),
      ]);
      setRecords(r.data.records || []);
      setStaff(normalizeStaffDirectory(staffRes.data));
    } catch (err) {
      setError(err?.response?.data?.detail || "Could not load time clock.");
    } finally {
      setLoading(false);
    }
  }, []);

  useEffect(() => { load(); }, [load]);

  const addFields = useMemo(() => [
    { key: "staff_user_id", label: "Staff", kind: "select", required: true, opts: staffOptions(staff) },
    { key: "clock_in", label: "Clock in", required: true, placeholder: "YYYY-MM-DDTHH:MM:SS" },
    { key: "clock_out", label: "Clock out", placeholder: "YYYY-MM-DDTHH:MM:SS" },
    { key: "break_minutes", label: "Break minutes", type: "number", placeholder: "Minutes" },
    { key: "notes", label: "Notes", kind: "textarea", rows: 3, full: true },
  ], [staff]);

  const sorted = useMemo(() => [...records].sort((a, b) => String((b.data || {}).clock_in || "").localeCompare(String((a.data || {}).clock_in || ""))), [records]);
  const totals = useMemo(() => {
    const derived = records.map((record) => hoursFor(record.data || {}));
    return {
      open: derived.filter((d) => d.state === "open").length,
      review: derived.filter((d) => d.state === "invalid").length,
      hours: derived.reduce((sum, d) => sum + (d.hours ?? 0), 0),
    };
  }, [records]);

  const clockOut = async (record) => {
    setSavingId(record.id);
    try {
      await api.patch(`/feature-modules/time-clock/records/${record.id}`, { data: { clock_out: new Date().toISOString() } });
      toast.success("Clocked out");
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not clock out");
    } finally {
      setSavingId(null);
    }
  };

  const archiveRecord = async (record) => {
    try {
      await api.delete(`/feature-modules/time-clock/records/${record.id}`);
      toast.success("Archived");
      load();
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not archive time entry");
    }
  };

  const exportPayroll = async () => {
    setExporting(true);
    try {
      const r = await api.post("/staff-portal/payroll-export", {});
      const manifest = r.data;
      setExportManifest(manifest);
      const header = manifest.columns || ["staff_name", "clock_in", "clock_out", "break_minutes", "hours", "notes", "entry_id"];
      const rows = (manifest.rows || []).map((row) => header.map((column) => csvCell(row[column])).join(","));
      const csv = [header.join(","), ...rows].join("\n");
      const blob = new Blob([csv], { type: "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = manifest.filename || `equinesync-payroll-export-${new Date().toISOString().slice(0, 10)}.csv`;
      a.click();
      URL.revokeObjectURL(url);
      toast.success("Payroll export prepared");
    } catch (err) {
      toast.error(err?.response?.data?.detail || "Could not prepare payroll export");
    } finally {
      setExporting(false);
    }
  };

  return (
    <div data-testid="time-clock-page">
      <PageHeader
        eyebrow="Staff"
        title="Time Clock"
        subtitle="Track clock-ins, clock-outs, breaks, notes, and payroll-ready export rows."
        action={
          <div className="flex items-center gap-3">
            <button onClick={exportPayroll} disabled={!records.length || exporting} className="btn-secondary inline-flex items-center gap-2 disabled:opacity-50" data-testid="time-clock-export">
              <Download className="w-4 h-4" /> {exporting ? "Preparing" : "Export"}
            </button>
            <button onClick={load} className="btn-secondary inline-flex items-center gap-2" data-testid="time-clock-refresh">
              <RefreshCw className="w-4 h-4" /> Refresh
            </button>
            <button onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2" data-testid="time-clock-add">
              <Plus className="w-4 h-4" /> Add entry
            </button>
          </div>
        }
      />

      <div className="grid grid-cols-2 gap-4 mb-6">
        <div className="rounded-lg border border-equine-cloud bg-white/70 p-4">
          <div className="label-eyebrow-muted mb-2">Open entries</div>
          <div className="font-display text-4xl text-equine-ink leading-none">{totals.open}</div>
        </div>
        <div className="rounded-lg border border-equine-cloud bg-white/70 p-4">
          <div className="label-eyebrow-muted mb-2">Recorded hours (derived, not approved payroll)</div>
          <div className="font-display text-4xl text-equine-ink leading-none" data-testid="time-clock-hours">{totals.hours.toFixed(2)}</div>
          {totals.review > 0 && <div className="mt-2 text-[12px] text-equine-clay" data-testid="time-clock-review">{totals.review} {totals.review === 1 ? "entry has times" : "entries have times"} that need review; not counted.</div>}
        </div>
      </div>

      <PayrollRulesCard />

      {exportManifest && (
        <Card hover={false} className="mb-6" data-testid="time-clock-export-manifest">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <div>
              <div className="label-eyebrow-muted mb-1">Latest payroll export</div>
              <div className="font-display text-2xl text-equine-ink">{exportManifest.filename}</div>
              <div className="text-[12.5px] text-equine-inkMuted">
                {exportManifest.row_count} row(s) · {Number(exportManifest.total_hours || 0).toFixed(2)} total hours
              </div>
            </div>
            <StatusPill tone="success">{exportManifest.status.replace(/_/g, " ")}</StatusPill>
          </div>
        </Card>
      )}

      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkSoft text-[13px]">Loading time clock...</div></Card>
      ) : error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Time clock unavailable</div>
            <div className="text-[13px] text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      ) : records.length === 0 ? (
        <Empty>
          <Clock3 strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ivory mb-1">No time entries</div>
          <div className="text-[13px] text-equine-platinum/60 mb-4">Add a clock-in record to start payroll-ready tracking.</div>
          <button onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2" data-testid="time-clock-empty-add">
            <Plus className="w-4 h-4" /> Add first entry
          </button>
        </Empty>
      ) : (
        <Card hover={false} data-testid="time-clock-list">
          <div className="space-y-3">
            {sorted.map((record) => {
              const data = record.data || {};
              const open = !data.clock_out;
              return (
                <div key={record.id} className={`rounded-xl border border-equine-hairline bg-equine-soft/55 p-4 ${savingId === record.id ? "opacity-60" : ""}`} data-testid={`time-clock-row-${record.id}`}>
                  <div className="flex flex-col lg:flex-row lg:items-center gap-4">
                    <div className="flex-1 min-w-0">
                      <div className="font-display text-2xl text-equine-ink truncate">{data.staff_name}</div>
                      <div className="text-[12.5px] text-equine-inkMuted">{fmtDateTime(data.clock_in)} - {fmtDateTime(data.clock_out)}</div>
                      {data.notes && <div className="mt-2 text-[13px] text-equine-inkMuted">{data.notes}</div>}
                    </div>
                    {(() => { const d = hoursFor(data); return (
                      <StatusPill tone={d.state === "complete" ? "success" : d.state === "open" ? "warning" : "critical"} data-testid={`time-clock-state-${record.id}`}>
                        {d.state === "open" ? "clocked in" : d.state === "invalid" ? "times need review" : `${d.hours.toFixed(2)} hrs`}
                      </StatusPill>); })()}
                    {open && (
                      <button type="button" onClick={() => clockOut(record)} className="btn-primary text-[12px] py-2 px-4 inline-flex items-center gap-1">
                        <LogOut className="w-3.5 h-3.5" /> Clock out
                      </button>
                    )}
                    <button type="button" onClick={() => archiveRecord(record)} className="text-[12px] text-equine-clay hover:text-equine-ink px-2">Archive</button>
                  </div>
                </div>
              );
            })}
          </div>
        </Card>
      )}

      <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Add time entry"
        eyebrow="Staff"
        fields={addFields}
        endpoint="/feature-modules/time-clock/records"
        initialValues={{ clock_in: localNow(), break_minutes: 0 }}
        transform={(form) => ({ data: { ...form, clock_in: withZone(form.clock_in), clock_out: withZone(form.clock_out),
          staff_name: staffNameById(staff, form.staff_user_id) } })}
        submitLabel="Save entry"
        testidPrefix="time-clock-add"
        onCreated={load}
      />
    </div>
  );
}
