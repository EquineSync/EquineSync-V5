import React, { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { toast } from "sonner";
import { api } from "../lib/api";
import { dayLabel, refusal } from "../lib/providerVisits";
import { StatusPill } from "./Primitives";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-46-R009 part C: a provider handing over, on the horse's page, for the owner side to accept or decline. The server
// says who may answer (can_decide on each request) and what accepting gives; this panel only shows it. Handover
// notices link here (#provider-handover). The route is 404 while PROVIDER_FEATURES omits `succession`. A provider may
// leave without naming anyone (founder, 8 Nov 2026; succession_naming): the owner side then names one, now or later
// (NamingRow), confirming by name what they found by email, before anything is sent.
const STATE = {
  pending: ["warning", "Waiting for a decision"], accepting: ["info", "Being accepted"], accepted: ["success", "Accepted"],
  declined: ["neutral", "Declined"], withdrawn: ["neutral", "No longer open"], expired: ["neutral", "Expired"],
};
// An instant, unlike a day: the request closes at this time wherever the reader is, so it's shown in their own time.
export const closesAt = (at) => new Date(at).toLocaleString(undefined, { month: "short", day: "numeric", year: "numeric", hour: "numeric", minute: "2-digit" });
const decidedOn = (at) => new Date(at).toLocaleDateString(undefined, { month: "short", day: "numeric", year: "numeric" });

// Why nobody is named yet. A provider who named someone who owns the horse, or the only person deciding for it, still
// leaves: the horse isn't handed to them (lead, 9 Nov 2026), and the page says so, as the notice did.
function notHanded(item, horse) {
  if (item.not_handed_as && item.named_you) {
    return item.not_handed_as === "owner"
      ? `They named you, and you own ${horse}, so it isn't handed to you.`
      : `They named you, and you decide for ${horse}, so it isn't handed to you.`;
  }
  if (item.not_handed_as === "owner") return `They named a co-owner of ${horse}, so it isn't handed to them.`;
  if (item.not_handed_as) return `They named someone who decides for ${horse}, so it isn't handed to them.`;   // a minor's guardian
  return `They haven't named anyone to take over ${horse}.`;
}

function Terms({ item }) {
  const successor = item.successor_name || "The new provider";
  return (
    <div className="mt-2 space-y-2 text-[13px] text-equine-ivory" data-testid={`owner-handover-terms-${item.id}`}>
      <div>
        <div>If it's accepted, {successor} gets:</div>
        <ul className="list-disc pl-5">{item.successor_gets.map((line) => <li key={line}>{line}</li>)}</ul>
      </div>
      <div>
        <div>They don't get:</div>
        <ul className="list-disc pl-5">{item.successor_does_not_get.map((line) => <li key={line}>{line}</li>)}</ul>
      </div>
      <div>{item.grant_terms?.hidden?.length > 0 ? `This access hides: ${item.grant_terms.hidden.join(", ")}. Access they already hold isn't changed.` : "This access hides nothing extra."}</div>
      <div>This access has no end date. Whoever accepts can end it later under Ledger access on this page.</div>
      {item.access_ends_on && <div>{item.predecessor_name || "The provider"}'s own access is set to end on {dayLabel(item.access_ends_on)}, whether or not this is accepted.</div>}
      <div className="text-[12px] text-equine-inkMuted">One decision stands for every owner, and the others who can decide are told. If nobody decides by {closesAt(item.expires_at)}, it expires and the handover gives {successor} nothing.</div>
    </div>
  );
}

function NamingRow({ item, busy, saving, notice, onName, onLater, onClear, requestConfig }) {
  const [open, setOpen] = useState(false);
  const [email, setEmail] = useState("");
  const [found, setFound] = useState(null);
  const [why, setWhy] = useState(null);
  const [finding, setFinding] = useState(false);
  const lookups = useRef(0);   // only the latest lookup lands
  const pending = item.status === "pending";
  const [tone, label] = pending ? ["warning", "No provider named yet"] : STATE[item.status] || ["neutral", item.status];
  const predecessor = item.predecessor_name || "The provider";
  const horse = item.horse_name || "this horse";
  const close = () => { lookups.current += 1; setOpen(false); setFound(null); setEmail(""); setWhy(null); setFinding(false); };
  useEffect(() => { if (!item.can_name) close(); }, [item.can_name]);   // no longer on offer
  const find = async (event) => {
    event.preventDefault();
    const mine = ++lookups.current;
    setFinding(true); setWhy(null); setFound(null); onClear();
    try {
      const { data } = await api.post(`/me/succession-requests/${encodeURIComponent(item.id)}/provider`,
        { email: email.trim() }, requestConfig);
      if (mine === lookups.current) setFound(data);
    } catch (error) {
      if (mine === lookups.current) setWhy(refusal(error, "That couldn't be checked. Try again."));
    } finally {
      if (mine === lookups.current) setFinding(false);
    }
  };
  const name = found?.name || "this provider";
  return (
    <li className="border-t border-equine-silver/10 first:border-t-0 pt-3 first:pt-0" data-testid={`owner-handover-${item.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <div className="text-equine-ivory break-words">{pending ? `${predecessor} is leaving` : `Handover from ${predecessor}`}</div>
          {item.handover_on && <div className="text-[12px] text-equine-inkMuted">Handover date {dayLabel(item.handover_on)}</div>}
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      {item.note && <p className="mt-2 text-[13px] text-equine-ivory whitespace-pre-wrap break-words">{item.note}</p>}
      {pending && (
        <p className="mt-2 text-[13px] text-equine-ivory" data-testid={`owner-handover-unnamed-${item.id}`}>
          {notHanded(item, horse)}{item.can_name ? " You can name a provider, now or later." : ""}
          {item.access_ends_on ? ` ${predecessor}'s own access to ${horse} is set to end on ${dayLabel(item.access_ends_on)}.` : ""}
        </p>
      )}
      {(item.cannot_decide_reason || item.cannot_name_reason) && <p className="mt-2 text-[13px] text-equine-ivory" data-testid={`owner-handover-why-${item.id}`}>{item.cannot_decide_reason || item.cannot_name_reason}</p>}
      {notice && <p className="mt-2 text-[13px] text-equine-clay break-words" role="status" data-testid="owner-handover-notice">{notice}</p>}
      {item.can_decide && pending && !open && (
        <div className="mt-2 flex gap-2 flex-wrap items-center">
          {item.chose_later && <span className="text-[12px] text-equine-inkMuted" data-testid={`owner-handover-later-note-${item.id}`}>You chose to name one later.</span>}
          {item.can_name && <button type="button" className="btn-secondary" disabled={busy} onClick={() => setOpen(true)} data-testid={`owner-handover-name-${item.id}`}>Name a provider</button>}
          {!item.chose_later && <button type="button" className="btn-secondary" disabled={busy} onClick={() => onLater(item)} data-testid={`owner-handover-later-${item.id}`}>{saving ? "Saving..." : "Later"}</button>}
        </div>
      )}
      {item.can_name && open && !found && (
        <form className="mt-2 space-y-2 max-w-md" onSubmit={find} data-testid={`owner-handover-find-${item.id}`}>
          <label className="block text-[13px] text-equine-ivory" htmlFor={`owner-handover-email-${item.id}`}>The provider's email</label>
          <input id={`owner-handover-email-${item.id}`} type="email" className="input w-full" value={email} maxLength={320}
            onChange={(event) => { lookups.current += 1; setEmail(event.target.value); setWhy(null); setFinding(false); }} />
          {why && <p className="text-[13px] text-equine-clay break-words" role="status" data-testid={`owner-handover-find-why-${item.id}`}>{why}</p>}
          <div className="flex gap-2 flex-wrap">
            <button type="submit" className="btn-secondary" disabled={busy || finding || !email.trim()} data-testid={`owner-handover-find-go-${item.id}`}>{finding ? "Checking..." : "Find"}</button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={close}>Not now</button>
          </div>
        </form>
      )}
      {item.can_name && open && found && (
        <div className="mt-2 space-y-2 text-[13px] text-equine-ivory" data-testid={`owner-handover-confirm-${item.id}`}>
          <p>Name {name} for {horse}? They get, now:</p>
          <ul className="list-disc pl-5">{item.successor_gets.map((line) => <li key={line}>{line}</li>)}</ul>
          <div>They don't get:</div>
          <ul className="list-disc pl-5">{item.successor_does_not_get.map((line) => <li key={line}>{line}</li>)}</ul>
          <p>{found.grant_terms?.hidden?.length > 0 ? `This access hides: ${found.grant_terms.hidden.join(", ")}. Access they already hold isn't changed.` : "This access hides nothing extra."}</p>
          <p>This access has no end date. Whoever names them can end it later under Ledger access on this page.</p>
          <p className="text-[12px] text-equine-inkMuted">One decision stands for every owner, and the others who can decide are told.</p>
          <div className="flex gap-2 flex-wrap">
            <button type="button" className="btn-secondary" disabled={busy} onClick={async () => { if (await onName(item, found)) close(); }} data-testid={`owner-handover-name-yes-${item.id}`}>
              {saving ? "Saving..." : `Yes, name ${name}`}
            </button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setFound(null); onClear(); }}>Use a different email</button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={close}>Not now</button>
          </div>
        </div>
      )}
    </li>
  );
}

function HandoverRow({ item, busy, saving, notice, onDecide, onClear }) {
  const [asking, setAsking] = useState(null);
  const [tone, label] = STATE[item.status] || ["neutral", item.status];
  const pending = item.status === "pending";
  const successor = item.successor_name || "the new provider";
  const predecessor = item.predecessor_name || "The provider";
  // No longer on offer.
  useEffect(() => { setAsking((open) => (!item.can_decide || (open === "accept" && !item.can_accept) ? null : open)); }, [item.can_decide, item.can_accept]);
  const answer = async (decision) => { if (await onDecide(item, decision)) setAsking(null); };
  return (
    <li className="border-t border-equine-silver/10 first:border-t-0 pt-3 first:pt-0" data-testid={`owner-handover-${item.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <div className="text-equine-ivory break-words">{pending || item.status === "accepting" ? `${predecessor} is handing over to ${successor}` : `Handover from ${predecessor} to ${successor}`}</div>
          {item.handover_on && <div className="text-[12px] text-equine-inkMuted">Handover date {dayLabel(item.handover_on)}</div>}
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      {item.note && <p className="mt-2 text-[13px] text-equine-ivory whitespace-pre-wrap break-words">{item.note}</p>}
      {pending && !item.cannot_accept_reason && <Terms item={item} />}
      {(item.cannot_decide_reason || item.cannot_accept_reason) && <p className="mt-2 text-[13px] text-equine-ivory" data-testid={`owner-handover-why-${item.id}`}>{item.cannot_decide_reason || item.cannot_accept_reason}</p>}
      {["accepted", "declined"].includes(item.status) && (
        <div className="mt-2 text-[12px] text-equine-inkMuted" data-testid={`owner-handover-decided-${item.id}`}>
          {label}{item.decided_by_name ? ` by ${item.decided_by_name}` : ""}{item.decided_at ? ` on ${decidedOn(item.decided_at)}` : ""}.
        </div>
      )}
      {notice && <p className="mt-2 text-[13px] text-equine-clay break-words" role="status" data-testid="owner-handover-notice">{notice}</p>}
      {item.can_decide && !asking && (
        <div className="mt-2 flex gap-2 flex-wrap">
          {item.can_accept && <button type="button" className="btn-secondary" disabled={busy} onClick={() => setAsking("accept")} data-testid={`owner-handover-accept-${item.id}`}>Accept handover</button>}
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => setAsking("decline")} data-testid={`owner-handover-decline-${item.id}`}>Decline</button>
        </div>
      )}
      {item.can_decide && asking && (
        <div className="mt-2 space-y-2" data-testid={`owner-handover-confirm-${item.id}`}>
          <p className="text-[13px] text-equine-ivory">
            {asking === "accept"
              ? `${successor} gets this access to ${item.horse_name || "this horse"} now, on the terms above.`
              : `${successor} won't get access through this handover.${item.can_accept ? " You can still grant them access yourself under Ledger access." : ""}`}
          </p>
          <div className="flex gap-2 flex-wrap">
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => answer(asking)} data-testid={`owner-handover-yes-${item.id}`}>
              {saving ? "Saving..." : asking === "accept" ? "Yes, accept" : "Yes, decline"}
            </button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setAsking(null); onClear(); }}>Not now</button>
          </div>
        </div>
      )}
    </li>
  );
}

export default function OwnerHandoverPanel({ horseId, onDecided }) {
  const [items, setItems] = useState(null);
  const [acting, setActing] = useState(null);
  const [notice, setNotice] = useState(null);
  const [failed, setFailed] = useState(false);
  const panel = useRef(null);
  const { hash, key } = useLocation();
  const landing = hash === "#provider-handover" ? key : null;   // each arrival, even from this same page, as the bell's is
  const { capture, requestConfig } = useOperationalContext(() => { setItems(null); setNotice(null); });

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get("/me/succession-requests", { ...requestConfig, params: { horse_id: horseId } });
      if (!current()) return;
      const here = (data?.items || []).filter((row) => row.horse_id === horseId);
      setItems(here.filter((row) => row.status === "pending").concat(here.filter((row) => row.status !== "pending")));
      setFailed(false);
    } catch (error) {
      if (!current()) return;
      if ([403, 404].includes(error?.response?.status)) { setItems(null); setFailed(false); }   // off, or not for this reader
      else setFailed(true);
    }
  }, [horseId, capture, requestConfig]);
  useEffect(() => { load(); }, [load, landing]);

  const ready = Boolean(items?.length);
  useEffect(() => { if (ready && landing !== null) panel.current?.scrollIntoView?.({ block: "start", behavior: "auto" }); }, [ready, landing]);

  const decide = async (item, decision) => {
    if (acting) return false;
    const current = capture();
    setActing(item.id); setNotice(null);
    try {
      await api.post(`/me/succession-requests/${encodeURIComponent(item.id)}/decision`, { decision }, requestConfig);
      if (!current()) return false;
      toast.success(decision === "accept" ? "Handover accepted." : "Handover declined.");
      onDecided?.();
      await load();
      return true;
    } catch (error) {
      if (!current()) return false;
      setNotice({ id: item.id, text: refusal(error, "That could not be saved. Try again.") });
      if ([403, 404, 409].includes(error?.response?.status)) {   // what the page offered is out of date
        if (error.response.status === 409) onDecided?.();   // someone else may have answered first
        await load();
      }
      return false;
    } finally {
      if (current()) setActing(null);
    }
  };

  const act = async (item, path, body, done) => {
    if (acting) return false;
    const current = capture();
    setActing(item.id); setNotice(null);
    try {
      await api.post(`/me/succession-requests/${encodeURIComponent(item.id)}/${path}`, body, requestConfig);
      if (!current()) return false;
      done();
      await load();
      return true;
    } catch (error) {
      if (!current()) return false;
      setNotice({ id: item.id, text: refusal(error, "That could not be saved. Try again.") });
      if ([403, 404, 409].includes(error?.response?.status)) {   // what the page offered is out of date
        if (error.response.status === 409) onDecided?.();   // someone else may have named one first
        await load();
      }
      return false;
    } finally {
      if (current()) setActing(null);
    }
  };
  const name = (item, found) => act(item, "name", { provider_user_id: found.user_id }, () => {
    toast.success(`${found.name || "The provider"} now has access to ${item.horse_name || "this horse"}.`);
    onDecided?.();
  });
  const later = (item) => act(item, "later", {}, () => toast.success("We won't ask you about this again."));

  // A notice's link lands here, so a failed read says so; anyone else just doesn't get the panel yet.
  if (failed && !ready && landing !== null) {
    return (
      <section id="provider-handover" data-testid="owner-handover-failed" className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4">
        <p className="text-[13px] text-equine-ivory">This handover could not be loaded.</p>
        <button type="button" className="btn-secondary mt-2" onClick={() => load()}>Try again</button>
      </section>
    );
  }
  if (!ready) return null;
  return (
    <section ref={panel} id="provider-handover" data-testid="owner-handover" className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 scroll-mt-20">
      <div className="label-eyebrow mb-2">Provider handover</div>
      {failed && (
        <p className="mb-2 text-[13px] text-equine-clay" data-testid="owner-handover-stale">
          This may be out of date. <button type="button" className="underline" onClick={() => load()}>Try again</button>
        </p>
      )}
      <ul className="space-y-3">
        {items.map((item) => (item.needs_name ? (
          <NamingRow key={item.id} item={item} busy={acting !== null} saving={acting === item.id} requestConfig={requestConfig}
            notice={notice?.id === item.id ? notice.text : null} onName={name} onLater={later} onClear={() => setNotice(null)} />
        ) : (
          <HandoverRow key={item.id} item={item} busy={acting !== null} saving={acting === item.id}
            notice={notice?.id === item.id ? notice.text : null} onDecide={decide} onClear={() => setNotice(null)} />
        )))}
      </ul>
    </section>
  );
}
