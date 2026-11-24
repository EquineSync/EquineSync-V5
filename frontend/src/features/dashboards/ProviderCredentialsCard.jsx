import React, { useCallback, useEffect, useRef, useState } from "react";
import { BadgeCheck } from "lucide-react";
import { toast } from "sonner";
import { api, fmtDate } from "../../lib/api";
import { Card, StatusPill } from "../../components/Primitives";
import { useOperationalContext } from "../../hooks/useOperationalRecovery";

// FF-27-R002: a provider claims a credential and follows its review. A claim
// verifies nothing: a platform reviewer checks it by hand against the licensing
// authority. Every route is 404 while PROVIDER_FEATURES omits `credentials`, so
// the card stays away until the server answers.
const ROUTE = "/service-provider/credentials";
const KINDS = [
  ["veterinary_license", "Veterinary license"],
  ["farrier_certification", "Farrier certification"],
  ["professional_license", "Professional license"],
  ["certification", "Certification"],
];
const KIND_LABEL = Object.fromEntries(KINDS);
const STATUS = {
  pending: ["warning", "Waiting for review"],
  verified: ["success", "Verified"],
  verified_restricted: ["warning", "Verified, with restrictions"],
  expired: ["critical", "Expired"],
  suspended: ["critical", "Suspended"],
  revoked: ["critical", "Revoked"],
  rejected: ["neutral", "Not verified"],
  withdrawn: ["neutral", "Withdrawn"],
};
// The reviewer's reason the provider may read, for a credential that ended badly.
const SHOW_REASON = ["rejected", "suspended", "revoked"];
const reasonOf = (row) => (SHOW_REASON.includes(row.effective_status)
  ? [...(row.history || [])].reverse().find((entry) => entry.reason)?.reason
  : null);
// The server's own words when it gave any; never a transport message.
const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
};
const EMPTY = { kind: KINDS[0][0], credential_label: "", issuer: "", jurisdiction: "", license_number: "", claimed_expires_at: "" };
const FIELD = "w-full rounded-lg border border-equine-graphite/40 bg-transparent px-3 py-2 text-sm text-equine-ink";

export default function ProviderCredentialsCard() {
  const [items, setItems] = useState(null);
  const [available, setAvailable] = useState(false);
  const [failed, setFailed] = useState(false);
  const [form, setForm] = useState(EMPTY);
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const [withdrawing, setWithdrawing] = useState(null);
  const loaded = useRef(false);   // the card shows only after the server has answered once
  const { capture, requestConfig } = useOperationalContext(() => { setItems(null); setAvailable(false); loaded.current = false; });

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get(ROUTE, requestConfig);
      if (!current()) return;
      loaded.current = true;
      setItems(data?.items || []); setAvailable(true); setFailed(false);
    } catch (error) {
      if (!current()) return;
      const status = error?.response?.status;
      if (status === 404 || status === 403) { loaded.current = false; setAvailable(false); return; }   // switched off, or not a provider
      // A failed first load says nothing about the switch, so the card stays away; a later one says so.
      if (loaded.current) setFailed(true);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  const set = (key) => (event) => setForm((before) => ({ ...before, [key]: event.target.value }));

  const submit = async (event) => {
    event.preventDefault();
    if (busy) return;
    const current = capture();
    setBusy(true); setNotice(null);
    try {
      await api.post(ROUTE, {
        kind: form.kind,
        credential_label: form.credential_label.trim(),
        issuer: form.issuer.trim(),
        jurisdiction: form.jurisdiction.trim(),
        license_number: form.license_number.trim(),
        claimed_expires_at: form.claimed_expires_at || null,
      }, requestConfig);
      if (!current()) return;
      setForm(EMPTY);
      toast.success("Sent for review. A reviewer checks it with the licensing authority.");
      await load();
    } catch (error) {
      if (current()) setNotice(refusal(error, "The credential could not be sent. Check the details and try again."));
    } finally {
      if (current()) setBusy(false);
    }
  };

  const withdraw = async (id) => {
    if (withdrawing) return;
    const current = capture();
    setWithdrawing(id);
    try {
      await api.post(`${ROUTE}/${id}/withdraw`, {}, requestConfig);
      if (current()) await load();
    } catch (error) {
      if (!current()) return;
      if (error?.response?.status === 409) {   // it changed: show what is true now
        toast.error("This credential has changed. Here's where it stands now.");
        await load();
      } else {
        toast.error("The credential could not be withdrawn. Try again.");
      }
    } finally {
      if (current()) setWithdrawing(null);
    }
  };

  if (!available) return null;
  const ready = form.credential_label.trim() && form.issuer.trim() && form.jurisdiction.trim().length >= 2 && form.license_number.trim();
  return (
    <Card hover={false} className="mb-10" data-testid="provider-credentials">
      <div className="flex items-center gap-2 mb-2">
        <BadgeCheck className="w-4 h-4 text-equine-lilac" />
        <h2 className="font-display text-2xl text-equine-ink">Credentials</h2>
      </div>
      <p className="text-sm text-equine-inkMuted mb-5">
        Add your license or certification. A reviewer checks each one by hand with the licensing authority before it shows as verified.
      </p>
      {failed && (
        <p className="text-sm text-equine-clay mb-4" data-testid="provider-credentials-failed">
          Your credentials could not be loaded. <button type="button" className="underline" onClick={load}>Try again</button>
        </p>
      )}
      {items?.length === 0 && !failed && (
        <p className="text-sm text-equine-inkMuted mb-4" data-testid="provider-credentials-empty">No credentials on record yet.</p>
      )}
      <ul className="space-y-3 mb-6">
        {(items || []).map((row) => {
          const [tone, label] = STATUS[row.effective_status] || ["neutral", row.effective_status];
          return (
            <li key={row.id} className="border border-equine-graphite/30 rounded-lg p-3" data-testid={`provider-credential-${row.id}`}>
              <div className="flex items-center justify-between gap-3 flex-wrap">
                <div className="text-sm text-equine-ink break-words min-w-0">{row.credential_label}</div>
                <StatusPill tone={tone}>{label}</StatusPill>
              </div>
              <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">
                {[KIND_LABEL[row.kind] || row.kind, row.issuer, row.jurisdiction].filter(Boolean).join(" · ")}
              </div>
              {row.effective_status === "pending" && (row.waiting_since || row.created_at) && (
                <div className="text-[12.5px] text-equine-inkMuted mt-1" data-testid={`provider-credential-waiting-${row.id}`}>
                  Waiting for review since {fmtDate(row.waiting_since || row.created_at)}
                </div>
              )}
              {row.expires_at && <div className="text-[12.5px] text-equine-inkMuted mt-1">Expires {fmtDate(row.expires_at)}</div>}
              {(row.restrictions || []).length > 0 && (
                <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">Restrictions: {row.restrictions.join(", ")}</div>
              )}
              {reasonOf(row) && <div className="text-[12.5px] text-equine-inkMuted mt-1 break-words">Reason: {reasonOf(row)}</div>}
              {row.status === "pending_review" && (
                <button type="button" className="text-[12.5px] underline text-equine-inkMuted mt-2" disabled={Boolean(withdrawing)} onClick={() => withdraw(row.id)} data-testid={`provider-credential-withdraw-${row.id}`}>
                  Withdraw
                </button>
              )}
            </li>
          );
        })}
      </ul>
      <form onSubmit={submit} className="grid gap-3 sm:grid-cols-2" data-testid="provider-credential-form">
        <label className="text-[12.5px] text-equine-inkMuted">Type
          <select className={FIELD} value={form.kind} onChange={set("kind")}>
            {KINDS.map(([value, label]) => <option key={value} value={value}>{label}</option>)}
          </select>
        </label>
        <label className="text-[12.5px] text-equine-inkMuted">Name of the credential
          <input className={FIELD} maxLength={120} value={form.credential_label} onChange={set("credential_label")} />
        </label>
        <label className="text-[12.5px] text-equine-inkMuted">Licensing authority
          <input className={FIELD} maxLength={200} value={form.issuer} onChange={set("issuer")} />
        </label>
        <label className="text-[12.5px] text-equine-inkMuted">State or jurisdiction
          <input className={FIELD} maxLength={40} value={form.jurisdiction} onChange={set("jurisdiction")} />
        </label>
        <label className="text-[12.5px] text-equine-inkMuted">License or certificate number
          <input className={FIELD} maxLength={80} autoComplete="off" value={form.license_number} onChange={set("license_number")} />
        </label>
        <label className="text-[12.5px] text-equine-inkMuted">Expiry date (optional)
          <input className={FIELD} type="date" max="9999-12-31" value={form.claimed_expires_at} onChange={set("claimed_expires_at")} />
        </label>
        {notice && <p className="text-sm text-equine-clay sm:col-span-2" data-testid="provider-credential-notice">{notice}</p>}
        <div className="sm:col-span-2">
          <button type="submit" className="btn-primary" disabled={!ready || busy} data-testid="provider-credential-submit">
            {busy ? "Sending..." : "Send for review"}
          </button>
        </div>
      </form>
    </Card>
  );
}
