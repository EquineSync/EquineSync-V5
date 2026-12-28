/**
 * AdminLegalHolds — the portal's legal hold screen (FF-43-R003 PR 2, IDENTITY_FEATURES=legal_hold_screen).
 *
 * Server: routes/retention.py and core/retention.py. Every role that reads holds gets the list; placing and lifting
 * are a super admin's, with step-up, as the routes decide (the list's `screen` says which this reader may do). The
 * routes answer the same with the switch off, but the list then carries no `screen`, and nothing here shows.
 *
 * Reached from Reports (LegalHoldsEntry below), as the testimonial consents are: the sidebar's section map mirrors
 * the server's SECTION_CAPABILITIES, which has no entry for a switched screen.
 */
import React, { useCallback, useEffect, useRef, useState } from "react";
import { Link } from "react-router-dom";
import { toast } from "sonner";
import { api, fmtDateTime } from "../../lib/api";
import { privilegedSessionCode } from "../../lib/privilegedSession";

export const ROUTE = "/admin/retention/legal-holds";
export const PAGE = "/admin/portal/legal-holds";
const FIELD = "w-full rounded-lg border border-equinesync-graphite/20 bg-equine-surface px-3 py-2 text-[14px] text-equinesync-graphite";
const LABEL = "block text-[14px] text-equinesync-graphite/75";
const BUTTON = "px-4 py-2 rounded-lg text-[14px] bg-equinesync-action text-equinesync-onAction disabled:opacity-50";
const QUIET = "px-4 py-2 rounded-lg text-[14px] border border-equinesync-graphite/20 text-equinesync-graphite";
export const STEP_UP = "Enter your authenticator code in the box that opened, then press the button again. Nothing was saved yet.";
const COVERS = { user_id: "An account", barn_id: "A barn", record_id: "A record" };
const EMPTY = { reference: "", reason: "", covers: "user_id", id: "", collection: "" };

const detailOf = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
};

// What a hold covers, in words: an account, a barn, or a record (in its collection when one is named).
export const coversWords = (scope = {}) => {
  const parts = [];
  if (scope.user_id) parts.push(`the account ${scope.user_id}`);
  if (scope.barn_id) parts.push(`the barn ${scope.barn_id}`);
  if (scope.record_id) parts.push(scope.collection ? `the record ${scope.record_id} in ${scope.collection}` : `the record ${scope.record_id}`);
  return parts.length ? `Covers ${parts.join("; ")}.` : "";
};

// The place body: the one id the form asks for, and a collection only with a record.
export const placeBody = (form) => {
  const scope = { [form.covers]: form.id.trim() };
  if (form.covers === "record_id" && form.collection.trim()) scope.collection = form.collection.trim();
  return { reference: form.reference.trim(), reason: form.reason.trim(), scope };
};
const placeReady = (form) => form.reference.trim().length >= 3 && form.reason.trim().length >= 3 && form.id.trim();

export function LegalHoldsEntry() {
  const [answer, setAnswer] = useState(null);
  useEffect(() => {
    let live = true;
    api.get(ROUTE, { params: { status: "active" } })
      .then((response) => {
        const data = response?.data;
        if (live && data?.screen && Array.isArray(data.holds)) setAnswer({ active: data.holds.length });
      })
      .catch(() => {});   // nothing shows: the switch may be off, and a privileged-session refusal is the shell's
    return () => { live = false; };
  }, []);
  if (!answer) return null;
  return (
    <div className="mt-8 rounded-2xl border border-equinesync-graphite/10 bg-equine-surface p-6" data-testid="admin-legal-holds-entry">
      <div className="text-[14px] tracking-[0.28em] uppercase text-equinesync-graphite/75 font-medium">Legal holds</div>
      <p className="mt-2 text-[14px] text-equinesync-graphite/80 max-w-2xl">
        Records kept past their retention date because of a written legal notice.{" "}
        <span data-testid="admin-legal-holds-active">{answer.active >= 500 ? "500 or more" : answer.active} active.</span>
      </p>
      <Link to={PAGE} className="mt-3 inline-block text-[14px] text-equinesync-graphite underline" data-testid="admin-legal-holds-open">
        Open legal holds
      </Link>
    </div>
  );
}

function Hold({ hold, canLift, onLifted }) {
  const [lifting, setLifting] = useState(false);
  const [note, setNote] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const lift = async (event) => {
    event.preventDefault();
    if (busy) return;
    setBusy(true); setNotice(null);
    try {
      await api.post(`${ROUTE}/${hold.id}/lift`, { note: note.trim() || null });
      toast.success("Hold lifted.");
      setLifting(false); setNote("");
      onLifted();
    } catch (error) {
      setNotice(privilegedSessionCode(error) === "step_up_required" ? STEP_UP : detailOf(error, "The hold could not be lifted."));
    } finally {
      setBusy(false);
    }
  };
  return (
    <li className="py-4" data-testid={`admin-legal-hold-${hold.id}`} data-status={hold.status}>
      <p className="text-[15px] text-equinesync-graphite">{hold.reference}</p>
      <p className="text-[14px] text-equinesync-graphite/80 break-words">{hold.reason}</p>
      <p className="text-[14px] text-equinesync-graphite/75">{coversWords(hold.scope)}</p>
      <p className="text-[14px] text-equinesync-graphite/75">
        Placed {fmtDateTime(hold.placed_at)}.{hold.lifted_at ? ` Lifted ${fmtDateTime(hold.lifted_at)}.` : ""}
      </p>
      {hold.lift_note && <p className="text-[14px] text-equinesync-graphite/75 break-words">Note: {hold.lift_note}</p>}
      {canLift && hold.status === "active" && !lifting && (
        <button type="button" className={`${QUIET} mt-2`} onClick={() => setLifting(true)} data-testid={`admin-legal-hold-lift-${hold.id}`}>Lift hold</button>
      )}
      {lifting && (
        <form onSubmit={lift} className="mt-2 space-y-2 max-w-xl" data-testid={`admin-legal-hold-lift-form-${hold.id}`}>
          <label className={LABEL}>Note (optional)
            <textarea className={FIELD} rows={2} maxLength={2000} value={note} onChange={(event) => setNote(event.target.value)} />
          </label>
          <div className="flex gap-2">
            <button type="submit" className={BUTTON} disabled={busy} data-testid={`admin-legal-hold-lift-save-${hold.id}`}>Lift this hold</button>
            <button type="button" className={QUIET} disabled={busy} onClick={() => { setLifting(false); setNotice(null); }}>Cancel</button>
          </div>
        </form>
      )}
      {notice && <p role="status" className="text-[14px] text-equinesync-graphite" data-testid={`admin-legal-hold-notice-${hold.id}`}>{notice}</p>}
    </li>
  );
}

function PlaceForm({ onPlaced }) {
  const [form, setForm] = useState(EMPTY);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const set = (key) => (event) => setForm((before) => ({ ...before, [key]: event.target.value }));
  const place = async (event) => {
    event.preventDefault();
    if (busy || !placeReady(form)) return;
    setBusy(true); setNotice(null);
    try {
      await api.post(ROUTE, placeBody(form));
      toast.success("Hold placed.");
      setForm(EMPTY);
      onPlaced();
    } catch (error) {
      setNotice(privilegedSessionCode(error) === "step_up_required" ? STEP_UP : detailOf(error, "The hold could not be placed."));
    } finally {
      setBusy(false);
    }
  };
  const idLabel = { user_id: "Account id", barn_id: "Barn id", record_id: "Record id" }[form.covers];
  return (
    <form onSubmit={place} className="mt-8 space-y-3 max-w-xl" data-testid="admin-legal-hold-place">
      <h2 className="font-display text-lg text-equinesync-graphite">Place a hold</h2>
      <label className={LABEL}>Written notice reference
        <input className={FIELD} maxLength={200} value={form.reference} onChange={set("reference")} />
      </label>
      <label className={LABEL}>Reason
        <textarea className={FIELD} rows={2} maxLength={2000} value={form.reason} onChange={set("reason")} />
      </label>
      <label className={LABEL}>What it covers
        <select className={FIELD} value={form.covers} onChange={set("covers")} data-testid="admin-legal-hold-covers">
          {Object.entries(COVERS).map(([value, label]) => <option key={value} value={value}>{label}</option>)}
        </select>
      </label>
      <label className={LABEL}>{idLabel}
        <input className={FIELD} maxLength={120} value={form.id} onChange={set("id")} />
      </label>
      {form.covers === "record_id" && (
        <label className={LABEL}>Collection (optional)
          <input className={FIELD} maxLength={120} value={form.collection} onChange={set("collection")} />
        </label>
      )}
      <button type="submit" className={BUTTON} disabled={busy || !placeReady(form)} data-testid="admin-legal-hold-place-save">Place hold</button>
      {notice && <p role="status" className="text-[14px] text-equinesync-graphite" data-testid="admin-legal-hold-place-notice">{notice}</p>}
    </form>
  );
}

export default function AdminLegalHolds() {
  const [status, setStatus] = useState("active");
  const [answer, setAnswer] = useState(null);   // null while loading or switched off
  const [err, setErr] = useState(null);
  const asked = useRef(0);
  const load = useCallback(async () => {
    const mine = ++asked.current;
    try {
      const { data } = await api.get(ROUTE, { params: { status } });
      if (mine !== asked.current) return;
      setErr(null);
      setAnswer(data?.screen && Array.isArray(data.holds) ? data : null);
    } catch (error) {
      if (mine === asked.current && !privilegedSessionCode(error)) setErr(detailOf(error, "The holds could not be loaded."));
    }
  }, [status]);
  useEffect(() => { load(); }, [load]);
  if (!answer) return err ? <p role="alert" className="p-6 text-[14px] text-equinesync-graphite" data-testid="admin-legal-holds-error">{err}</p> : null;
  const { holds, screen } = answer;
  return (
    <div className="p-6 max-w-4xl" data-testid="admin-legal-holds">
      <h1 className="font-display text-2xl text-equinesync-graphite">Legal holds</h1>
      <p className="mt-2 text-[14px] text-equinesync-graphite/80 max-w-2xl">
        A hold keeps the records it covers past their retention date until it is lifted. Only a super admin places or lifts one.
      </p>
      <div className="mt-4 flex gap-2" role="group">
        {[["active", "Active"], ["lifted", "Lifted"]].map(([value, label]) => (
          <button key={value} type="button" aria-pressed={status === value} onClick={() => setStatus(value)}
            data-testid={`admin-legal-holds-filter-${value}`}
            className={`px-3 py-1.5 rounded-lg text-[14px] border ${status === value ? "bg-equinesync-action text-equinesync-onAction border-equinesync-action" : "bg-equine-surface text-equinesync-graphite border-equinesync-graphite/20"}`}>
            {label}
          </button>
        ))}
      </div>
      {err && <p role="alert" className="mt-3 text-[14px] text-equinesync-graphite" data-testid="admin-legal-holds-error">{err}</p>}
      {holds.length === 0 ? (
        <p className="mt-4 text-[14px] text-equinesync-graphite/75" data-testid="admin-legal-holds-empty">
          {status === "active" ? "No active holds." : "No lifted holds."}
        </p>
      ) : (
        <ul className="mt-2 divide-y divide-equinesync-graphite/10">
          {holds.map((hold) => <Hold key={hold.id} hold={hold} canLift={screen.can_lift} onLifted={load} />)}
        </ul>
      )}
      {screen.can_place && <PlaceForm onPlaced={load} />}
    </div>
  );
}
