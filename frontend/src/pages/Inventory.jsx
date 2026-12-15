import React, { useEffect, useState, useCallback, useRef } from "react";
import { Plus, Archive, AlertTriangle, Package } from "lucide-react";
import { toast } from "sonner";
import { api, fmtQuantity } from "../lib/api";
import { Card, PageHeader, StatusPill, Empty } from "../components/Primitives";
import QuickAddSheet from "../components/QuickAddSheet";
import SoftWarning from "../components/SoftWarning";
import RestockRequestsCard from "../components/RestockRequestsCard";
import InventoryOperationsCard from "../components/InventoryOperationsCard";
import { hasKnownStockQuantity, stockQuantityParts, hasLowStockEvidence, parseStockQuantityInput } from "../lib/inventoryStock";

const CATEGORIES = ["grain", "hay", "bedding", "supplements", "medical", "blankets", "tack", "other"];

const ADD_FIELDS = [
  { key: "category", label: "Category", kind: "select", opts: CATEGORIES, required: true },
  { key: "name", label: "Item", placeholder: "Feed or supplement name", required: true, full: true },
  { key: "quantity", label: "On hand", type: "number", placeholder: "Quantity", parseNumber: parseStockQuantityInput },
  { key: "unit", label: "Unit", placeholder: "lbs / bales / count" },
  { key: "reorder_at", label: "Reorder at", type: "number", placeholder: "Reorder quantity" },
  { key: "vendor", label: "Vendor", placeholder: "Vendor name" },
  { key: "cost_per_unit", label: "Cost / unit", type: "number" },
  { key: "notes", label: "Notes", kind: "textarea", full: true, placeholder: "Storage notes." },
];

const newRequestId = () => `${Date.now().toString(36)}-${Math.random().toString(36).slice(2, 12)}`;

// FF-24-R006: record what was counted, when and why; the previous figure is kept.
function CountForm({ item, onSaved, onCancel, onStale }) {
  const [form, setForm] = useState({ quantity: "", unknown: false, observed_at: "", reason: "" });
  // One id per intended count: the same values resent after a lost answer
  // reuse it; changed values are a new count with a new id.
  const attempt = React.useRef({ key: null, id: null });
  const requestIdFor = (key) => {
    if (attempt.current.key !== key) attempt.current = { key, id: newRequestId() };
    return attempt.current.id;
  };
  const [error, setError] = useState("");
  const submit = async (e) => {
    e.preventDefault();
    setError("");
    let quantity = null;
    if (!form.unknown) {
      try { quantity = parseStockQuantityInput(form.quantity); } catch (err) { setError(err.message); return; }
      if (quantity === null) { setError("Enter the counted quantity, or mark it unknown."); return; }
    }
    try {
      const fields = { count_version: item.count_version || 0, quantity, reason: form.reason, observed_at: new Date(form.observed_at).toISOString() };
      const r = await api.post(`/inventory/${item.id}/count`, { request_id: requestIdFor(JSON.stringify(fields)), ...fields });
      toast.success("Count recorded");
      onSaved(r.data.item);
    } catch (err) {
      const detail = err?.response?.data?.detail;
      const lost = !err?.response || err.response.status >= 500;
      if (err?.response?.status === 409) {
        // Someone counted first (or this id was used for other values):
        // reload the item so the next count names its current version.
        attempt.current = { key: null, id: null };
        onStale?.();
      }
      setError(lost ? "Not confirmed. Send the same count again to check; it will not be recorded twice."
        : typeof detail === "string" ? detail : detail?.message || "The count was not recorded.");
    }
  };
  return (
    <form onSubmit={submit} aria-label={`Record count for ${item.name}`} className="mt-2 space-y-1 text-[12.5px]" data-testid={`inventory-count-form-${item.id}`}>
      <label className="block">Counted quantity ({item.unit || "units"})
        <input type="number" min="0" step="any" value={form.quantity} disabled={form.unknown} onChange={(e) => setForm((f) => ({ ...f, quantity: e.target.value }))} />
      </label>
      <label className="block"><input type="checkbox" checked={form.unknown} onChange={(e) => setForm((f) => ({ ...f, unknown: e.target.checked }))} /> Could not tell; record as unknown</label>
      <label className="block">Counted at<input type="datetime-local" required value={form.observed_at} onChange={(e) => setForm((f) => ({ ...f, observed_at: e.target.value }))} /></label>
      <label className="block">Why the number changed<input required maxLength={500} value={form.reason} onChange={(e) => setForm((f) => ({ ...f, reason: e.target.value }))} /></label>
      {error && <p role="alert">{error}</p>}
      <button type="submit" className="btn-primary">Save count</button> <button type="button" onClick={onCancel}>Cancel</button>
    </form>
  );
}

export default function Inventory() {
  const [items, setItems] = useState([]);
  const [loading, setLoading] = useState(true);
  const [loadError, setLoadError] = useState("");
  const [addOpen, setAddOpen] = useState(false);
  const addOpener = useRef(null);
  const openAdd = (event) => {
    addOpener.current = event.currentTarget;
    setAddOpen(true);
  };
  const [caps, setCaps] = useState({ counts: false, unavailable: {} });
  const [counting, setCounting] = useState(null);

  // quiet: refresh rows without the loading state, so an open count form keeps what was typed.
  const load = useCallback(async (options) => {
    const quiet = Boolean(options && options.quiet === true);
    if (!quiet) setLoading(true);
    setLoadError("");
    try {
      const r = await api.get("/inventory");
      setItems(r.data);
    } catch (err) {
      // A failed read is not an empty barn: never show "No inventory yet".
      setItems([]);
      const detail = err?.response?.data?.detail;
      setLoadError(typeof detail === "string" ? detail : detail?.message || "Inventory could not be loaded. Nothing has changed; try again.");
    } finally {
      setLoading(false);
    }
  }, []);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    api.get("/inventory/capabilities")
      .then((r) => setCaps({ counts: Boolean(r?.data?.counts), unavailable: r?.data?.unavailable || {} }))
      .catch(() => setCaps({ counts: false, unavailable: {} }));
  }, []);

  const remove = async (id) => {
    try {
      await api.delete(`/inventory/${id}`);
      toast.success("Archived. The item's record is kept.");
      load();
    } catch {
      toast.error("Could not archive");
    }
  };

  // Group by category for calm scanability.
  const byCategory = items.reduce((acc, it) => {
    const k = it.category || "other";
    (acc[k] = acc[k] || []).push(it);
    return acc;
  }, {});

  const lowStockCount = items.filter(hasLowStockEvidence).length;
  const unknownStockCount = items.filter((item) => !hasKnownStockQuantity(item.quantity)).length;

  // Soft duplicate-detection: a similar name + same category already exists.
  // Informational only — never blocks the add. Helps prevent the
  // "I forgot we already had timothy in another row" fragmentation
  // surfaced in OPERATIONAL_SIMULATION §3.4.
  const renderWarnings = useCallback((form) => {
    if (!form?.name || !form?.category) return null;
    const target = form.name.trim().toLowerCase();
    if (!target) return null;
    const dupe = items.find(
      (i) => i.category === form.category
             && (i.name || "").trim().toLowerCase() === target,
    );
    if (!dupe) return null;
    return (
      <SoftWarning testid="inventory-add-duplicate">
        {`A similar inventory item ("${dupe.name}") already exists in ${form.category}. You can still add this one — or close and edit the existing row instead.`}
      </SoftWarning>
    );
  }, [items]);

  return (
    <div data-testid="inventory-page">
      <PageHeader
        eyebrow="Operations"
        title="Inventory"
        subtitle="Grain, hay, bedding, supplements and medical supplies. Reorder thresholds flag low stock automatically."
        action={
          <div className="flex items-center gap-3">
            {lowStockCount > 0 && (
              <div className="hidden sm:flex items-center gap-2 px-3 py-2 rounded-full bg-equine-amber/10 border border-equine-amber/30 text-equine-ink text-[12px]" data-testid="inventory-low-stock-badge">
                <AlertTriangle className="w-3.5 h-3.5" />
                {lowStockCount} low stock
              </div>
            )}
            {unknownStockCount > 0 && (
              <div className="text-[12px] text-equine-inkMuted" data-testid="inventory-unknown-stock-badge">
                {unknownStockCount} {unknownStockCount === 1 ? "quantity unknown" : "quantities unknown"}
              </div>
            )}
            <button
              onClick={openAdd}
              data-testid="inventory-add-btn"
              className="btn-primary inline-flex items-center gap-2"
            >
              <Plus className="w-4 h-4" /> Add item
            </button>
          </div>
        }
      />

      {loading ? (
        <div className="text-equine-inkMuted text-sm">Loading inventory…</div>
      ) : loadError ? (
        <Card hover={false}>
          <div className="py-8 text-center" role="alert" data-testid="inventory-load-error">
            <AlertTriangle className="w-6 h-6 mx-auto text-equine-clay mb-3" />
            <div className="text-equine-ivory mb-2">Inventory unavailable</div>
            <div className="text-[13px] text-equine-inkMuted mb-3">{String(loadError)}</div>
            <button type="button" onClick={load} className="btn-secondary">Try again</button>
          </div>
        </Card>
      ) : items.length === 0 ? (
        <Empty>
          <Package strokeWidth={1.4} className="w-7 h-7 mx-auto mb-3 text-equine-lilac" />
          <div className="font-display text-2xl text-equine-ivory mb-1">No inventory yet</div>
          <div className="text-[13px] text-equine-inkMuted mb-4">Add your first item to start tracking stock + reorder alerts.</div>
          <button onClick={openAdd} data-testid="inventory-empty-add" className="btn-primary inline-flex items-center gap-2">
            <Plus className="w-4 h-4" /> Add first item
          </button>
        </Empty>
      ) : (
        <div className="space-y-5">
          {Object.entries(byCategory).map(([cat, rows]) => (
            <Card key={cat} hover={false}>
              <div className="flex items-center justify-between mb-3">
                <div className="label-eyebrow capitalize">{cat}</div>
                <div className="text-[11px] text-equine-inkMuted">{rows.length} item{rows.length > 1 ? "s" : ""}</div>
              </div>
              <div className="divide-y divide-white/[0.05]">
                {rows.map((it) => (
                  <div
                    key={it.id}
                    data-testid={`inventory-row-${it.id}`}
                    className="py-3 flex items-center gap-4"
                  >
                    <div className="flex-1 min-w-0">
                      <div className="text-equine-ivory text-[14px] truncate">{it.name}</div>
                      <div className="text-[11.5px] text-equine-inkMuted mt-0.5 truncate">
                        {it.vendor ? `${it.vendor} · ` : ""}
                        {it.reorder_at > 0 ? `Reorder at ${fmtQuantity(it.reorder_at, it.unit)}` : "No reorder threshold"}
                        {(it.location || it.storage_location) ? ` · Stored: ${it.location || it.storage_location}` : ""}
                      </div>
                      {it.quantity_observed_at && (
                        <div className="text-[11px] text-equine-inkMuted" data-testid={`inventory-counted-${it.id}`}>
                          Counted {new Date(it.quantity_observed_at).toLocaleString()}
                        </div>
                      )}
                      {caps.counts && (counting === it.id
                        ? <CountForm item={it} onCancel={() => setCounting(null)} onStale={() => load({ quiet: true })} onSaved={() => { setCounting(null); load(); }} />
                        : <button type="button" className="text-[11.5px] underline" onClick={() => setCounting(it.id)} data-testid={`inventory-count-${it.id}`}>Record count</button>)}
                    </div>
                    <div className="text-right">
                      <div className="font-display text-xl text-equine-ivory leading-none">
                        {stockQuantityParts(it.quantity, it.unit).quantity}
                        {" "}
                        <span className="text-[11px] text-equine-inkMuted ml-1" data-testid={`inventory-unit-${it.id}`}>{stockQuantityParts(it.quantity, it.unit).unit}</span>
                      </div>
                      {it.ai_assisted && (
                        <div className="mt-1" title={`Saved from AI draft ${it.source_draft_job_id || ""} after ${String(it.reviewer_role || "staff").replace(/_/g, " ")} review`}>
                          <StatusPill tone="info" dot data-testid={`inventory-ai-provenance-${it.id}`}>AI-assisted · reviewed</StatusPill>
                        </div>
                      )}
                      {hasLowStockEvidence(it) && (
                        <div className="mt-1">
                          <StatusPill tone="warning" dot>low stock</StatusPill>
                        </div>
                      )}
                    </div>
                    <button
                      onClick={() => remove(it.id)}
                      data-testid={`inventory-remove-${it.id}`}
                      aria-label="Archive item"
                      title="Archive: the item leaves this list and its record is kept"
                      className="text-equine-inkMuted hover:text-equine-clay p-1.5 rounded-md hover:bg-white/[0.04] tap-44"
                    >
                      <Archive className="w-4 h-4" />
                    </button>
                  </div>
                ))}
              </div>
            </Card>
          ))}
        </div>
      )}

      <RestockRequestsCard items={items} />
      <InventoryOperationsCard items={items} onStockChanged={() => load({ quiet: true })} />

      {Object.keys(caps.unavailable).length > 0 && (
        <section aria-label="Not available yet" className="mt-6 text-[12.5px] text-equine-inkMuted" data-testid="inventory-unavailable">
          <div className="label-eyebrow mb-1">Not available yet</div>
          <ul className="list-disc ml-5">{Object.entries(caps.unavailable).map(([k, v]) => <li key={k}>{v}</li>)}</ul>
        </section>
      )}

      <QuickAddSheet
        open={addOpen}
        returnFocusRef={addOpener}
        onClose={() => setAddOpen(false)}
        title="Add inventory item"
        eyebrow="Operations"
        fields={ADD_FIELDS}
        endpoint="/inventory"
        submitLabel="Add item"
        testidPrefix="inventory-add"
        renderWarnings={renderWarnings}
        onCreated={load}
      />

      {/* Mobile FAB — aisle-side quick add */}
      <button
        type="button"
        onClick={openAdd}
        className="fab lg:hidden"
        data-testid="inventory-fab"
        aria-label="Add inventory item"
      >
        <Plus strokeWidth={1.8} className="w-7 h-7" />
      </button>
    </div>
  );
}
