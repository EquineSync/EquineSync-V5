import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { dayLabel, refusal } from "../lib/providerVisits";
import { StatusPill } from "./Primitives";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-46-R009 part C: the departing provider's own view of their handover (the owner side accepts it per horse on the
// horse's page; OwnerHandoverPanel). The server decides everything — this panel only shows what GET
// /service-provider/succession returns and offers Cancel while the handover is open. Every route is 404 while
// PROVIDER_FEATURES omits `succession`, so the panel shows only after a good answer. Naming a successor (the START
// form) is not here yet: it waits on a founder decision about how a provider identifies the successor.
const HANDOVER_STATE = {
  open: ["info", "Open"], handing_over: ["warning", "Taking effect"], handed_over: ["success", "Handed over"],
  cancelled: ["neutral", "Cancelled"],
};
// How each horse's owner has answered. A provider never reads who decided.
const REQUEST_STATE = {
  pending: ["warning", "Waiting for the owner"], accepting: ["info", "Being accepted"], accepted: ["success", "Accepted"],
  declined: ["neutral", "Declined"], withdrawn: ["neutral", "Withdrawn"], expired: ["neutral", "Expired"],
};

function HandoverCard({ item, busy, saving, notice, onCancel, onClear }) {
  const [asking, setAsking] = useState(false);
  const [tone, label] = HANDOVER_STATE[item.status] || ["neutral", item.status];
  const open = item.status === "open";
  const successor = item.successor_name || "the new provider";
  useEffect(() => { if (!open) setAsking(false); }, [open]);   // no longer cancellable
  const pending = (item.requests || []).filter((request) => request.status === "pending").length;
  return (
    <li className="border-t border-equine-silver/10 pt-3 first:border-t-0 first:pt-0" data-testid={`provider-succession-${item.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <div className="text-equine-ivory break-words">{open ? `You are handing over to ${successor}` : `Handover to ${successor}`}</div>
          {item.handover_on && <div className="text-[12px] text-equine-inkMuted">Handover date {dayLabel(item.handover_on)}</div>}
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      {item.note && <p className="mt-2 text-[13px] text-equine-ivory whitespace-pre-wrap break-words">{item.note}</p>}
      {(item.requests || []).length > 0 ? (
        <ul className="mt-2 space-y-1.5" data-testid={`provider-succession-requests-${item.id}`}>
          {item.requests.map((request) => {
            const [rtone, rlabel] = REQUEST_STATE[request.status] || ["neutral", request.status];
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
            {pending > 0
              ? `${pending} request${pending === 1 ? "" : "s"} still waiting will close and can't be accepted. Owners see it as no longer open. Owners who have already accepted keep what they accepted.`
              : "Owners who have already accepted keep what they accepted. This closes the handover."}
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

export default function ProviderSuccessionPanel() {
  const [items, setItems] = useState(null);
  const [acting, setActing] = useState(null);
  const [notice, setNotice] = useState(null);
  const [failed, setFailed] = useState(false);
  const { capture, requestConfig } = useOperationalContext(() => { setItems(null); setNotice(null); });

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get("/service-provider/succession", requestConfig);
      if (current()) { setItems(data?.items || []); setFailed(false); }
    } catch (error) {
      if (!current()) return;
      if ([403, 404].includes(error?.response?.status)) { setItems(null); setFailed(false); }   // off, or not a provider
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

  const ready = Boolean(items?.length);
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
      {items.some((item) => item.status !== "cancelled") && <p className="text-[12px] text-equine-inkMuted mb-3">Each horse's owner decides on their own horse's page. Nothing passes to the new provider until an owner accepts.</p>}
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
