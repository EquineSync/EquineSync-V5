// FF-07-R002 slice S: the owner's approval to take a leased horse to a show (founder, 3 Nov 2026). The lessee asks for
// one show and may withdraw; only the owner approves (choosing email, phone or no contact for the show organizer, and
// agreeing to the disclosure when one is shared), declines or revokes; barn management reads. Nothing is sent to any
// organizer from here: an approval shows the owner's chosen contact so the lessee can pass it on. The backend decides everything; this panel only
// asks and shows. It hides itself while the feature is off or the viewer may not see the requests.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useAuth } from "../context/AuthContext";
import { StatusPill } from "./Primitives";

const STATUS_TONE = { requested: "warning", approved: "success" };
const STATUS_LABEL = {
  requested: "waiting for the owner", approved: "approved", declined: "declined", revoked: "approval withdrawn",
  withdrawn: "withdrawn", lease_ended: "closed: the lease ended",
};
const OPEN = ["requested", "approved"];

const detailText = (err, fallback) => {
  const detail = err?.response?.data?.detail;
  if (typeof detail === "string") return detail;
  return detail?.message || fallback;
};

// Yesterday on the viewer's calendar: the barn's day may lag the viewer's by up to a day, and the server (on the
// barn's clock) refuses a revoke once the show is over, so the button stays until the show is surely past.
const lastPossibleShowDay = () => {
  const d = new Date();
  d.setDate(d.getDate() - 1);   // a calendar day back, whatever the clock change
  return `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")}`;
};

const fmtDates = (show) => (show?.starts_on === show?.ends_on ? show?.starts_on : `${show?.starts_on} to ${show?.ends_on}`);

export default function ShowApprovalsPanel({ horseId, className = "" }) {
  const { user } = useAuth();
  const [items, setItems] = useState(null);
  const [hidden, setHidden] = useState(false);
  const [loadError, setLoadError] = useState(false);
  const [meta, setMeta] = useState({ owner: false, canRequest: false, wording: "" });
  const [busy, setBusy] = useState(false);
  const [form, setForm] = useState({ name: "", starts_on: "", ends_on: "", location: "", note: "" });
  // The approval being confirmed: the owner reads the disclosure, agrees and picks the contact shared.
  const [confirming, setConfirming] = useState(null);
  const [agreed, setAgreed] = useState(false);
  const [contactKind, setContactKind] = useState("email");
  // One id per request attempt: a retried submit is safe, and a new attempt is never read as an earlier request.
  const attempt = useRef(null);
  const freshAttempt = () => { attempt.current = `sa-${user?.id || "u"}-${Date.now()}-${Math.random().toString(36).slice(2, 10)}`; };
  if (attempt.current === null) freshAttempt();

  const load = useCallback(() => api.get(`/horses/${horseId}/show-approvals`)
    .then((r) => {
      setItems(r.data?.items || []);
      setMeta({ owner: r.data?.viewer_is_owner === true, canRequest: r.data?.can_request === true,
                wording: r.data?.disclosure_wording || "" });
      setLoadError(false);
    })
    .catch((err) => { if ([403, 404].includes(err?.response?.status)) setHidden(true); else { setLoadError(true); setItems([]); } }),
  [horseId]);
  useEffect(() => { load(); }, [load]);

  if (hidden || items === null) return null;

  const set = (key) => (e) => { setForm((f) => ({ ...f, [key]: e.target.value })); freshAttempt(); };

  const ask = async (e) => {
    e.preventDefault();
    if (!form.name.trim() || !form.starts_on) { toast.error("Name the show and its first day."); return; }
    setBusy(true);
    try {
      await api.post(`/horses/${horseId}/show-approvals`, {
        name: form.name.trim(), starts_on: form.starts_on, ends_on: form.ends_on || form.starts_on,
        location: form.location.trim() || null, note: form.note.trim() || null, request_id: attempt.current,
      });
      freshAttempt();
      toast.success("Asked; the owner is told.");
      setForm({ name: "", starts_on: "", ends_on: "", location: "", note: "" });
      await load();
    } catch (err) {
      toast.error(detailText(err, "Could not ask for the show."));
    } finally {
      setBusy(false);
    }
  };

  const act = async (row, path, body, done) => {
    setBusy(true);
    try {
      await api.post(`/horses/${horseId}/show-approvals/${row.id}/${path}`, body);
      toast.success(done);
      setConfirming(null);
      await load();
    } catch (err) {
      toast.error(detailText(err, "Could not update the request."));
    } finally {
      setBusy(false);
    }
  };

  const row = (item) => {
    const mine = item.lessee_user_id === user?.id;
    const name = item.show?.name || "Show";
    return (
      <li key={item.id} className="rounded border border-equine-hairline p-2 text-[13px]" data-testid={`show-approval-${item.id}`}>
        <div className="flex flex-wrap items-center justify-between gap-2">
          <span>{name} · {fmtDates(item.show)}{item.show?.location ? ` · ${item.show.location}` : ""}</span>
          <StatusPill tone={STATUS_TONE[item.status] || "neutral"}>{STATUS_LABEL[item.status] || item.status}</StatusPill>
        </div>
        {item.note && <div className="text-[12px] mt-1">{item.note}</div>}
        {item.decline_reason && <div className="text-[12px] mt-1">Owner's reason: {item.decline_reason}</div>}
        {item.organizer_contact && (
          <div className="text-[12px] mt-1" data-testid={`show-approval-contact-${item.id}`}>
            For the show organizer: {item.organizer_contact.name} · {item.organizer_contact.value || `no ${item.organizer_contact.kind} on the owner's account`}
          </div>
        )}
        <div className="mt-1 flex flex-wrap gap-3 text-[12px]">
          {meta.owner && item.status === "requested" && confirming !== item.id && <>
            <button type="button" className="underline" disabled={busy} data-testid={`show-approval-approve-${item.id}`}
              aria-label={`Approve ${name}`} onClick={() => { setConfirming(item.id); setAgreed(false); }}>Approve</button>
            <button type="button" className="underline" disabled={busy} data-testid={`show-approval-decline-${item.id}`}
              aria-label={`Decline ${name}`}
              onClick={() => act(item, "decide", { approve: false }, "Declined; the lessee is told.")}>Decline</button>
          </>}
          {meta.owner && item.status === "approved" && String(item.show?.ends_on || "") >= lastPossibleShowDay() && (
            <button type="button" className="underline" disabled={busy} data-testid={`show-approval-revoke-${item.id}`}
              aria-label={`Withdraw the approval for ${name}`}
              onClick={() => act(item, "revoke", {}, "Approval withdrawn; the lessee is told.")}>Withdraw approval</button>
          )}
          {mine && OPEN.includes(item.status) && (
            <button type="button" className="underline" disabled={busy} data-testid={`show-approval-withdraw-${item.id}`}
              aria-label={`Withdraw the request for ${name}`}
              onClick={() => act(item, "withdraw", undefined, "Withdrawn; the owner is told.")}>Withdraw</button>
          )}
        </div>
        {confirming === item.id && (
          <div className="mt-2 rounded border border-equine-hairline p-2 text-[12px]" data-testid="show-approval-confirm">
            <p>{meta.wording}</p>
            <fieldset className="flex gap-3 mt-1">
              <legend className="sr-only">Contact to share</legend>
              {["email", "phone", "none"].map((kind) => (
                <label key={kind} className="flex items-center gap-1">
                  <input type="radio" name={`contact-${item.id}`} value={kind} checked={contactKind === kind}
                    onChange={() => setContactKind(kind)} data-testid={`show-approval-contact-${kind}`} />
                  {{ email: "My email", phone: "My phone", none: "Share no contact" }[kind]}
                </label>
              ))}
            </fieldset>
            {contactKind !== "none" && (
              <label className="flex items-center gap-2 mt-1">
                <input type="checkbox" checked={agreed} onChange={(e) => setAgreed(e.target.checked)} data-testid="show-approval-agree" />
                I agree that this show's organizer receives my name and the contact I chose.
              </label>
            )}
            <div className="mt-1 flex gap-3">
              <button type="button" className="underline" disabled={busy || (contactKind !== "none" && !agreed)}
                data-testid="show-approval-confirm-approve"
                onClick={() => act(item, "decide", contactKind === "none" ? { approve: true, contact_kind: "none" }
                  : { approve: true, agree_disclosure: true, contact_kind: contactKind }, "Approved; the lessee is told.")}>
                Approve the show</button>
              <button type="button" className="underline" disabled={busy} onClick={() => setConfirming(null)}>Not now</button>
            </div>
          </div>
        )}
      </li>
    );
  };

  const open = items.filter((i) => OPEN.includes(i.status));
  const closed = items.filter((i) => !OPEN.includes(i.status));

  return (
    <div className={className} data-testid="show-approvals-panel">
      <div className="label-eyebrow mb-2">Shows</div>
      {meta.canRequest && (
        <form onSubmit={ask} className="flex flex-wrap items-end gap-2 mb-3 text-[13px]" data-testid="show-approval-form">
          <label className="flex flex-col flex-1 min-w-[160px]">
            <span className="text-[12px]">Show</span>
            <input value={form.name} maxLength={200} disabled={busy} onChange={set("name")}
              className="border rounded px-2 py-1" data-testid="show-approval-name" />
          </label>
          <label className="flex flex-col">
            <span className="text-[12px]">First day</span>
            <input type="date" value={form.starts_on} disabled={busy} onChange={set("starts_on")}
              className="border rounded px-2 py-1" data-testid="show-approval-starts" />
          </label>
          <label className="flex flex-col">
            <span className="text-[12px]">Last day</span>
            <input type="date" value={form.ends_on} disabled={busy} onChange={set("ends_on")}
              className="border rounded px-2 py-1" data-testid="show-approval-ends" />
          </label>
          <label className="flex flex-col flex-1 min-w-[140px]">
            <span className="text-[12px]">Place (optional)</span>
            <input value={form.location} maxLength={300} disabled={busy} onChange={set("location")}
              className="border rounded px-2 py-1" data-testid="show-approval-location" />
          </label>
          <label className="flex flex-col flex-1 min-w-[160px]">
            <span className="text-[12px]">Note (optional)</span>
            <input value={form.note} maxLength={500} disabled={busy} onChange={set("note")}
              className="border rounded px-2 py-1" data-testid="show-approval-note" />
          </label>
          <button type="submit" disabled={busy} className="underline" data-testid="show-approval-submit">Ask the owner</button>
        </form>
      )}
      {loadError && <p role="alert" className="text-[12px]">Show requests could not be loaded. <button type="button" className="underline" onClick={load}>Try again</button></p>}
      {!loadError && items.length === 0 && <p className="text-[12px]">No show requests yet.</p>}
      {open.length > 0 && <ul className="space-y-2" data-testid="show-approvals-open">{open.map(row)}</ul>}
      {closed.length > 0 && (
        <details className="mt-3 text-[12px]">
          <summary>Earlier requests ({closed.length})</summary>
          <ul className="space-y-2 mt-2" data-testid="show-approvals-closed">{closed.map(row)}</ul>
        </details>
      )}
    </div>
  );
}
