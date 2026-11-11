import React, { useCallback, useEffect, useRef, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { dayLabel, refusal } from "../lib/providerVisits";
import { StatusPill } from "./Primitives";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-46-R009 part C: the departing provider's own view of their handover (the owner side accepts it per horse on the
// horse's page; OwnerHandoverPanel). The server decides everything — this panel only shows what GET
// /service-provider/succession returns and offers Cancel while the handover is open. Every route is 404 while
// PROVIDER_FEATURES omits `succession`, so the panel shows only after a good answer. The START form shows while the
// server offers it (can_start, with succession_naming): the provider names a successor found by their account's email
// and confirmed by name, or names nobody and each owner names one (founder, 8 Nov 2026).
const HANDOVER_STATE = {
  open: ["info", "Open"], handing_over: ["warning", "Taking effect"], handed_over: ["success", "Handed over"],
  cancelled: ["neutral", "Cancelled"],
};
// How each horse's owner has answered. A provider never reads who decided.
const REQUEST_STATE = {
  pending: ["warning", "Waiting for the owner"], accepting: ["info", "Being accepted"], accepted: ["success", "Accepted"],
  naming: ["warning", "Waiting for the owner to name someone"],
  declined: ["neutral", "Declined"], withdrawn: ["neutral", "Withdrawn"], expired: ["neutral", "Expired"],
};

function HandoverCard({ item, busy, saving, notice, onCancel, onClear }) {
  const [asking, setAsking] = useState(false);
  const [tone, label] = HANDOVER_STATE[item.status] || ["neutral", item.status];
  const open = item.status === "open";
  const successor = item.successor_name || "the new provider";
  const named = Boolean(item.successor_user_id);
  useEffect(() => { if (!open) setAsking(false); }, [open]);   // no longer cancellable
  const pending = (item.requests || []).filter((request) => request.status === "pending").length;
  return (
    <li className="border-t border-equine-silver/10 pt-3 first:border-t-0 first:pt-0" data-testid={`provider-succession-${item.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <div className="text-equine-ivory break-words">
            {named ? (open ? `You are handing over to ${successor}` : `Handover to ${successor}`)
              : (open ? "You're leaving. Each owner can name a new provider." : "Handover with no provider named")}
          </div>
          {item.handover_on && <div className="text-[12px] text-equine-inkMuted">Handover date {dayLabel(item.handover_on)}</div>}
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      {item.note && <p className="mt-2 text-[13px] text-equine-ivory whitespace-pre-wrap break-words">{item.note}</p>}
      {(item.requests || []).length > 0 ? (
        <ul className="mt-2 space-y-1.5" data-testid={`provider-succession-requests-${item.id}`}>
          {item.requests.map((request) => {
            const [rtone, rlabel] = REQUEST_STATE[request.status === "pending" && request.needs_name ? "naming" : request.status]
              || ["neutral", request.status];
            return (
              <li key={request.id} className="flex items-center justify-between gap-3 flex-wrap text-[13px]" data-testid={`provider-succession-request-${request.id}`}>
                <span className="text-equine-ivory break-words">{request.horse_name || "A horse"}</span>
                <StatusPill tone={rtone}>{rlabel}</StatusPill>
              </li>
            );
          })}
        </ul>
      ) : (
        <p className="mt-2 text-[12px] text-equine-inkMuted" data-testid={`provider-succession-none-${item.id}`}>No owners were asked about this handover.</p>
      )}
      {notice && <p className="mt-2 text-[13px] text-equine-clay break-words" role="status" data-testid="provider-succession-notice">{notice}</p>}
      {open && !asking && (
        <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => setAsking(true)} data-testid={`provider-succession-cancel-${item.id}`}>Cancel this handover</button>
      )}
      {open && asking && (
        <div className="mt-2 space-y-2" data-testid={`provider-succession-confirm-${item.id}`}>
          <p className="text-[13px] text-equine-ivory">
            {named
              ? (pending > 0
                ? `${pending} request${pending === 1 ? "" : "s"} still waiting will close and can't be accepted. Owners see it as no longer open. Owners who have already accepted keep what they accepted.`
                : "Owners who have already accepted keep what they accepted. This closes the handover.")
              : (pending > 0
                ? `${pending} horse${pending === 1 ? "" : "s"} still waiting for an owner to name someone will close, and owners can't name a provider through this handover any more. A provider an owner already named keeps their access.`
                : "A provider an owner already named keeps their access. This closes the handover.")}
          </p>
          <div className="flex gap-2 flex-wrap">
            <button type="button" className="btn-secondary" disabled={busy} onClick={async () => { if (await onCancel(item)) setAsking(false); }} data-testid={`provider-succession-cancel-yes-${item.id}`}>
              {saving ? "Saving..." : "Yes, cancel it"}
            </button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setAsking(false); onClear(); }}>Keep it</button>
          </div>
        </div>
      )}
    </li>
  );
}

const isoDay = (date) => date.toISOString().slice(0, 10);   // the server's day is UTC
const daysFrom = (day, days) => isoDay(new Date(Date.parse(`${day}T00:00:00Z`) + days * 86400000));

function StartForm({ capture, requestConfig, onStarted }) {
  const [open, setOpen] = useState(false);
  const [naming, setNaming] = useState("name");
  const [email, setEmail] = useState("");
  const [found, setFound] = useState(null);
  const [finding, setFinding] = useState(false);
  const [why, setWhy] = useState(null);
  const [day, setDay] = useState("");
  const [note, setNote] = useState("");
  const [asking, setAsking] = useState(false);
  const [saving, setSaving] = useState(false);
  const [notice, setNotice] = useState(null);
  const lookups = useRef(0);   // only the latest lookup lands
  const today = isoDay(new Date(Date.now()));
  const latest = daysFrom(today, 366);
  const ready = Boolean(day) && day >= today && day <= latest && (naming === "none" || found);
  const close = () => {
    lookups.current += 1;
    setOpen(false); setNaming("name"); setEmail(""); setFound(null); setWhy(null); setFinding(false);
    setDay(""); setNote(""); setAsking(false); setNotice(null);
  };
  const find = async (event) => {
    event.preventDefault();
    const mine = ++lookups.current;
    setFinding(true); setWhy(null); setFound(null);
    try {
      const { data } = await api.post("/service-provider/succession/provider", { email: email.trim() }, requestConfig);
      if (mine === lookups.current) setFound(data);
    } catch (error) {
      if (mine === lookups.current) setWhy(refusal(error, "That couldn't be checked. Try again."));
    } finally {
      if (mine === lookups.current) setFinding(false);
    }
  };
  const start = async () => {
    if (saving) return;
    const current = capture();
    setSaving(true); setNotice(null);
    try {
      await api.post("/service-provider/succession", {
        successor_user_id: naming === "name" ? found.user_id : null, handover_on: day, note: note.trim() || null,
      }, requestConfig);
      if (!current()) return;
      toast.success("Handover started.");
      close();
      await onStarted();
    } catch (error) {
      if (!current()) return;
      setNotice(refusal(error, "That could not be saved. Try again."));
      if ([403, 404, 409].includes(error?.response?.status)) await onStarted();   // what the page offered is out of date
    } finally {
      if (current()) setSaving(false);
    }
  };
  if (!open) {
    return (
      <div className="mb-3" data-testid="provider-succession-start">
        <p className="text-[13px] text-equine-ivory">Stopping work with the horses you hold? You can hand them over. Each horse's owner decides; nothing passes to anyone until an owner agrees.</p>
        <button type="button" className="btn-secondary mt-2" onClick={() => setOpen(true)} data-testid="provider-succession-start-open">Start a handover</button>
      </div>
    );
  }
  const whom = found?.name || "the provider you named";
  return (
    <div className="mb-3 space-y-3 text-[13px] text-equine-ivory" data-testid="provider-succession-start-form">
      <fieldset className="space-y-1">
        <legend className="text-equine-ivory">Who takes over</legend>
        <label className="flex items-center gap-2"><input type="radio" name="succession-naming" checked={naming === "name"} onChange={() => { setNaming("name"); setAsking(false); }} data-testid="provider-succession-start-name" />Name the provider taking over</label>
        <label className="flex items-center gap-2"><input type="radio" name="succession-naming" checked={naming === "none"} onChange={() => { setNaming("none"); setAsking(false); }} data-testid="provider-succession-start-none" />Don't name anyone: each owner can name a provider</label>
      </fieldset>
      {naming === "name" && !found && (
        <form className="space-y-2 max-w-md" onSubmit={find} data-testid="provider-succession-start-find">
          <label className="block" htmlFor="provider-succession-email">Their EquineSync account email</label>
          <input id="provider-succession-email" type="email" className="input block w-full" value={email} maxLength={320}
            onChange={(event) => { lookups.current += 1; setEmail(event.target.value); setWhy(null); setFinding(false); }} />
          {why && <p className="text-equine-clay break-words" role="status" data-testid="provider-succession-start-find-why">{why}</p>}
          <button type="submit" className="btn-secondary" disabled={finding || !email.trim()} data-testid="provider-succession-start-find-go">{finding ? "Checking..." : "Find"}</button>
        </form>
      )}
      {naming === "name" && found && (
        <p data-testid="provider-succession-start-found">
          Handing over to {found.name || "this provider"}.{" "}
          <button type="button" className="underline" onClick={() => { setFound(null); setAsking(false); }}>Use a different email</button>
        </p>
      )}
      <div className="max-w-xs">
        <label className="block" htmlFor="provider-succession-day">Handover date</label>
        <input id="provider-succession-day" type="date" className="input block w-full" min={today} max={latest} value={day}
          onChange={(event) => { setDay(event.target.value); setAsking(false); }} data-testid="provider-succession-start-day" />
      </div>
      <div className="max-w-xl">
        <label className="block" htmlFor="provider-succession-note">A note for owners (optional)</label>
        <textarea id="provider-succession-note" className="input block w-full" rows={3} maxLength={2000} value={note}
          onChange={(event) => setNote(event.target.value)} data-testid="provider-succession-start-note" />
      </div>
      {notice && <p className="text-equine-clay break-words" role="status" data-testid="provider-succession-start-notice">{notice}</p>}
      {!asking ? (
        <div className="flex gap-2 flex-wrap">
          <button type="button" className="btn-secondary" disabled={!ready} onClick={() => setAsking(true)} data-testid="provider-succession-start-continue">Continue</button>
          <button type="button" className="btn-secondary" onClick={close}>Not now</button>
        </div>
      ) : (
        <div className="space-y-2" data-testid="provider-succession-start-confirm">
          <p>
            {naming === "name"
              ? `The owner of each horse you hold is asked to accept ${whom}. Nothing passes to them until an owner accepts.`
              : "The owner of each horse you hold is told you're leaving and can name a new provider, now or later."}
            {` Your own access to those horses is set to end on ${dayLabel(day)}. Access through a practice isn't changed.`}
          </p>
          <div className="flex gap-2 flex-wrap">
            <button type="button" className="btn-secondary" disabled={saving} onClick={start} data-testid="provider-succession-start-yes">{saving ? "Saving..." : "Yes, start it"}</button>
            <button type="button" className="btn-secondary" disabled={saving} onClick={() => setAsking(false)}>Back</button>
          </div>
        </div>
      )}
    </div>
  );
}

export default function ProviderSuccessionPanel() {
  const [items, setItems] = useState(null);
  const [canStart, setCanStart] = useState(false);
  const [acting, setActing] = useState(null);
  const [notice, setNotice] = useState(null);
  const [failed, setFailed] = useState(false);
  const { capture, requestConfig } = useOperationalContext(() => { setItems(null); setCanStart(false); setNotice(null); });

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get("/service-provider/succession", requestConfig);
      if (current()) { setItems(data?.items || []); setCanStart(Boolean(data?.can_start)); setFailed(false); }
    } catch (error) {
      if (!current()) return;
      if ([403, 404].includes(error?.response?.status)) { setItems(null); setCanStart(false); setFailed(false); }   // off, or not a provider
      else setFailed(true);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  const cancel = async (item) => {
    if (acting) return false;
    const current = capture();
    setActing(item.id); setNotice(null);
    try {
      await api.post(`/service-provider/succession/${encodeURIComponent(item.id)}/cancel`, {}, requestConfig);
      if (!current()) return false;
      toast.success("Handover cancelled.");
      await load();
      return true;
    } catch (error) {
      if (!current()) return false;
      setNotice({ id: item.id, text: refusal(error, "That could not be saved. Try again.") });
      if ([403, 404, 409].includes(error?.response?.status)) await load();   // what the page offered is out of date
      return false;
    } finally {
      if (current()) setActing(null);
    }
  };

  const ready = Boolean(items?.length) || canStart;
  if (failed && !ready) {
    return (
      <section data-testid="provider-succession-failed" className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 mb-10">
        <p className="text-[13px] text-equine-ivory">Your handovers couldn't be loaded.</p>
        <button type="button" className="btn-secondary mt-2" onClick={() => load()}>Try again</button>
      </section>
    );
  }
  if (!ready) return null;
  return (
    <section data-testid="provider-succession" className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 mb-10">
      <div className="label-eyebrow mb-2">Your handover</div>
      {canStart && <StartForm capture={capture} requestConfig={requestConfig} onStarted={load} />}
      {items.some((item) => item.status !== "cancelled") && <p className="text-[12px] text-equine-inkMuted mb-3">Each horse's owner decides on their own horse's page. Nothing passes to anyone until an owner agrees.</p>}
      {failed && (
        <p className="mb-2 text-[13px] text-equine-clay" data-testid="provider-succession-stale">
          This may be out of date. <button type="button" className="underline" onClick={() => load()}>Try again</button>
        </p>
      )}
      <ul className="space-y-3">
        {items.map((item) => (
          <HandoverCard key={item.id} item={item} busy={acting !== null} saving={acting === item.id}
            notice={notice?.id === item.id ? notice.text : null} onCancel={cancel} onClear={() => setNotice(null)} />
        ))}
      </ul>
    </section>
  );
}
