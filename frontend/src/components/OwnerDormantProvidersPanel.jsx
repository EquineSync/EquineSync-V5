import React, { useCallback, useEffect, useRef, useState } from "react";
import { useLocation } from "react-router-dom";
import { toast } from "sonner";
import { api } from "../lib/api";
import { refusal } from "../lib/providerVisits";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// FF-46-R009 part A: a provider who hasn't used EquineSync for a year and can still see this horse, for the owner or a
// minor owner's guardian to end. The server lists only who this reader decides for. Ending is one step across every
// horse they decide for, so the panel names them all. The notice links here (#provider-dormant). The route is 404 while
// PROVIDER_FEATURES omits `dormancy`.
const nameOf = (item) => {
  const name = item.provider_name || "";
  return !name || name.includes("@") ? "This provider" : name;
};
const listed = (names) => (names.length < 2 ? names.join("") : `${names.slice(0, -1).join(", ")} and ${names[names.length - 1]}`);

function DormantRow({ item, busy, saving, notice, onEnd, onClear }) {
  const [asking, setAsking] = useState(false);
  const name = nameOf(item);
  const horses = listed(item.horses.map((horse) => horse.horse_name || "a horse"));
  return (
    <li className="border-t border-equine-silver/10 first:border-t-0 pt-3 first:pt-0" data-testid={`owner-dormant-${item.provider_user_id}`}>
      <p className="text-[13px] text-equine-ivory break-words">{name} hasn't used EquineSync for a year and still has access to {horses}.</p>
      {notice && <p className="mt-2 text-[13px] text-equine-clay break-words" role="status" data-testid="owner-dormant-notice">{notice}</p>}
      {!asking && (
        <button type="button" className="btn-secondary mt-2" disabled={busy} onClick={() => setAsking(true)} data-testid={`owner-dormant-end-${item.provider_user_id}`}>End their own access</button>
      )}
      {asking && (
        <div className="mt-2 space-y-2" data-testid={`owner-dormant-confirm-${item.provider_user_id}`}>
          <p className="text-[13px] text-equine-ivory">This ends {name}'s own access to {horses}. Access they have through a practice isn't changed. You can give them ledger access under Ledger access.</p>
          <div className="flex gap-2 flex-wrap">
            <button type="button" className="btn-secondary" disabled={busy} onClick={async () => { if (await onEnd(item)) setAsking(false); }} data-testid={`owner-dormant-yes-${item.provider_user_id}`}>
              {saving ? "Saving..." : "Yes, end it"}
            </button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setAsking(false); onClear(); }}>Not now</button>
          </div>
        </div>
      )}
    </li>
  );
}

export default function OwnerDormantProvidersPanel({ horseId, onEnded }) {
  const [items, setItems] = useState(null);
  const [acting, setActing] = useState(null);
  const [notice, setNotice] = useState(null);
  const [failed, setFailed] = useState(false);
  const [failedFor, setFailedFor] = useState(null);   // the arrival the failed read was made for
  const panel = useRef(null);
  const reads = useRef(0);   // only the latest read lands
  const { hash, key } = useLocation();
  const landing = hash === "#provider-dormant" ? key : null;   // each arrival, even from this same page, as the bell's is
  const { capture, requestConfig } = useOperationalContext(() => { setItems(null); setNotice(null); setFailed(false); setFailedFor(null); });

  const load = useCallback(async (arrival = null) => {
    const current = capture();
    const read = ++reads.current;
    const latest = () => current() && read === reads.current;
    try {
      const { data } = await api.get("/me/dormant-providers", { ...requestConfig, params: { horse_id: horseId } });
      if (!latest()) return;
      setItems(data?.items || []);
      setFailed(false);
    } catch (error) {
      if (!latest()) return;
      if ([403, 404].includes(error?.response?.status)) { setItems(null); setFailed(false); }   // off, or not for this reader
      else { setFailed(true); setFailedFor(arrival); }
    }
  }, [horseId, capture, requestConfig]);
  useEffect(() => { load(landing); }, [load, landing]);

  const ready = Boolean(items?.length);
  const failedLanding = failed && !ready && landing !== null && failedFor === landing;
  useEffect(() => {
    if ((ready || failedLanding) && landing !== null) panel.current?.scrollIntoView?.({ block: "start", behavior: "auto" });
  }, [ready, failedLanding, landing]);

  const end = async (item) => {
    if (acting) return false;
    const current = capture();
    setActing(item.provider_user_id); setNotice(null);
    try {
      await api.post(`/me/dormant-providers/${encodeURIComponent(item.provider_user_id)}/revoke`, {}, requestConfig);
      if (!current()) return false;
      toast.success(`${nameOf(item)}'s own access has ended.`);
      onEnded?.();
      await load(landing);
      return true;
    } catch (error) {
      if (!current()) return false;
      // They're back, someone else ended it, it lapsed, the feature went off, or an earlier unconfirmed tap went
      // through: the server's sentence can speak of every provider, so say only what is true of this one, then read again.
      if ([403, 404, 409].includes(error?.response?.status)) {
        toast.error("That had already changed.");
        onEnded?.();
        await load(landing);
      } else {
        setNotice({ id: item.provider_user_id, text: refusal(error, "That couldn't be confirmed. Try again.") });
      }
      return false;
    } finally {
      if (current()) setActing(null);
    }
  };

  // A notice's link lands here, so a failed read says so; anyone else just doesn't get the panel yet.
  if (failedLanding) {
    return (
      <section ref={panel} id="provider-dormant" data-testid="owner-dormant-failed" className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 scroll-mt-20">
        <p className="text-[13px] text-equine-ivory">This couldn't be loaded.</p>
        <button type="button" className="btn-secondary mt-2" onClick={() => load(landing)}>Try again</button>
      </section>
    );
  }
  if (!ready) return null;
  return (
    <section ref={panel} id="provider-dormant" data-testid="owner-dormant" className="rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 scroll-mt-20">
      <div className="label-eyebrow mb-2">Inactive provider</div>
      {failed && (
        <p className="mb-2 text-[13px] text-equine-clay" data-testid="owner-dormant-stale">
          This may be out of date. <button type="button" className="underline" onClick={() => load(landing)}>Try again</button>
        </p>
      )}
      <ul className="space-y-3">
        {items.map((item) => (
          <DormantRow key={item.provider_user_id} item={item} busy={acting !== null} saving={acting === item.provider_user_id}
            notice={notice?.id === item.provider_user_id ? notice.text : null} onEnd={end} onClear={() => setNotice(null)} />
        ))}
      </ul>
    </section>
  );
}
