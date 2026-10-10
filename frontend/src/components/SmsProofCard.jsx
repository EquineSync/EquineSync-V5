// Directive 36 (9 Oct 2026): the founder-controlled SMS proof. The route
// (POST /notifications/sms/proof-send, platform roles only) existed with no
// screen; a live proof must not need a lifted token. The app records only
// hashes of the number and the body; so does this card.
import React, { useState } from "react";
import { MessageSquareText } from "lucide-react";
import { toast } from "sonner";
import { api } from "../lib/api";
import { Card, StatusPill } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[14px]";

export default function SmsProofCard() {
  const [phone, setPhone] = useState("");
  const [busy, setBusy] = useState(false);
  const [result, setResult] = useState(null);

  const send = async (e) => {
    e.preventDefault();
    setBusy(true);
    try {
      const r = await api.post("/notifications/sms/proof-send", { phone_number: phone.trim() });
      setResult(r.data);
      setPhone("");
      toast.success("Proof text sent. Reply HELP, then STOP, then START from that phone to finish the proof.");
    } catch (err) {
      const detail = err?.response?.data?.detail;
      toast.error(typeof detail === "string" ? detail : "Could not send the proof text");
      setResult(null);
    } finally {
      setBusy(false);
    }
  };

  return (
    <Card hover={false} data-testid="sms-proof-card">
      <div className="label-eyebrow mb-1">Platform</div>
      <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2 mb-2">
        <MessageSquareText className="w-5 h-5 text-equine-lilac" /> SMS proof
      </h3>
      <p className="text-[13px] text-equine-silver/80 mb-4">
        Sends the privacy-safe proof text through the live messaging service to one phone, yours. The app keeps a hash of the number and the body, never either value. Refused while SMS is switched off.
      </p>
      <form onSubmit={send} className="flex flex-col sm:flex-row gap-2">
        <input
          className={input}
          placeholder="Your mobile number"
          value={phone}
          onChange={(e) => setPhone(e.target.value)}
          inputMode="tel"
          autoComplete="off"
          data-testid="sms-proof-phone"
        />
        <button type="submit" className="btn-primary whitespace-nowrap disabled:opacity-50" disabled={busy || !phone.trim()} data-testid="sms-proof-send">
          Send proof text
        </button>
      </form>
      {result && (
        <div className="mt-3 text-[12.5px] text-equine-silver/80 flex flex-wrap items-center gap-2" data-testid="sms-proof-result">
          <StatusPill tone="success">{result.status || "sent"}</StatusPill>
          <span>message hash <code className="text-equine-ivory">{String(result.message_sid_hash || "").slice(0, 12)}…</code></span>
          <span>phone hash <code className="text-equine-ivory">{String(result.phone_hash || "").slice(0, 12)}…</code></span>
        </div>
      )}
    </Card>
  );
}
