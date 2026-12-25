import { useOperationalContext } from "../../hooks/useOperationalRecovery";
import useWorkspaceEditor from "../../hooks/useWorkspaceEditor";
import CareEditorStatus from "../../components/CareEditorStatus";
/**
 * AdminFacilityDrawer — facility detail + Admin-4b mutations.
 *
 * Read surface unchanged. Admin-4b adds three mutations:
 *
 *   1. PATCH /admin/portal/facilities/{barn_id}
 *      — whitelisted profile edit (name, address, phone, contact_email,
 *        timezone, notes). Gated by `me.capabilities.facilities_write`
 *        (super_admin / platform_admin).
 *   2. POST  /admin/portal/facilities/{barn_id}/disable
 *      — confirmation modal w/ enum reason category + optional details.
 *   3. POST  /admin/portal/facilities/{barn_id}/reenable
 *      — confirmation modal.
 *   2 and 3 are gated by `me.capabilities.facilities_status_write`
 *   (super_admin / platform_admin; super_admin alone with the server's
 *   IDENTITY_FEATURES=platform_role_matrix on, FF-42-R001 H2).
 *
 * Color discipline: disabled state uses the approved EquineSync lilac
 * (`equinesync-lilac`); no red / orange / yellow drift.
 */
import React, { useEffect, useRef, useState } from "react";
import {
  X, Building2, CreditCard, History, Heart, Pencil, Power, RotateCcw,
} from "lucide-react";
import { api, parseDate } from "../../lib/api";
import { adminErrorText, adminReadError } from "../../lib/adminErrorText";
import { requestRecoveryLeave } from "../../lib/recoveryLifecycle";
import AuditOutcomePill from "./AuditOutcomePill";
import UserStatusBadge from "./UserStatusBadge";
import useAdminPanelFocus, { focusRecordOpener } from "./useAdminPanelFocus";
import AdminDialog, { AdminDialogTitle, AdminLiveName, CLOSE_TARGET } from "./AdminDialog";

const REASON_CATEGORIES = [
  { value: "billing_dispute",  label: "Billing dispute" },
  { value: "customer_request", label: "Customer request" },
  { value: "abuse",            label: "Abuse / TOS violation" },
  { value: "security",         label: "Security concern" },
  { value: "other",            label: "Other" },
];

const formatTs = (iso) => {
  if (!iso) return "—";
  try { return parseDate(iso).toLocaleString("en-US", { dateStyle: "medium", timeStyle: "short" }); }
  catch { return iso; }
};

const formatMrr = (cents) => {
  if (cents == null) return "—";
  return (Number(cents) / 100).toLocaleString("en-US", { style: "currency", currency: "USD", minimumFractionDigits: 2, maximumFractionDigits: 2 });
};

const Tile = ({ label, value, testid }) => (
  <div
    data-testid={testid}
    className="rounded-lg border border-equinesync-graphite/10 bg-equinesync-frost px-3 py-2.5"
  >
    <div className="text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70">{label}</div>
    <div className="mt-1 font-display text-lg text-equinesync-graphite font-medium leading-tight">
      {value ?? "—"}
    </div>
  </div>
);

const DisabledBadge = () => (
  <span
    data-testid="facility-disabled-badge"
    className="inline-flex items-center gap-1.5 rounded-full bg-equinesync-lilac/30 px-2.5 py-0.5 text-[14px] tracking-[0.18em] uppercase text-equinesync-graphite/80 border border-equinesync-lilac/40"
  >
    <span className="w-1.5 h-1.5 rounded-full bg-equinesync-lilac" />
    Disabled
  </span>
);

// ----------------------------------------------------------------------
// Edit form — whitelisted fields only.
// ----------------------------------------------------------------------
function FacilityEditForm({ barn, onCancel, onSaved, onError }) {
  const [form, setForm] = useState({
    name:          barn?.name          || "",
    address:       barn?.address       || "",
    phone:         barn?.phone         || "",
    contact_email: barn?.contact_email || "",
    timezone:      barn?.timezone      || "",
    notes:         barn?.notes         || "",
  });
  const editor=useWorkspaceEditor({adapter:"admin_facility_editor",subjectId:barn.id,form,setForm,label:"Facility profile",onSuccess:()=>onSaved()});
  const saving=editor.busy;
  const [localErr, setLocalErr] = useState(null);

  const change = (k) => (e) => setForm((f) => ({ ...f, [k]: e.target.value }));

  const submit = async () => {

    setLocalErr(null);
    try {
      // Send ONLY changed fields so the server's "Empty body" guard is
      // never tripped by re-saving an unchanged form.
      const body = {};
      for (const k of ["name", "address", "phone", "contact_email", "timezone", "notes"]) {
        if ((form[k] || "") !== (barn?.[k] || "")) body[k] = form[k];
      }
      if (Object.keys(body).length === 0) {
        setLocalErr("No changes to save.");

        return;
      }
      await editor.execute("edit",body);
    } catch (e) {
      const detail = adminErrorText(e, "Could not save changes.");
      setLocalErr(detail);
      onError?.(detail);
    }
  };

  const labelCls = "block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1";
  const inputCls = "w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px] focus:outline-none focus:border-equinesync-slate";

  return (
    <div className="space-y-3" data-testid="facility-edit-drawer">
      <CareEditorStatus editor={editor} />
      <div>
        <label className={labelCls} htmlFor="facility-field-name">Name</label>
        <input disabled={editor.disabled} id="facility-field-name" data-testid="facility-field-name"
               className={inputCls} value={form.name} onChange={change("name")} />
      </div>
      <div>
        <label className={labelCls} htmlFor="facility-field-address">Address</label>
        <input disabled={editor.disabled} id="facility-field-address" data-testid="facility-field-address"
               className={inputCls} value={form.address} onChange={change("address")} />
      </div>
      <div className="grid grid-cols-2 gap-3">
        <div>
          <label className={labelCls} htmlFor="facility-field-phone">Phone</label>
          <input disabled={editor.disabled} id="facility-field-phone" data-testid="facility-field-phone"
                 className={inputCls} value={form.phone} onChange={change("phone")} />
        </div>
        <div>
          <label className={labelCls} htmlFor="facility-field-timezone">Timezone (IANA)</label>
          <input disabled={editor.disabled} id="facility-field-timezone" data-testid="facility-field-timezone"
                 className={inputCls} value={form.timezone} onChange={change("timezone")} placeholder="America/New_York" />
        </div>
      </div>
      <div>
        <label className={labelCls} htmlFor="facility-field-contact_email">Contact email</label>
        <input disabled={editor.disabled} id="facility-field-contact_email" data-testid="facility-field-contact_email"
               className={inputCls} type="email" value={form.contact_email} onChange={change("contact_email")} />
      </div>
      <div>
        <label className={labelCls} htmlFor="facility-field-notes">Notes</label>
        <textarea disabled={editor.disabled} id="facility-field-notes" data-testid="facility-field-notes"
                  rows={3} className={`${inputCls} resize-y`} value={form.notes} onChange={change("notes")} />
      </div>
      {localErr && (
        <div className="text-[14px] text-equinesync-graphite/75 bg-equinesync-frost border border-equinesync-graphite/15 rounded-lg p-2.5"
             data-testid="facility-edit-error">{localErr}</div>
      )}
      <div className="flex gap-2 pt-1">
        <button type="button"
                data-testid="facility-edit-save-btn"
                disabled={saving || editor.disabled}
                onClick={submit}
                className="px-4 py-2 rounded-lg bg-equinesync-graphite text-equinesync-frost text-[14px] tracking-[0.18em] uppercase disabled:opacity-50">
          {saving ? "Saving…" : "Save Changes"}
        </button>
        <button type="button"
                data-testid="facility-edit-cancel-btn"
                onClick={()=>editor.guardLeave(onCancel)}
                disabled={saving || editor.disabled}
                className="px-4 py-2 rounded-lg border border-equinesync-graphite/15 text-equinesync-graphite text-[14px] tracking-[0.18em] uppercase">
          Cancel
        </button>
      </div>
    </div>
  );
}

// ----------------------------------------------------------------------
// Disable / Re-enable confirmation dialogs (inline overlay).
// ----------------------------------------------------------------------
function ConfirmDisable({ barnId, onCancel, onDone }) {
  const [category, setCategory] = useState("");
  const [details, setDetails] = useState("");
  const reasonBox = useRef(null);
  const disableCancel = useRef(null);
  const editor=useWorkspaceEditor({adapter:"admin_facility_status_editor",subjectId:barnId,recordId:"disable",form:{category,details},setForm:v=>{setCategory(v.category||"");setDetails(v.details||"");},label:"Facility disable reason",onSuccess:onDone});
  const busy=editor.busy;
  const [localErr, setLocalErr] = useState(null);

  const submit = async () => {
    if (!category) { setLocalErr("Choose a reason category."); return; }

    setLocalErr(null);
    try {
      await editor.execute("disable", {
        reason_category: category,
        ...(details ? { reason_details: details } : {}),
      });

    } catch (e) {
      setLocalErr(adminErrorText(e, "Could not disable."));
    }
  };

  return (
    // Escape and the backdrop are Cancel, and do nothing while Cancel can't be pressed.
    <AdminDialog testId="facility-disable-dialog" onClose={()=>editor.guardLeave(onCancel)} closeDisabled={busy || editor.disabled}
      className="fixed inset-0 z-50 flex items-center justify-center p-6"
      backdropClassName="absolute inset-0 bg-equinesync-graphite/50"
      panelClassName="relative bg-equine-surface rounded-xl border border-equinesync-graphite/10 w-full max-w-md p-5"
      describedBy="facility-disable-description" initialFocus={() => [reasonBox.current, disableCancel.current]}>
        <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70">Confirm soft-disable</div>
        <AdminDialogTitle asChild>
          <h3 className="font-display text-xl text-equinesync-graphite font-medium mt-1.5">
            Disable this facility?
          </h3>
        </AdminDialogTitle>
        <p id="facility-disable-description" className="mt-2 text-[14px] text-equinesync-graphite/70">
          Members of this facility will lose access to product routes immediately.
          Subscription, billing, and invoice records are not deleted; this is
          a reversible soft-disable.
        </p>
        <CareEditorStatus editor={editor} />
        <div className="mt-4 space-y-3">
          <div>
            <label htmlFor="facility-disable-reason-category" className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1">
              Reason category
            </label>
            <select id="facility-disable-reason-category" ref={reasonBox} disabled={editor.disabled}
              data-testid="facility-disable-reason-category"
              value={category}
              onChange={(e) => setCategory(e.target.value)}
              className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px]"
            >
              <option value="">Select a reason…</option>
              {REASON_CATEGORIES.map((r) => (
                <option key={r.value} value={r.value}>{r.label}</option>
              ))}
            </select>
          </div>
          <div>
            <label htmlFor="facility-disable-reason-details" className="block text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-1">
              Details <span className="text-equinesync-graphite/70">(optional, internal-only, max 200)</span>
            </label>
            <textarea id="facility-disable-reason-details" disabled={editor.disabled}
              data-testid="facility-disable-reason-details"
              rows={2}
              maxLength={200}
              value={details}
              onChange={(e) => setDetails(e.target.value)}
              className="w-full px-3 py-2 rounded-lg border border-equinesync-graphite/15 bg-equine-surface text-[14px] resize-y"
            />
          </div>
        </div>
        {localErr && (
          <div className="mt-3 text-[14px] text-equinesync-graphite/75 bg-equinesync-frost border border-equinesync-graphite/15 rounded-lg p-2.5"
               data-testid="facility-disable-error">{localErr}</div>
        )}
        <div className="mt-5 flex gap-2 justify-end">
          <button type="button" ref={disableCancel}
                  data-testid="facility-disable-cancel-btn"
                  disabled={busy || editor.disabled}
                  onClick={()=>editor.guardLeave(onCancel)}
                  className="px-4 py-2 rounded-lg border border-equinesync-graphite/15 text-equinesync-graphite text-[14px] tracking-[0.18em] uppercase">
            Cancel
          </button>
          <button type="button"
                  data-testid="facility-disable-confirm-btn"
                  disabled={busy || editor.disabled}
                  onClick={submit}
                  className="px-4 py-2 rounded-lg bg-equinesync-graphite text-equinesync-frost text-[14px] tracking-[0.18em] uppercase disabled:opacity-50">
            {busy ? "Disabling…" : "Disable facility"}
          </button>
        </div>
    </AdminDialog>
  );
}

function ConfirmReenable({ barnId, onCancel, onDone }) {
  const [form,setForm]=useState({});
  const reenableCancel = useRef(null);
  const editor=useWorkspaceEditor({adapter:"admin_facility_status_editor",subjectId:barnId,recordId:"reenable",form,setForm,label:"Facility action",onSuccess:onDone});
  const busy=editor.busy;
  const [localErr, setLocalErr] = useState(null);

  const submit = async () => {

    setLocalErr(null);
    try {
      await editor.execute("reenable",{});
    } catch (e) {
      setLocalErr(adminErrorText(e, "Could not re-enable."));
    }
  };

  return (
    // Escape and the backdrop are Cancel, and do nothing while Cancel can't be pressed.
    <AdminDialog testId="facility-reenable-dialog" onClose={()=>editor.guardLeave(onCancel)} closeDisabled={busy || editor.disabled}
      className="fixed inset-0 z-50 flex items-center justify-center p-6"
      backdropClassName="absolute inset-0 bg-equinesync-graphite/50"
      panelClassName="relative bg-equine-surface rounded-xl border border-equinesync-graphite/10 w-full max-w-md p-5"
      describedBy="facility-reenable-description" initialFocus={() => reenableCancel.current}>
        <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70">Confirm re-enable</div>
        <AdminDialogTitle asChild>
          <h3 className="font-display text-xl text-equinesync-graphite font-medium mt-1.5">
            Re-enable this facility?
          </h3>
        </AdminDialogTitle>
        <p id="facility-reenable-description" className="mt-2 text-[14px] text-equinesync-graphite/70">
          Members will regain access to all product routes immediately.
          Historical disabled-at / disabled-by records are preserved for audit.
        </p>
        <CareEditorStatus editor={editor} />
        {localErr && (
          <div className="mt-3 text-[14px] text-equinesync-graphite/75 bg-equinesync-frost border border-equinesync-graphite/15 rounded-lg p-2.5"
               data-testid="facility-reenable-error">{localErr}</div>
        )}
        <div className="mt-5 flex gap-2 justify-end">
          <button type="button" ref={reenableCancel}
                  data-testid="facility-reenable-cancel-btn"
                  disabled={busy || editor.disabled}
                  onClick={()=>editor.guardLeave(onCancel)}
                  className="px-4 py-2 rounded-lg border border-equinesync-graphite/15 text-equinesync-graphite text-[14px] tracking-[0.18em] uppercase">
            Cancel
          </button>
          <button type="button"
                  data-testid="facility-reenable-confirm-btn"
                  disabled={busy || editor.disabled}
                  onClick={submit}
                  className="px-4 py-2 rounded-lg bg-equinesync-graphite text-equinesync-frost text-[14px] tracking-[0.18em] uppercase disabled:opacity-50">
            {busy ? "Re-enabling…" : "Re-enable facility"}
          </button>
        </div>
    </AdminDialog>
  );
}


export default function AdminFacilityDrawer(props) { return props.open ? <AdminFacilityBody key={props.barnId} {...props}/> : null; }
function AdminFacilityBody({ barnId, open, onClose, onMutated }) {
  const panelTitle = useAdminPanelFocus(barnId, { returnFocus: false });
  const [data, setData] = useState(null);
  const [loading, setLoading] = useState(true);
  const [err, setErr] = useState(null);
  const [canWrite, setCanWrite] = useState(false);
  // FF-42-R001 H2: Disable / Re-enable follow /me's `facilities_status_write`, the edit `facilities_write`.
  const [canStatus, setCanStatus] = useState(false);
  const [editMode, setEditMode] = useState(false);
  const [showDisable, setShowDisable] = useState(false);
  const [showReenable, setShowReenable] = useState(false);
  // bumping `reloadTick` re-fetches the facility detail after a mutation.
  const [reloadTick, setReloadTick] = useState(0);
  const scope=useOperationalContext(()=>{setData(null);setCanWrite(false);setCanStatus(false);setEditMode(false);setShowDisable(false);setShowReenable(false);});
  const {capture,requestConfig}=scope;

  useEffect(() => {
    if (!open || !barnId) return;
    let cancelled = false;const current=capture();
    // All state writes happen inside async callbacks (SWR-style):
    // previous data stays on screen until the new payload lands.
    // Matches the existing AdminDashboard pattern; satisfies
    // `react-hooks/set-state-in-effect`.
    Promise.all([
      api.get(`/admin/portal/facilities/${barnId}`,requestConfig),
      api.get("/admin/portal/me",requestConfig).catch(() => null),
    ]).then(([detail, me]) => {
      if (cancelled || !current()) return;
      setData(detail.data);
      setErr(null);
      const caps = me?.data?.capabilities;
      setCanWrite(Boolean(caps?.facilities_write));
      setCanStatus(Boolean(caps?.facilities_status_write ?? caps?.facilities_write));
    }).catch((e) => {
      if (!cancelled && current()) setErr(adminReadError(e, "Could not load facility."));
    }).finally(() => {
      if (!cancelled && current()) setLoading(false);
    });
    return () => { cancelled = true; };
  }, [open, barnId, reloadTick,capture,requestConfig]);

  if (!open) return null;
  if(scope.locked)return <p role="status">This administration workspace is locked. Sign in again to continue.</p>;
  const b = data?.barn;
  const sub = data?.subscription_summary;
  const usage = data?.usage || {};
  const isDisabled = (b?.status || "").toLowerCase() === "disabled";

  const afterMutation = () => {
    setEditMode(false);
    setShowDisable(false);
    setShowReenable(false);
    setReloadTick((t) => t + 1);
    onMutated?.();
  };

  return (
    <AdminDialog testId="admin-facility-drawer" className="fixed inset-0 z-50 flex" onClose={()=>requestRecoveryLeave(onClose)}
      backdropClassName="flex-1 bg-equinesync-graphite/40"
      panelAs="aside" panelClassName="w-full max-w-xl bg-equine-surface border-l border-equinesync-graphite/10 overflow-y-auto"
      initialFocus={() => panelTitle.current} returnFocus={() => focusRecordOpener(barnId)}
      after={<>
        {showDisable && (
          <ConfirmDisable key={barnId}
            barnId={b?.id}
            onCancel={() => setShowDisable(false)}
            onDone={() => afterMutation()}
          />
        )}
        {showReenable && (
          <ConfirmReenable key={barnId}
            barnId={b?.id}
            onCancel={() => setShowReenable(false)}
            onDone={() => afterMutation()}
          />
        )}
      </>}>
        <AdminLiveName kind="Facility" name={b?.name} />
        <header className="sticky top-0 z-10 bg-equine-surface border-b border-equinesync-graphite/10 px-5 py-4 flex items-start justify-between">
          <div className="min-w-0">
            <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/70">
              Facility detail
            </div>
            <AdminDialogTitle asChild>
              <div ref={panelTitle} tabIndex={-1} className="mt-0.5 font-display text-lg text-equinesync-graphite font-medium truncate flex items-center gap-2">
                {b?.name || barnId}
                {isDisabled && <DisabledBadge />}
              </div>
            </AdminDialogTitle>
          </div>
          <button
            type="button"
            onClick={()=>requestRecoveryLeave(onClose)}
            className={`${CLOSE_TARGET} text-equinesync-graphite/70 hover:text-equinesync-graphite`}
            data-testid="admin-facility-drawer-close"
            aria-label="Close"
          >
            <X className="w-4 h-4" />
          </button>
        </header>

        <div className="p-5 space-y-5">
          {loading && (
            <div className="space-y-3" data-testid="admin-facility-drawer-loading">
              {[0,1,2].map((i) => <div key={i} className="h-16 bg-equinesync-graphite/5 rounded animate-pulse" />)}
            </div>
          )}
          {err && <div className="text-[14px] text-equinesync-graphite/70" data-testid="admin-facility-drawer-error">{err}</div>}

          {b && (
            <>
              {/* Profile / edit */}
              <section data-testid="admin-facility-drawer-profile">
                <div className="flex items-center justify-between mb-2">
                  <div className="flex items-center gap-2 text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70">
                    <Building2 className="w-3 h-3" />Profile
                  </div>
                  {canWrite && !editMode && (
                    <button
                      type="button"
                      onClick={() => setEditMode(true)}
                      data-testid="facility-edit-btn"
                      className="inline-flex items-center gap-1 text-[14px] tracking-[0.16em] uppercase text-equinesync-graphite/70 hover:text-equinesync-graphite border border-equinesync-graphite/15 rounded-lg px-2.5 py-1"
                    >
                      <Pencil className="w-3 h-3" /> Edit
                    </button>
                  )}
                </div>

                {!editMode ? (
                  <div className="rounded-lg bg-equinesync-frost p-3 text-[14px] text-equinesync-graphite space-y-1">
                    <div><span className="text-equinesync-graphite/70">ID:</span> {b.id}</div>
                    {b.contact_email && <div><span className="text-equinesync-graphite/70">Contact:</span> {b.contact_email}</div>}
                    {b.phone && <div><span className="text-equinesync-graphite/70">Phone:</span> {b.phone}</div>}
                    {b.address && <div><span className="text-equinesync-graphite/70">Address:</span> {b.address}</div>}
                    {b.timezone && <div><span className="text-equinesync-graphite/70">Timezone:</span> {b.timezone}</div>}
                    {b.notes && <div><span className="text-equinesync-graphite/70">Notes:</span> {b.notes}</div>}
                    <div className="text-[14px] text-equinesync-graphite/70 pt-1">
                      Created {formatTs(b.created_at)}
                    </div>
                  </div>
                ) : (
                  <FacilityEditForm key={barnId}
                    barn={b}
                    onCancel={() => setEditMode(false)}
                    onSaved={() => afterMutation()}
                    onError={() => {}}
                  />
                )}
              </section>

              {/* Status / actions */}
              {(canWrite || canStatus) && !editMode && (
                <section
                  data-testid="facility-status-banner"
                  className="rounded-lg border border-equinesync-graphite/10 bg-equine-surface p-3 flex items-center justify-between gap-3"
                >
                  <div className="text-[14px] text-equinesync-graphite/75">
                    {isDisabled
                      ? "This facility is currently disabled. Members cannot access product routes."
                      : "This facility is active. Members can access product routes."}
                  </div>
                  {!canStatus ? null : isDisabled ? (
                    <button
                      type="button"
                      onClick={() => setShowReenable(true)}
                      data-testid="facility-reenable-btn"
                      className="inline-flex items-center gap-1 text-[14px] tracking-[0.16em] uppercase text-equinesync-graphite border border-equinesync-graphite/15 rounded-lg px-3 py-1.5"
                    >
                      <RotateCcw className="w-3 h-3" /> Re-enable
                    </button>
                  ) : (
                    <button
                      type="button"
                      onClick={() => setShowDisable(true)}
                      data-testid="facility-disable-btn"
                      className="inline-flex items-center gap-1 text-[14px] tracking-[0.16em] uppercase text-equinesync-graphite border border-equinesync-graphite/15 rounded-lg px-3 py-1.5"
                    >
                      <Power className="w-3 h-3" /> Disable
                    </button>
                  )}
                </section>
              )}

              <section data-testid="admin-facility-drawer-subscription">
                <div className="flex items-center gap-2 text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">
                  <CreditCard className="w-3 h-3" />Subscription summary
                </div>
                {sub ? (
                  <div className="grid grid-cols-2 gap-2.5">
                    <Tile label="Plan" value={sub.plan_tier_code} testid="admin-facility-sub-plan" />
                    <Tile label="Status" value={sub.status} testid="admin-facility-sub-status" />
                    <Tile label="Cycle" value={sub.billing_cycle || "—"} testid="admin-facility-sub-cycle" />
                    <Tile label="Recurring amount" value={formatMrr(sub.amount_cents)} testid="admin-facility-sub-mrr" />
                    <Tile label="Period ends" value={sub.current_period_end ? formatTs(sub.current_period_end) : "—"} testid="admin-facility-sub-period" />
                    <Tile label="Trial ends" value={sub.trial_end ? formatTs(sub.trial_end) : "—"} testid="admin-facility-sub-trial" />
                  </div>
                ) : (
                  <div className="text-[14px] text-equinesync-graphite/70">No subscription on file.</div>
                )}
              </section>

              <section data-testid="admin-facility-drawer-usage">
                <div className="flex items-center gap-2 text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">
                  <Heart className="w-3 h-3" />Usage
                </div>
                <div className="grid grid-cols-2 gap-2.5">
                  <Tile
                    label="Horses"
                    value={`${usage.horses_used ?? 0} / ${usage.horses_limit ?? "∞"}`}
                    testid="admin-facility-usage-horses"
                  />
                  <Tile
                    label="Users"
                    value={`${usage.users_used ?? 0} / ${usage.users_limit ?? "∞"}`}
                    testid="admin-facility-usage-users"
                  />
                </div>
              </section>

              <section data-testid="admin-facility-drawer-audit">
                <div className="flex items-center gap-2 text-[14px] tracking-[0.22em] uppercase text-equinesync-graphite/70 mb-2">
                  <History className="w-3 h-3" />Recent admin activity
                </div>
                {data?.recent_activity?.length ? (
                  <ul className="space-y-1.5">
                    {data.recent_activity.map((a, i) => (
                      <li key={a.id || `${a.action}-${i}`} className="text-[14px] text-equinesync-graphite/75">
                        <span className="text-equinesync-graphite font-medium">{a.action}</span>{" "}
                        · {formatTs(a.ts)} <AuditOutcomePill outcome={a.outcome} />
                      </li>
                    ))}
                  </ul>
                ) : (
                  <div className="text-[14px] text-equinesync-graphite/70">No recent admin activity for this facility.</div>
                )}
              </section>
            </>
          )}
        </div>
    </AdminDialog>
  );
}
