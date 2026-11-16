import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { refusal } from "../lib/providerVisits";
import { StatusPill } from "./Primitives";
import { useOperationalContext } from "../hooks/useOperationalRecovery";

// Providers Phase 4b (founder 20a, 20c): a provider's recommendations on a horse, for the side that decides them.
// side="owner" on the owner's horse page (an owner, or a minor owner's verified guardian), side="management" on the
// barn's horse page (barn work only). The server decides who may read and decide; every route is 404 while
// PROVIDER_FEATURES omits provider_recommendations, so the panel shows only after a good answer with something in it.
const STATUS = {
  open: ["info", "Waiting for a decision"], accepted: ["success", "Accepted"], declined: ["warning", "Declined"],
  withdrawn: ["neutral", "Withdrawn by the provider"],
};
const SIDE_NAME = { owner: "Owner side", management: "Barn management" };
const MED_FIELDS = ["name", "dosage", "frequency", "route"];
// One decision changes what both panels on the staff horse page offer (someone on both sides, or the other side now
// decided), so every panel on the page reloads after any decision.
export const CHANGED = "provider-recommendations-changed";

// The role each decision relied on, so one person deciding both sides reads as two decisions, never two people.
const AS_ROLE = { owner: "owner", guardian: "guardian", admin: "barn admin", barn_owner: "barn owner", barn_manager: "barn manager" };
const ALSO = { owner: "You're also deciding as the owner side.", management: "You're also deciding as barn management." };

const decisionLine = (label, decision) => {
  if (!decision) return `${label}: not decided yet`;
  const as = AS_ROLE[decision.as_role];
  return `${label}: ${decision.decision}${decision.by_name ? ` by ${decision.by_name}` : ""}${as ? ` as ${as}` : ""}`;
};

function Recommendation({ item, side, busy, saving, notice, onDecide, onOrder, onClear }) {
  const [declining, setDeclining] = useState(false);
  const [why, setWhy] = useState("");
  const [route, setRoute] = useState("");
  useEffect(() => { if (!item.can_decide) setDeclining(false); }, [item.can_decide]);
  const [tone, label] = STATUS[item.status] || ["neutral", item.status];
  const by = [item.created_by_name, item.created_by_org].filter(Boolean).join(", ");
  const med = item.medication ? MED_FIELDS.map((k) => item.medication[k]).filter(Boolean).join(" · ") : null;
  // While it is open, every side it needs and where each stands; once decided, only the decisions that were made
  // ("not decided yet" would read as if something were still waiting).
  const sides = (item.barn_decides ? ["owner", "management"] : ["owner"])
    .filter((s) => item.status === "open" || item[`${s}_decision`]);
  return (
    <li className="border-t border-equine-silver/10 pt-3 first:border-t-0 first:pt-0" data-testid={`recommendation-${item.id}`}>
      <div className="flex items-start justify-between gap-3 flex-wrap">
        <div className="min-w-0">
          <div className="text-equine-ivory break-words">{item.kind_label}</div>
          <div className="text-[12px] text-equine-inkMuted break-words">{by ? `From ${by}` : "From a provider"}</div>
        </div>
        <StatusPill tone={tone}>{label}</StatusPill>
      </div>
      <div className="mt-2 space-y-0.5 text-[13px] text-equine-ivory">
        {med && <div className="break-words" data-testid={`recommendation-medication-${item.id}`}>{med}</div>}
        {item.medication?.start_date && <div className="text-[12px] text-equine-inkMuted">From {item.medication.start_date}{item.medication.end_date ? ` to ${item.medication.end_date}` : ""}</div>}
        {item.text && <div className="whitespace-pre-wrap break-words">{item.text}</div>}
      </div>
      <div className="mt-2 space-y-0.5 text-[12px] text-equine-inkMuted" data-testid={`recommendation-decisions-${item.id}`}>
        {sides.map((s) => <div key={s}>{decisionLine(SIDE_NAME[s], item[`${s}_decision`])}</div>)}
        {item.status === "declined" && item.decline_explanation && <div className="break-words">Their reason: {item.decline_explanation}</div>}
        {item.status === "open" && <div>Nothing changes until {item.barn_decides ? "both sides accept" : "it's accepted"}.</div>}
        {item.order && <div data-testid={`recommendation-ordered-${item.id}`}>On the barn's medication list{item.order.at ? ` since ${new Date(item.order.at).toLocaleDateString()}` : ""}. No dose is recorded until someone gives one.</div>}
      </div>
      {notice && <p className="mt-2 text-[13px] text-equine-clay break-words" role="status" data-testid="recommendation-panel-notice">{notice}</p>}
      {item.can_decide && item.also_decided_other_side && (
        <p className="mt-2 text-[13px] text-equine-ivory" data-testid={`recommendation-also-${item.id}`}>{ALSO[side]} This is a separate decision from the one you made for the other side.</p>
      )}
      {item.can_decide && !declining && (
        <div className="mt-2 flex gap-2 flex-wrap">
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => onDecide(item, "accept")} aria-label={saving ? "Saving" : `Accept the ${item.kind_label} recommendation${by ? ` from ${by}` : ""}`} data-testid={`recommendation-accept-${item.id}`}>{saving ? "Saving..." : "Accept"}</button>
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setDeclining(true); onClear(); }} aria-label={`Decline the ${item.kind_label} recommendation${by ? ` from ${by}` : ""}`} data-testid={`recommendation-decline-${item.id}`}>Decline</button>
        </div>
      )}
      {item.can_order && (
        // 4c: barn management's own action. Nothing reaches the medication list until someone presses this.
        <div className="mt-2 space-y-2" data-testid={`recommendation-order-${item.id}`}>
          {!item.medication?.route && (
            <>
              <label className="block text-[13px] text-equine-ivory" htmlFor={`recommendation-route-${item.id}`}>Route (optional)</label>
              <p id={`recommendation-route-hint-${item.id}`} className="text-[12px] text-equine-inkMuted">The provider didn't name one. Leave it blank if you don't know it.</p>
              <input id={`recommendation-route-${item.id}`} aria-describedby={`recommendation-route-hint-${item.id}`} className="input block w-full" maxLength={200} value={route} onChange={(e) => setRoute(e.target.value)} data-testid={`recommendation-route-${item.id}`} />
            </>
          )}
          <button type="button" className="btn-secondary" disabled={busy} onClick={() => onOrder(item, route)} aria-label={saving ? "Saving" : `Add the ${item.medication?.name || "medication"} recommendation to the barn's medication list`} data-testid={`recommendation-order-yes-${item.id}`}>{saving ? "Saving..." : "Add to the medication list"}</button>
        </div>
      )}
      {item.can_decide && declining && (
        <div className="mt-2 space-y-2" data-testid={`recommendation-decline-form-${item.id}`}>
          <label className="block text-[13px] text-equine-ivory" htmlFor={`recommendation-why-${item.id}`}>Why are you declining? (optional)</label>
          <p id={`recommendation-why-hint-${item.id}`} className="text-[12px] text-equine-inkMuted" data-testid={`recommendation-why-hint-${item.id}`}>The provider will read exactly what you write here. It won't show who declined, so leave out your name and anything else you don't want them to see.</p>
          <textarea id={`recommendation-why-${item.id}`} aria-describedby={`recommendation-why-hint-${item.id}`} autoFocus className="input block w-full" rows={3} maxLength={1000} value={why} onChange={(e) => setWhy(e.target.value)} />
          <div className="flex gap-2 flex-wrap">
            <button type="button" className="btn-secondary" disabled={busy} onClick={async () => { if (await onDecide(item, "decline", why)) { setDeclining(false); setWhy(""); } }} data-testid={`recommendation-decline-yes-${item.id}`}>{saving ? "Saving..." : "Decline it"}</button>
            <button type="button" className="btn-secondary" disabled={busy} onClick={() => { setDeclining(false); onClear(); }}>Not now</button>
          </div>
        </div>
      )}
    </li>
  );
}

export default function ProviderRecommendationsPanel({ horseId, side, className = "" }) {
  const [items, setItems] = useState(null);
  const [acting, setActing] = useState(null);
  const [notice, setNotice] = useState(null);
  const [failed, setFailed] = useState(false);
  const { capture, requestConfig } = useOperationalContext(() => { setItems(null); setNotice(null); });

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data } = await api.get(`/horses/${encodeURIComponent(horseId)}/provider-recommendations`,
        { ...requestConfig, params: { side } });
      if (current()) { setItems(data?.items || []); setFailed(false); }
    } catch (error) {
      if (!current()) return;
      if ([403, 404].includes(error?.response?.status)) { setItems(null); setFailed(false); }   // off, or not for this reader
      else setFailed(true);
    }
  }, [horseId, side, capture, requestConfig]);
  useEffect(() => { load(); }, [load]);
  useEffect(() => {
    const again = () => load();
    window.addEventListener(CHANGED, again);
    return () => window.removeEventListener(CHANGED, again);
  }, [load]);

  const decide = async (item, decision, explanation) => {
    if (acting) return false;
    const current = capture();
    setActing(item.id); setNotice(null);
    try {
      const body = { side, decision, ...(decision === "decline" && explanation?.trim() ? { explanation: explanation.trim() } : {}) };
      const { data } = await api.post(`/provider-recommendations/${encodeURIComponent(item.id)}/decide`, body, requestConfig);
      if (!current()) return false;
      // Accepting one side of barn work leaves it open until the other side decides: say so, not "Accepted."
      toast.success(decision === "decline" ? "Declined. The provider is told."
        : data?.status === "accepted" ? "Accepted. The provider is told."
        : data?.status === "declined" ? "Your acceptance is saved, but the other side declined it meanwhile."
        : "Accepted for your side. It still needs the other side.");
      window.dispatchEvent(new Event(CHANGED));   // this panel and any other on the page
      return true;
    } catch (error) {
      if (!current()) return false;
      setNotice({ id: item.id, text: refusal(error, "That could not be saved. Try again.") });
      if ([404, 409].includes(error?.response?.status)) window.dispatchEvent(new Event(CHANGED));   // the page is out of date
      return false;
    } finally {
      if (current()) setActing(null);
    }
  };

  // 4c: an accepted medication becomes the barn's medication order, by barn management's own action.
  const order = async (item, route) => {
    if (acting) return false;
    const current = capture();
    setActing(item.id); setNotice(null);
    try {
      const body = route?.trim() ? { route: route.trim() } : {};
      await api.post(`/provider-recommendations/${encodeURIComponent(item.id)}/order`, body, requestConfig);
      if (!current()) return false;
      toast.success("Added to the barn's medication list. The provider is told.");
      window.dispatchEvent(new Event(CHANGED));
      return true;
    } catch (error) {
      if (!current()) return false;
      const status = error?.response?.status;
      setNotice({ id: item.id, text: status === 503 ? "The medication list can't take it right now. Try again in a minute."
        : refusal(error, "That could not be saved. Try again.") });
      if ([404, 409].includes(status)) window.dispatchEvent(new Event(CHANGED));   // the page is out of date
      return false;
    } finally {
      if (current()) setActing(null);
    }
  };

  if (!items?.length) return null;
  return (
    <section id={`provider-recommendations-${side}`} data-testid={`provider-recommendations-${side}`} className={`rounded-lg border border-equine-silver/10 bg-equine-black/40 p-4 scroll-mt-20 ${className}`}>
      <div className="label-eyebrow mb-2">Recommendations from providers</div>
      {failed && (
        <p className="mb-2 text-[13px] text-equine-clay" data-testid="provider-recommendations-stale">
          This may be out of date. <button type="button" className="underline" onClick={() => load()}>Try again</button>
        </p>
      )}
      <ul className="space-y-3">
        {items.map((item) => (
          <Recommendation key={item.id} item={item} side={side} busy={acting !== null} saving={acting === item.id}
            notice={notice?.id === item.id ? notice.text : null} onDecide={decide} onOrder={order} onClear={() => setNotice(null)} />
        ))}
      </ul>
    </section>
  );
}
