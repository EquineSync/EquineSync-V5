// FF-27-R006: a person's referral code, the box to name who referred their new
// account, and how their referrals stand. GET /me/referrals says what to offer
// and writes nothing; the code route makes a code on first ask, so it is called
// only when the person asks for it. Every route is 404 while PROVIDER_FEATURES
// omits `referrals`, so the card shows only after a good answer.
import React, { useCallback, useEffect, useState } from "react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { useOperationalContext } from "../hooks/useOperationalRecovery";
import { Card, StatusPill } from "./Primitives";

const KIND = { barn: "A barn", trainer: "A trainer", provider: "A provider" };

const refusal = (error, fallback) => {
  const detail = error?.response?.data?.detail;
  return typeof detail === "string" ? detail : fallback;
};

// What a referral means to this person. A referral has two sides, each with its own credit, and its status
// describes the pair: it stays pending after one side is paid if the other is held. So this person's own
// credit speaks first. Only a pending referral is ever retried, so "on hold" and "being processed" are true
// only then; a closed one with nothing given says so.
const standing = (row) => {
  const credit = row.your_credit;
  if (credit === "granted") return ["success", "Earned"];   // never "added": credit is redeemed by the person, not applied (founder)
  if (credit === "store_offer_owed") return ["neutral", "Not available yet for app store plans"];   // nothing issues store offers yet
  if (row.status !== "pending") return ["neutral", "Closed"];   // void, or credited without this person
  if (typeof credit === "string" && credit.startsWith("held")) return ["warning", "Free time on hold"];
  return credit ? ["info", "Being processed"] : ["info", "Waiting for 60 paid days"];
};

export default function ReferralCard({ className = "mt-6" }) {
  const [data, setData] = useState(null);
  const [code, setCode] = useState(null);
  const [asking, setAsking] = useState(false);
  const [entered, setEntered] = useState("");
  const [busy, setBusy] = useState(false);
  const [notice, setNotice] = useState(null);
  const { capture, requestConfig } = useOperationalContext(() => { setData(null); setCode(null); });

  const load = useCallback(async () => {
    const current = capture();
    try {
      const { data: body } = await api.get("/me/referrals", requestConfig);
      if (current()) setData(body);
    } catch (error) {
      // Off, refused or a blip: none of them is a reason to show a card that may not work.
      if (current() && [403, 404].includes(error?.response?.status)) setData(null);
    }
  }, [capture, requestConfig]);
  useEffect(() => { load(); }, [load]);

  const showCode = async () => {
    if (asking) return;
    const current = capture();
    setAsking(true); setNotice(null);
    try {
      const { data: body } = await api.get("/me/referral-code", requestConfig);
      if (current()) setCode(body?.code || null);
    } catch (error) {
      if (current()) setNotice(refusal(error, "Your code could not be shown. Try again."));
    } finally {
      if (current()) setAsking(false);
    }
  };

  const copy = async () => {
    try {
      await navigator.clipboard.writeText(code);
      toast.success("Code copied.");
    } catch {
      toast.error("Select the code and copy it.");
    }
  };

  const claim = async (event) => {
    event.preventDefault();
    if (busy) return;
    const current = capture();
    setBusy(true); setNotice(null);
    try {
      await api.post("/me/referral", { code: entered.trim() }, requestConfig);
      if (!current()) return;
      setEntered("");
      toast.success("Thanks. We've recorded who referred you.");
      await load();
    } catch (error) {
      if (current()) setNotice(refusal(error, "That code could not be used. Check it and try again."));
    } finally {
      if (current()) setBusy(false);
    }
  };

  const items = data?.items || [];
  if (!data || !(data.can_refer || data.can_claim || items.length > 0)) return null;
  return (
    <Card className={className} data-testid="referral-card">
      <h2 className="font-display text-2xl">Referrals</h2>
      {data.can_refer && (
        <>
          <p className="mt-2 text-sm text-equine-inkMuted">
            Share your code with a new barn, trainer or provider (veterinarians can't join referrals yet). Once they've paid for 60 days in a row, you can each earn free time: you'll get a code to redeem on your own EquineSync subscription. This isn't available yet for plans billed through an app store.
          </p>
          {code ? (
            <div className="mt-4 flex items-center gap-3 flex-wrap">
              <code className="text-lg tracking-widest break-all" data-testid="referral-code">{code}</code>
              <button type="button" className="btn-secondary" onClick={copy} data-testid="referral-copy">Copy</button>
            </div>
          ) : (
            <button type="button" className="btn-secondary inline-flex mt-4" onClick={showCode} disabled={asking} data-testid="referral-show-code">
              {asking ? "Getting your code..." : "Show my referral code"}
            </button>
          )}
        </>
      )}
      {data.can_claim && (
        <form onSubmit={claim} className="mt-5" data-testid="referral-claim">
          <label className="block text-sm text-equine-inkMuted">Were you referred? Enter their code
            <input className="mt-1 w-full max-w-xs rounded-lg border border-equine-graphite/40 bg-transparent px-3 py-2 text-sm"
              maxLength={40} autoComplete="off" value={entered} onChange={(event) => setEntered(event.target.value)} />
          </label>
          <button type="submit" className="btn-secondary mt-3" disabled={!entered.trim() || busy} data-testid="referral-claim-submit">
            {busy ? "Saving..." : "Save"}
          </button>
        </form>
      )}
      {notice && <p className="mt-3 text-sm text-equine-clay break-words" role="status" data-testid="referral-notice">{notice}</p>}
      {items.length > 0 && (
        <ul className="mt-5 space-y-2">
          {items.map((row) => {
            const [tone, label] = standing(row);
            return (
              <li key={row.id} className="flex items-center justify-between gap-3 flex-wrap text-sm" data-testid={`referral-${row.id}`}>
                <span className="min-w-0 break-words">
                  {row.you_are === "referee" ? "Your account" : `${KIND[row.referred_kind] || "An account"} you referred`}
                </span>
                <StatusPill tone={tone}>{label}</StatusPill>
              </li>
            );
          })}
        </ul>
      )}
    </Card>
  );
}
