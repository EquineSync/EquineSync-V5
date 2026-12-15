// FF-45-R005: a person's own testimonial consents, and a guardian's for a minor they're linked to. It sits on
// Settings, where a signed-in person manages their own things, and Settings is a page the payment gate always lets
// through (lib/paymentGatePaths.js), so revoking is never behind a payment step; the server keeps these routes outside
// the facility gate for the same reason. GET /me/testimonial-consents is 404 while PROVIDER_FEATURES omits
// `testimonial_consents`, so the card shows only after a good answer with something in it. The bell notice a guardian
// gets links to /me/testimonial-consents, which App.js sends here.
import React, { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { toast } from "sonner";
import { useAuth } from "../context/AuthContext";
import { activeBarn, api, fmtDate } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { CHANNEL_LABEL, MEDIUM_LABEL, STATUS_LABEL, detailOf, incentiveWords, named, unclearAnswer } from "../lib/testimonialConsents";
import { Card, StatusPill } from "./Primitives";

export const ANCHOR = "testimonial-consents";
const TONE = { requested: "info", active: "success" };
const FIELD = "mt-1 w-full rounded-lg border border-equine-graphite/40 bg-transparent px-3 py-2 text-sm";

export default function TestimonialConsentsCard({ className = "mt-6" }) {
  const { user } = useAuth() || {};
  // The same identity useOperationalContext keeps (hooks/useOperationalRecovery.js): a change of person, barn, role or
  // platform role mounts a fresh card that reads again, instead of leaving this one locked.
  const identity = [user?.id, activeBarn?.get?.() || user?.barn_id || user?.primary_barn_id || null, user?.role, user?.platform_role];
  return <TestimonialConsentsWorkspace key={JSON.stringify(identity)} className={className} />;
}

function TestimonialConsentsWorkspace({ className }) {
  const [items, setItems] = useState(null);
  const { capture, requestConfig } = useOperationalContext(() => setItems(null));
  const { hash } = useLocation();

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get("/me/testimonial-consents", requestConfig);
      if (current()) setItems(Array.isArray(data?.items) ? data.items : null);
    } catch (error) {
      // Off (404) or refused: nothing to show. A blip leaves what is shown as it was.
      if (current() && [403, 404].includes(error?.response?.status)) setItems(null);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  const shown = Boolean(items && items.length);
  useEffect(() => {
    if (shown && hash === `#${ANCHOR}`) document.getElementById(ANCHOR)?.scrollIntoView?.({ block: "start" });
  }, [shown, hash]);

  if (!shown) return null;
  const saved = (row) => setItems((before) => (before || []).map((item) => (item.id === row.id ? row : item)));
  return (
    <Card className={className} id={ANCHOR} data-testid="testimonial-consents-card">
      <h2 className="font-display text-2xl">Testimonial consents</h2>
      <p className="mt-2 text-sm text-equine-inkMuted">
        Each request names the exact words, how and where they may be used, who for, and until when. It is in force
        only once the person it's about has signed it and, for a minor, one guardian has also authorized it. It can be
        revoked at any time. No payment or credit can be offered for a testimonial. Nothing is published from this page.
      </p>
      <ul className="mt-5 space-y-4">
        {items.map((item) => (
          <Consent key={item.id} item={item} capture={capture} requestConfig={requestConfig} onSaved={saved} onReload={load} />
        ))}
      </ul>
    </Card>
  );
}

const Fact = ({ label, children }) => (
  <div>
    <dt className="text-[11px] uppercase tracking-[0.16em] text-equine-inkMuted">{label}</dt>
    <dd className="break-words">{children || "—"}</dd>
  </div>
);

function Consent({ item, capture, requestConfig, onSaved, onReload }) {
  const [typed, setTyped] = useState("");
  const [confirming, setConfirming] = useState(null);   // "decline" or "revoke"
  const [reason, setReason] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const gate = useRef(false);
  const guardian = item.your_role === "guardian";
  const child = item.subject_name || "your child";
  const mark = item.your_mark;
  const waiting = item.status === "requested";
  const canSign = waiting && !mark;
  // The server lets the person or any current guardian revoke a waiting request as well as an active one. A guardian
  // can't see another guardian's authorization (each mark stays its own), and the notice a guardian gets says they can
  // revoke, so a guardian is offered Revoke on every waiting request; the person once anyone has signed.
  const canRevoke = item.status === "active" || (waiting && (guardian || Boolean(mark) || Boolean(item.other_party_signed)));

  const send = async (action, body, done) => {
    if (gate.current) return;
    gate.current = true;
    const current = capture();
    setBusy(true); setNotice(null);
    try {
      const { data } = await api.post(`/me/testimonial-consents/${encodeURIComponent(item.id)}/${action}`, body, requestConfig);
      if (!current()) return;
      setTyped(""); setReason(""); setConfirming(null);
      if (data?.id === item.id) onSaved(data); else await onReload();
      toast.success(done(data));
    } catch (error) {
      if (!current()) return;
      if (unclearAnswer(error)) {
        setNotice("We couldn't confirm whether that was saved. It has been reloaded: check where it stands before trying again.");
        await onReload();
      } else {
        setNotice(detailOf(error, "That could not be saved."));
        if ([404, 409].includes(error.response.status)) await onReload();
      }
    } finally {
      if (current()) { gate.current = false; setBusy(false); }
    }
  };

  const sign = (event) => {
    event.preventDefault();
    if (!typed.trim()) return;
    send("sign", { terms_hash: item.terms_hash, typed_name: typed.trim() },
      (row) => `${guardian ? "Authorized" : "Signed"}.${row?.status === "active" ? " It is active now." : ""}`);
  };
  const finish = (event) => {
    event.preventDefault();
    send(confirming, { reason: reason.trim() || null }, () => (confirming === "decline" ? "Declined." : "Revoked."));
  };

  return (
    <li className="rounded-lg border border-equine-graphite/40 p-4" data-testid={`testimonial-consent-${item.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <h3 className="font-medium break-words">{guardian ? `${child}'s testimonial` : "Your testimonial"}</h3>
        <StatusPill tone={TONE[item.status] || "neutral"} data-testid={`testimonial-consent-status-${item.id}`}>
          {STATUS_LABEL[item.status] || item.status}
        </StatusPill>
      </div>
      <blockquote className="mt-3 whitespace-pre-wrap break-words border-l-2 border-equine-graphite/40 pl-3">{item.testimonial}</blockquote>
      <dl className="mt-3 grid gap-3 sm:grid-cols-2 text-sm">
        <Fact label="Used as">{named(item.media, MEDIUM_LABEL)}</Fact>
        <Fact label="Used on">{named(item.channels, CHANNEL_LABEL)}</Fact>
        <Fact label="Audience">{item.audience}</Fact>
        <Fact label="Ends">{fmtDate(item.ends_on)}</Fact>
        <Fact label="Incentive">{incentiveWords(item.incentive)}</Fact>
      </dl>
      {guardian ? (
        <p className="mt-3 text-sm text-equine-inkMuted" data-testid={`testimonial-consent-minor-${item.id}`}>
          You're asked as {child}'s guardian. A minor's testimonial can be used only with the minor's own signature and
          one guardian's authorization. Only a guardian with media-release permission for {child} can authorize it; any
          of {child}'s current guardians can decline or revoke it.
        </p>
      ) : waiting && (
        <p className="mt-3 text-sm text-equine-inkMuted">If you are a minor, a guardian must also authorize it before it is active.</p>
      )}
      {mark && (
        <p className="mt-3 text-sm" data-testid={`testimonial-consent-mark-${item.id}`}>
          You {guardian ? "authorized" : "signed"} as "{mark.typed_name}" on {fmtDate(mark.at)}.
          {waiting && " It isn't active yet. A minor's testimonial needs both the minor's signature and a guardian's authorization."}
        </p>
      )}
      {item.other_party_signed && (
        <p className="mt-2 text-sm">{guardian ? `${child} has signed.` : "A guardian has authorized it."}</p>
      )}
      {canSign && !confirming && (
        <form onSubmit={sign} className="mt-4" data-testid={`testimonial-consent-sign-${item.id}`}>
          <label className="block text-sm text-equine-inkMuted">Type your name to {guardian ? "authorize" : "sign"} these exact terms
            <input className={FIELD} maxLength={200} autoComplete="name" value={typed} onChange={(event) => setTyped(event.target.value)} />
          </label>
          <p className="mt-1 text-xs text-equine-inkMuted">
            Your account, your account's name and the time are recorded with what you type.
            {guardian && ` ${child}'s other guardians get a notice in EquineSync when you authorize it; it doesn't name you.`}
          </p>
          <div className="mt-3 flex gap-2 flex-wrap">
            <button type="submit" className="btn-primary" disabled={!typed.trim() || busy} data-testid={`testimonial-consent-sign-submit-${item.id}`}>
              {busy ? "Saving..." : guardian ? "Authorize" : "Sign"}
            </button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setConfirming("decline"); setNotice(null); }}
              data-testid={`testimonial-consent-decline-${item.id}`}>Decline</button>
          </div>
        </form>
      )}
      {canRevoke && !confirming && (
        <button type="button" className="btn-secondary mt-4" disabled={busy} onClick={() => { setConfirming("revoke"); setNotice(null); }}
          data-testid={`testimonial-consent-revoke-${item.id}`}>Revoke</button>
      )}
      {confirming && (
        <form onSubmit={finish} className="mt-4" data-testid={`testimonial-consent-confirm-${item.id}`}>
          <p className="text-sm">
            {confirming === "decline"
              ? "Declining is final for this request: it can't be signed afterwards."
              : "Revoking ends this consent, whoever has signed it. It is final: it can't be signed again."}
          </p>
          <label className="mt-2 block text-sm text-equine-inkMuted">Reason (optional)
            <textarea className={FIELD} rows={2} maxLength={1000} value={reason} onChange={(event) => setReason(event.target.value)} />
          </label>
          <div className="mt-3 flex gap-2 flex-wrap">
            <button type="submit" className="btn-primary" disabled={busy} data-testid={`testimonial-consent-confirm-submit-${item.id}`}>
              {busy ? "Saving..." : confirming === "decline" ? "Decline" : "Revoke"}
            </button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setConfirming(null); setReason(""); }}>Keep it</button>
          </div>
        </form>
      )}
      {notice && <p className="mt-3 text-sm text-equine-ink break-words" role="status" data-testid={`testimonial-consent-notice-${item.id}`}>{notice}</p>}
    </li>
  );
}
