import React, { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { AlertTriangle, Download, ExternalLink, Plus, Receipt, RefreshCw, Search } from "lucide-react";
import { toast } from "sonner";
import { activeBarn, api, fmtDate } from "../lib/api";
import { Card, Empty, PageHeader, StatusPill } from "../components/Primitives";
import QuickAddSheet from "../components/QuickAddSheet";
import ExpenseCorrectionSheet from "../components/ExpenseCorrectionSheet";
import ExpenseArchiveSheet from "../components/ExpenseArchiveSheet";
import { useAuth } from "../context/AuthContext";
import { isMinorAccount } from "../lib/billingAccess";
import { ROLE_GROUPS } from "../lib/permissions";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { csvCell } from "../lib/csv";

const CATEGORIES = ["all", "feed", "bedding", "labor", "vet", "farrier", "maintenance", "show", "other"];
const ADD_FIELDS = [
  { key: "vendor", label: "Vendor", required: true, placeholder: "Vendor name", full: true },
  { key: "category", label: "Category", kind: "select", opts: CATEGORIES.filter((c) => c !== "all") },
  { key: "amount", label: "Amount", type: "number", required: true },
  { key: "spent_at", label: "Date", type: "date" },
  { key: "receipt_url", label: "Receipt URL", placeholder: "https://…" },
  { key: "notes", label: "Notes", kind: "textarea", rows: 3, full: true },
];

const expenseMoney = (cents, currency) => {
  if (!Number.isSafeInteger(cents) || !/^[A-Z]{3}$/.test(currency || "")) return "Unavailable";
  try { return new Intl.NumberFormat("en-US", { style: "currency", currency }).format(cents / 100); }
  catch { return "Unavailable"; }
};
// FF-36-R005: an expense that already carries correction state keeps its rules (and its Correct control) with the switch off.
const carriesCorrectionState = (record) => ["original", "corrections", "review_status"].some((key) => key in (record || {}));

export default function Expenses() {
  const { user } = useAuth() || {};
  const barn = activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || null;
  return <ScopedExpenses key={JSON.stringify([user?.id, barn, user?.role, user?.platform_role, user?.minor_status])} />;
}

function ScopedExpenses() {
  const [records, setRecords] = useState([]);
  const [expenseReport, setExpenseReport] = useState(null);
  const [loading, setLoading] = useState(true);
  const [error, setError] = useState(null);
  const [addOpen, setAddOpen] = useState(false);
  const [category, setCategory] = useState("all");
  const [query, setQuery] = useState("");
  const [exportingQuickBooks, setExportingQuickBooks] = useState(false);
  const [quickBooksManifest, setQuickBooksManifest] = useState(null);
  const [previewEnabled, setPreviewEnabled] = useState(false);
  const [mappingPreview, setMappingPreview] = useState(null);
  const [mappingRefreshRequired, setMappingRefreshRequired] = useState(false);
  const [correctionsEnabled, setCorrectionsEnabled] = useState(false);
  const [archiving, setArchiving] = useState(null);
  // Where focus goes when the Archive sheet closes: the row's own button, or Refresh once a reload has replaced the row.
  const archiveOpener = useRef(null);
  const refreshButton = useRef(null);
  const [correcting, setCorrecting] = useState(null);
  const correctionOpener = useRef(null);

  const request = useRef(0);
  const exporting = useRef(false);
  const { user, barnId, requestConfig, capture, locked } = useOperationalContext(() => {
    setMappingPreview(null); setPreviewEnabled(false); setMappingRefreshRequired(false);
    setRecords([]); setExpenseReport(null); setQuickBooksManifest(null); setAddOpen(false); setLoading(false);
    setCorrectionsEnabled(false); setCorrecting(null); setArchiving(null);
  });
  const permitted = Boolean(user?.id && barnId && !isMinorAccount(user) && ROLE_GROUPS.financial.includes(user?.role));
  const load = useCallback(async () => {
    if (!permitted || locked) return;
    const current = capture(); const sequence = ++request.current;
    const accepts = () => current() && sequence === request.current;
    setMappingPreview(null); setPreviewEnabled(false); setMappingRefreshRequired(false);
    setRecords([]); setExpenseReport(null); setQuickBooksManifest(null); setCorrectionsEnabled(false); setCorrecting(null);
    setArchiving(null);
    setLoading(true);
    setError(null);
    try {
      const moduleRes = await api.get("/feature-modules/expenses", requestConfig);
      if (!accepts()) return;
      setRecords(moduleRes.data.records || []);
      setExpenseReport(moduleRes.data.expense_report || null);
      setPreviewEnabled(moduleRes.data.export_preview_enabled === true);
      setCorrectionsEnabled(moduleRes.data.corrections_enabled === true);
    } catch {
      if (accepts()) setError("Could not load current expenses.");
    } finally {
      if (accepts()) setLoading(false);
    }
  }, [permitted, locked, capture, requestConfig]);

  useEffect(() => { load(); }, [load]);

  const filtered = useMemo(() => {
    const q = query.trim().toLowerCase();
    return records.filter((record) => {
      const data = record.data || {};
      const matchesCategory = category === "all" || data.category === category;
      const haystack = [data.vendor, data.category, data.notes].filter(Boolean).join(" ").toLowerCase();
      return matchesCategory && (!q || haystack.includes(q));
    }).sort((a, b) => String((b.data || {}).spent_at || "").localeCompare(String((a.data || {}).spent_at || "")));
  }, [records, category, query]);

  const totals = useMemo(() => {
    const rows = expenseReport?.expense_rows;
    const groups = expenseReport?.groups;
    const valid = expenseReport?.status === "ready" && Array.isArray(rows) && Array.isArray(groups) && groups.length > 0
      && groups.every(group => Number.isSafeInteger(group.expense_amount_cents) && /^[A-Z]{3}$/.test(group.currency || ""));
    const byCategory = Object.create(null);
    if (valid) {
      for (const row of rows) {
        if (row.collection_hold || !Number.isSafeInteger(row.amount_cents) || !/^[A-Z]{3}$/.test(row.currency || "")) return { valid: false, groups: [], byCategory: {} };
        const category = row.category || "other";
        byCategory[category] ||= {};
        byCategory[category][row.currency] = (byCategory[category][row.currency] || 0) + row.amount_cents;
        if (!Number.isSafeInteger(byCategory[category][row.currency])) return { valid: false, groups: [], byCategory: {} };
      }
    }
    return { valid, groups: valid ? groups : [], byCategory };
  }, [expenseReport]);
  const expensePositions = useMemo(() => new Map((Array.isArray(expenseReport?.expense_rows) ? expenseReport.expense_rows : []).filter(row => row && typeof row === "object").map(row => [row.id, row])), [expenseReport]);

  const isMappingPreview = (data) => Boolean(data?.mapping_version &&
    Array.isArray(data.mapping_preview) && Array.isArray(data.unmapped_items));

  const exportQuickBooks = async () => {
    if (!permitted || locked || loading || error || mappingRefreshRequired || exporting.current) return;
    const current = capture(); exporting.current = true;
    const sequence = request.current;
    const needsPreview = previewEnabled && !mappingPreview;
    setQuickBooksManifest(null); setExportingQuickBooks(true);
    try {
      if (needsPreview) {
        const { data } = await api.get("/integrations/quickbooks/export/preview", requestConfig);
        if (!current() || sequence !== request.current) return;
        if (!isMappingPreview(data)) {
          throw new Error("Incomplete accounting mapping preview");
        }
        setMappingPreview(data);
        return;
      }
      const r = await api.post("/integrations/quickbooks/export", {
        include_expenses: true,
        include_invoices: true,
        reviewed_mapping: mappingPreview,
      }, requestConfig);
      if (!current()) return;
      const manifest = r.data;
      setMappingPreview(null);
      setQuickBooksManifest(manifest);
      const columns = manifest.columns || [];
      const rows = (manifest.rows || []).map((row) => columns.map((column) => {
        const value = column === "transaction_id" ? row.transaction_id_text ?? row[column] : row[column];
        return csvCell(value);
      }).join(","));
      const csv = [columns.join(","), ...rows].join("\n");
      const blob = new Blob([csv], { type: manifest.content_type || "text/csv;charset=utf-8" });
      const url = URL.createObjectURL(blob);
      const a = document.createElement("a");
      a.href = url;
      a.download = manifest.filename || `equinesync-quickbooks-export-${new Date().toISOString().slice(0, 10)}.csv`;
      a.click();
      URL.revokeObjectURL(url);
      toast.success("CSV export prepared for download");
    } catch (error) {
      if (!current() || sequence !== request.current) return;
      const detail = error.response?.data?.detail;
      const unavailableStatus = needsPreview ? 404 : 409;
      if (error.response?.status === unavailableStatus && detail?.code === "accounting_mapping_unavailable") {
        setMappingPreview(null);
        setMappingRefreshRequired(true);
        return;
      }
      if (error.response?.status === 409 && detail?.code === "accounting_mapping_changed" &&
          isMappingPreview(detail.preview)) {
        setPreviewEnabled(true);
        setMappingPreview(detail.preview);
        toast.error("Accounting mappings changed. Review them before exporting.");
        return;
      }
      toast.error(needsPreview ? "Could not load accounting mappings." : "Could not prepare CSV export");
    } finally {
      if (current()) { exporting.current = false; setExportingQuickBooks(false); }
    }
  };

  const reviewRecord = async (record) => {
    if (!permitted || locked) return;
    const current = capture();
    try {
      await api.post(`/feature-modules/expenses/records/${record.id}/review`, { seen_updated_at: record.updated_at }, requestConfig);
      if (!current()) return;
      toast.success("Marked reviewed");
      load();
    } catch {
      if (current()) toast.error("Could not mark this expense reviewed. It may have changed: refresh and review the current version.");
    }
  };

  // Errors reach the sheet, which keeps the typed correction and says what happened.
  const correctRecord = async (record, payload) => {
    if (!permitted || locked) return;
    const current = capture();
    await api.patch(`/feature-modules/expenses/records/${record.id}`, payload, requestConfig);
    if (!current()) return;
    setCorrecting(null);
    toast.success("Correction saved");
    load();
  };

  const archiveRecord = async (record) => {
    if (!permitted || locked) return;
    const current = capture();
    try {
      await api.delete(`/feature-modules/expenses/records/${record.id}`, requestConfig);
      if (!current()) return;
      toast.success("Archived");
      load();
    } catch {
      if (current()) toast.error("Could not archive expense");
    }
  };

  // FF-36-R005 slice D (switch on): the Archive sheet sends the optional reason and the version it showed, so an
  // expense someone has changed since is refused, not archived; its errors stay on the sheet.
  const archiveWithReason = async (record, reason) => {
    const current = capture();
    await api.delete(`/feature-modules/expenses/records/${record.id}`,
      { ...requestConfig, data: { seen_updated_at: record.updated_at, ...(reason ? { reason } : {}) } });
    if (!current()) return;
    setArchiving(null);
    toast.success("Archived");
    load();
  };

  if (!permitted || locked) return <div data-testid="expenses-page"><PageHeader title="Expenses" /><Card hover={false}>Expenses are unavailable in this account or facility context.</Card></div>;

  return (
    <div data-testid="expenses-page">
      <PageHeader
        eyebrow="Financial"
        title="Expenses"
        subtitle="Track feed, bedding, labor, vet, farrier, maintenance, and show expenses. Expense totals stay separate from invoices; no profit or loss is calculated."
        action={
          <div className="flex items-center gap-3">
            <button ref={refreshButton} onClick={load} className="btn-secondary inline-flex items-center gap-2" data-testid="expenses-refresh">
              <RefreshCw className="w-4 h-4" /> Refresh
            </button>
            <button onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2" data-testid="expenses-add">
              <Plus className="w-4 h-4" /> Add Expense
            </button>
          </div>
        }
      />

      <div className="grid grid-cols-1 lg:grid-cols-3 gap-5 mb-6">
        <Card hover={false}>
          <div className="label-eyebrow">Total Expenses</div>
          <div className="font-display text-4xl mt-2 text-equine-ink">{loading || error || !totals.valid ? (expenseReport?.status === "review_required" ? "Needs review" : "Unavailable") : totals.groups.map(group => <div key={group.currency}>{group.currency} {expenseMoney(group.expense_amount_cents, group.currency)}</div>)}</div>
        </Card>
        <Card hover={false} className="lg:col-span-2 border-equine-lilac/30 bg-equine-lilac/5">
          <div className="flex flex-col lg:flex-row lg:items-center gap-4">
            <div className="flex items-start gap-3 flex-1">
              <Receipt className="w-4 h-4 text-equine-lilac mt-0.5 flex-shrink-0" />
              <div>
                <div className="text-equine-ink text-[15px]">Accounting CSV export</div>
                <div className="text-sm text-equine-inkMuted mt-1">
                  Prepare a CSV of expenses and issued invoices for manual review. Direct QuickBooks connection and synchronization are not available in this release.
                </div>
              </div>
            </div>
            <div className="flex flex-wrap gap-2">
              <button
                type="button"
                onClick={exportQuickBooks}
                disabled={loading || Boolean(error) || mappingRefreshRequired || exportingQuickBooks}
                className="btn-primary text-sm py-2 px-4 inline-flex items-center gap-1 disabled:opacity-60"
                data-testid="export-quickbooks"
              >
                <Download className="w-3.5 h-3.5" /> {exportingQuickBooks ? "Preparing" : previewEnabled && !mappingPreview ? "Review mappings" : "Export CSV"}
              </button>
            </div>
          </div>
        </Card>
      </div>

      {mappingRefreshRequired && (
        <p role="alert">Accounting mappings are unavailable. Refresh before exporting.</p>
      )}

      {mappingPreview && (
        <Card hover={false} className="mb-6">
          <h2>Accounting mappings</h2>
          <p>Mapping version {mappingPreview.mapping_version}</p>
          {mappingPreview.mapping_preview.length ? (
            <ul>{mappingPreview.mapping_preview.map((rule) => (
              <li key={JSON.stringify([rule.source, rule.from])}>{rule.source} · {rule.from} → {rule.account}</li>
            ))}</ul>
          ) : <p>No mapped items.</p>}
          <h3>Unmapped items</h3>
          {mappingPreview.unmapped_items.length ? (
            <ul>{mappingPreview.unmapped_items.map((item, index) => (
              <li key={index}>{item.source} · {typeof item.transaction_id === "string" ? item.transaction_id : JSON.stringify(item.transaction_id)} · {item.reason}</li>
            ))}</ul>
          ) : <p>No unmapped items.</p>}
        </Card>
      )}

      {quickBooksManifest && (
        <Card hover={false} className="mb-6" data-testid="quickbooks-export-manifest">
          <div className="flex items-center justify-between gap-3 flex-wrap">
            <div>
              <div className="label-eyebrow-muted mb-1">Latest CSV Export</div>
              <div className="font-display text-2xl text-equine-ink">{quickBooksManifest.filename}</div>
              <div className="text-sm text-equine-inkMuted">
                {quickBooksManifest.row_count} row(s)
                {(quickBooksManifest.totals || []).map((total) => <span key={`${total.transaction_type}-${total.currency}`} className="block">
                  {total.transaction_type} · {total.currency}: {expenseMoney(total.amount_cents, total.currency)}
                </span>)}
                <span className="block">Invoice and expense totals are separate; no combined profit or payment total.</span>
                {Array.isArray(quickBooksManifest.unmapped_items) && quickBooksManifest.unmapped_items.length > 0 && (
                  <span className="block text-equine-clay" data-testid="quickbooks-unmapped">
                    {quickBooksManifest.unmapped_items.length} row(s) have no category, so no account: review them before importing.
                  </span>
                )}
                {typeof quickBooksManifest.mapping_version === "string" && quickBooksManifest.mapping_version.trim() !== "" && <span className="block">Mapping version {quickBooksManifest.mapping_version}</span>}
              </div>
            </div>
            <StatusPill tone="success">CSV ready</StatusPill>
          </div>
        </Card>
      )}

      <Card hover={false} className="mb-6 p-4">
        <div className="flex flex-col lg:flex-row gap-3 lg:items-center">
          <div className="relative flex-1">
            <Search className="w-4 h-4 text-equine-inkMuted absolute left-3 top-1/2 -translate-y-1/2" />
            <input
              value={query}
              onChange={(e) => setQuery(e.target.value)}
              placeholder="Search vendor, category, notes…"
              className="w-full bg-equine-soft border border-equine-hairline rounded-xl pl-9 pr-3 py-2.5 text-equine-ink outline-none focus:border-equine-lilac"
              data-testid="expenses-search"
            />
          </div>
          <div className="flex gap-2 overflow-x-auto scrollbar-luxe pb-1 lg:pb-0">
            {CATEGORIES.map((c) => (
              <button
                key={c}
                type="button"
                onClick={() => setCategory(c)}
                className={`px-3 py-2 rounded-full text-sm border whitespace-nowrap ${
                  category === c ? "bg-equine-chosen text-white border-equine-chosen" : "bg-equine-soft text-equine-inkMuted border-equine-hairline hover:text-equine-ink"
                }`}
                data-testid={`expenses-filter-${c}`}
              >
                {c} {c !== "all" && totals.byCategory[c] ? Object.entries(totals.byCategory[c]).map(([currency, cents]) => `· ${currency} ${expenseMoney(cents, currency)}`).join(" ") : ""}
              </button>
            ))}
          </div>
        </div>
      </Card>

      {loading ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-sm">Loading expenses…</div></Card>
      ) : error ? (
        <Card hover={false}>
          <div className="py-10 text-center">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ink mb-2">Expenses unavailable</div>
            <div className="text-sm text-equine-inkMuted">{error}</div>
          </div>
        </Card>
      ) : records.length === 0 ? (
        <Empty>
          <Receipt strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ink mb-1">No expenses tracked</div>
          <div className="text-sm text-equine-inkMuted mb-4">Add your first feed, bedding, labor, vet, farrier, maintenance, or show expense.</div>
          <button onClick={() => setAddOpen(true)} className="btn-primary inline-flex items-center gap-2" data-testid="expenses-empty-add">
            <Plus className="w-4 h-4" /> Add First Expense
          </button>
        </Empty>
      ) : filtered.length === 0 ? (
        <Card hover={false}><div className="py-10 text-center text-equine-inkMuted text-sm">No expenses match this search.</div></Card>
      ) : (
        <Card hover={false} data-testid="expenses-list">
          <div className="space-y-3">
            {filtered.map((record) => {
              const data = record.data || {};
              const position = expensePositions.get(record.id);
              return (
                <div key={record.id} className="rounded-xl border border-equine-hairline bg-equine-soft/55 p-4" data-testid={`expense-row-${record.id}`}>
                  <div className="flex flex-col lg:flex-row lg:items-center gap-4">
                    <div className="flex-1 min-w-0">
                      <div className="font-display text-2xl text-equine-ink truncate">{data.vendor}</div>
                      <div className="text-sm text-equine-inkMuted">
                        {fmtDate(data.spent_at)} · {(data.category || "other").replace(/_/g, " ")}
                      </div>
                      {data.notes && <div className="mt-2 text-sm text-equine-inkMuted">{data.notes}</div>}
                      {Number.isSafeInteger(position?.correction_count) && (
                        <div className="mt-2 text-sm text-equine-inkMuted" data-testid={`expense-original-${record.id}`}>
                          Corrected {position.correction_count} time{position.correction_count === 1 ? "" : "s"}. {position.original_basis === "before_first_logged_correction" ? "Before the first logged correction" : "First recorded as"} {expenseMoney(position.original_amount_cents, position.original_currency)}.
                        </div>
                      )}
                    </div>
                    <div className="font-display text-3xl text-equine-ink lg:w-32 lg:text-right">{position?.collection_hold ? "Needs review" : expenseMoney(position?.amount_cents, position?.currency)}</div>
                    <StatusPill tone="neutral">{data.category || "other"}</StatusPill>
                    {record.review_status === "reviewed" && <StatusPill tone="success">Reviewed</StatusPill>}
                    {record.review_status === "unreviewed" && (
                      <button type="button" onClick={() => reviewRecord(record)} className="text-sm text-equine-navy hover:text-equine-deepIce" data-testid={`expense-review-${record.id}`}>
                        Not Reviewed Yet · Mark Reviewed
                      </button>
                    )}
                    {data.receipt_url ? (
                      <a href={data.receipt_url} target="_blank" rel="noreferrer" className="text-sm text-equine-navy hover:text-equine-deepIce inline-flex items-center gap-1">
                        Receipt <ExternalLink className="w-3 h-3" />
                      </a>
                    ) : <span className="text-sm text-equine-inkMuted">No receipt</span>}
                    {(correctionsEnabled || carriesCorrectionState(record)) && (
                      <button type="button" onClick={(event) => {
                        correctionOpener.current = event.currentTarget;
                        setCorrecting(record);
                      }} className="text-sm text-equine-navy hover:underline" data-testid={`expense-correct-${record.id}`}>
                        Correct
                      </button>
                    )}
                    <button type="button" onClick={(e) => { if (!correctionsEnabled) { archiveRecord(record); return; } archiveOpener.current = e.currentTarget; setArchiving(record); }}
                      className="text-sm text-equine-clay hover:text-equine-ink" data-testid={`expense-archive-${record.id}`}>
                      Archive
                    </button>
                  </div>
                </div>
              );
            })}
          </div>
        </Card>
      )}

      {correcting && (
        <ExpenseCorrectionSheet
          key={`${correcting.id}:${correcting.updated_at}`}
          record={correcting}
          fields={ADD_FIELDS}
          onSubmit={(payload) => correctRecord(correcting, payload)}
          onClose={() => {
            setCorrecting(null);
            if (correctionOpener.current?.isConnected) correctionOpener.current.focus();
          }}
          onReload={() => { setCorrecting(null); load(); }}
        />
      )}

      {archiving && (
        <ExpenseArchiveSheet
          key={archiving.id}
          record={archiving}
          opener={archiveOpener.current}
          fallbackFocus={refreshButton}
          onSubmit={(reason) => archiveWithReason(archiving, reason)}
          onClose={() => setArchiving(null)}
          onReload={() => { setArchiving(null); load(); }}
        />
      )}

      <QuickAddSheet
        open={addOpen}
        onClose={() => setAddOpen(false)}
        title="Add Expense"
        eyebrow="Financial"
        fields={ADD_FIELDS}
        endpoint="/feature-modules/expenses/records"
        initialValues={{ category: "feed", spent_at: new Date().toISOString().slice(0, 10) }}
        transform={(form) => ({ data: form })}
        submitLabel="Save Expense"
        testidPrefix="expenses-add"
        onCreated={load}
      />
    </div>
  );
}
