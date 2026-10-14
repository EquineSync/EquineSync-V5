// Directive 36 (9 Oct 2026): the founder-controlled SMS proof. The route
// (POST /notifications/sms/proof-send, platform roles only) existed with no
// screen; a live proof must not need a lifted token. The app records only
// hashes of the number and the body; so does this card.
import React, { useState } from "react";
import { MessageSquareText } from "lucide-react";
import { toast } from "sonner";
import {activeBarn} from "../lib/api";
import {useAuth} from "../context/AuthContext";
import useWorkspaceEditor from "../hooks/useWorkspaceEditor";
import OperationalRecoveryStatus from "./onboarding/OperationalRecoveryStatus";
import { Card, StatusPill } from "./Primitives";

const input = "w-full bg-equine-soft border border-equine-graphite/60 rounded-lg px-3 py-2 text-equine-ivory focus:border-equine-lilac outline-none text-[14px]";

export default function SmsProofCard() { const {user}=useAuth();return <SmsProofWorkspace key={JSON.stringify([user?.id,activeBarn.get(),user?.barn_id])}/>;}
function SmsProofWorkspace() {
  const [phone, setPhone] = useState("");
  const [confirmed,setConfirmed]=useState(false);
  const [result, setResult] = useState(null);

  const editor=useWorkspaceEditor({adapter:"notification_sms_proof",form:{phone_number:phone},setForm:value=>setPhone(value.phone_number||""),emptyForm:{phone_number:""},label:"SMS proof phone number",onRestore:()=>{setConfirmed(false);setResult(null);},onLock:()=>{setConfirmed(false);setResult(null);},onSuccess:result=>{setConfirmed(false);setResult(result);toast.success("Proof text accepted by the messaging service. Complete the reply checks from your phone.");}});
  const send=async e=>{e.preventDefault();if(!confirmed)return;await editor.execute("send",{phone_number:phone.trim(),fresh_confirmed:confirmed});setConfirmed(false);};

  return (
    <Card hover={false} data-testid="sms-proof-card">
      <div className="label-eyebrow mb-1">Platform</div>
      <h3 className="font-display text-2xl text-equine-ivory flex items-center gap-2 mb-2">
        <MessageSquareText className="w-5 h-5 text-equine-lilac" /> SMS proof
      </h3>
      <p className="text-[13px] text-equine-silver/80 mb-4">
        Sends the privacy-safe proof text through the live messaging service to one phone, yours. The delivery log keeps hashes. Your unfinished phone input is retained privately and encrypted until you submit or discard it. Refused while SMS is switched off.
      </p>
      <OperationalRecoveryStatus editor={editor}/>{editor.sourceError&&<p role="alert">{editor.sourceError}</p>}<fieldset disabled={editor.disabled}><form onSubmit={send} className="flex flex-col sm:flex-row gap-2">
        <input
          className={input}
          placeholder="Your mobile number"
          value={phone}
          onChange={(e) => {setPhone(e.target.value);setConfirmed(false);}}
          inputMode="tel"
          autoComplete="off"
          data-testid="sms-proof-phone"
        />
        <button type="submit" className="btn-primary whitespace-nowrap disabled:opacity-50" disabled={editor.disabled || !phone.trim() || !confirmed} data-testid="sms-proof-send">
          Send proof text
        </button>
      </form><label className="block text-sm mt-2"><input type="checkbox" checked={confirmed} onChange={e=>setConfirmed(e.target.checked)}/> I confirm sending this proof text to my phone now.</label></fieldset>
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
